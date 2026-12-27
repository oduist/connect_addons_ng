# -*- coding: utf-8 -*-
import logging
import re
from time import monotonic
from odoo import fields, models, api
from odoo.exceptions import ValidationError
from odoo.addons.connect.models.call import CALL_END_STATUSES
from odoo.addons.connect.models.res_partner import strip_number
from odoo.addons.connect.models.settings import debug
from .schedule import check_ranges, render_closed
from .settings import TELNYX_SYSTEM_VOICE_DEFAULT
from .texml_response import Gather, VoiceResponse, Dial, pretty_xml
from .utils import callback_url, REGISTRATION_BUDGET, dial_outcome, find_partner_matches

logger = logging.getLogger(__name__)


class CallFlow(models.Model):
    _name = 'connect.telnyx.callflow'
    _description = 'Telnyx Call Flow'
    _order = 'name asc'

    name = fields.Char(required=True)
    exten = fields.Many2one('connect.telnyx.exten', ondelete='set null', readonly=True, copy=False)
    exten_number = fields.Char(related='exten.number', store=True)
    language = fields.Selection(
        selection=lambda self: self._get_language_selection(),
        default='en-US',
        required=True,
        string='Language',
    )
    voice = fields.Char(
        help='Leave empty to use the Telnyx System Voice setting.')
    gather_input = fields.Boolean()
    gather_input_type = fields.Selection(string='Input Type',
        selection=[
            ('dtmf', 'DTMF'),
            ('speech', 'Speech'),
            ('dtmf speech', 'DTMF + speech'),
        ],
        required=True, default='dtmf')
    gather_timeout = fields.Integer(string='Timeout', default=5)
    gather_hints = fields.Char('Hints', default='This is a phrase I expect to hear, department name or extension number')
    prompt_message = fields.Text('Prompt Message',
        default='Welcome to our company! Please enter the extension number of person '
                'you wish to dial or wait 5 seconds till I start connecting your call')
    intro_playlist = fields.Many2one('connect.telnyx.playlist', string='Intro Playlist', ondelete='restrict')
    prompt_sound = fields.Many2one('connect.telnyx.sound', string='Prompt Sound', ondelete='restrict')
    invalid_input_message = fields.Text(default='We received wrong input. Please try again!')
    gather_attempts = fields.Integer(string='Maximum Attempts', default=3, required=True)
    silence_action = fields.Selection([
        ('continue', 'Continue to ring users'), ('retry', 'Repeat menu'),
        ('extension', 'Extension'), ('hangup', 'Hang up'),
    ], required=True, default='continue', string='On Silence')
    silence_exten = fields.Many2one('connect.telnyx.exten', string='Silence Extension', ondelete='restrict')
    silence_message = fields.Text(default='We did not receive a selection. Please try again.')
    invalid_exten = fields.Many2one(
        'connect.telnyx.exten', string='Invalid Input Extension', ondelete='restrict',
        help='Leave blank to retry the menu within the attempt limit.')
    exhausted_action = fields.Selection([
        ('continue', 'Continue to ring users'), ('extension', 'Extension'), ('hangup', 'Hang up'),
    ], required=True, default='continue', string='When Attempts Run Out')
    exhausted_exten = fields.Many2one('connect.telnyx.exten', string='Final Extension', ondelete='restrict')
    exhausted_message = fields.Text(string='Final Message')
    gather_digits = fields.Integer(required=True, default=1)
    choices = fields.One2many('connect.telnyx.callflow_choice', 'callflow', copy=True)
    route_to_salesperson = fields.Boolean(
        string='Route to Salesperson',
        help='Try the caller’s assigned salesperson before playing the call flow prompt. '
             'Resume the call flow if the salesperson cannot be reached.')
    ring_users = fields.Many2many('connect.user')
    record_calls = fields.Boolean()
    mailbox_id = fields.Many2one('connect.telnyx.mailbox', ondelete='restrict', groups='connect.group_admin')
    voicemail_prompt = fields.Text(
        help='Message played before recording callflow voicemail. '
             'Callflow voicemail takes precedence over user voicemail inside '
             'callflows; direct user routing keeps user voicemail behavior.')
    voicemail_enabled = fields.Boolean(
        help='Enable callflow voicemail after no callflow action handles the '
             'caller. Select a mailbox or enter a voicemail prompt.')
    gather_action_url = fields.Char(compute='_get_gather_action_url')

    ring_group = fields.Many2one('connect.telnyx.ring_group', ondelete='restrict',
                                 groups='connect.group_admin')
    schedule_id = fields.Many2one(
        'connect.schedule', string='Working Schedule', ondelete='restrict',
        help='Leave empty to use the normal route at all times.')
    month_from = fields.Integer(default=1, required=True)
    month_to = fields.Integer(default=12, required=True)
    day_from = fields.Integer(default=1, required=True)
    day_to = fields.Integer(default=31, required=True)
    closed_exten = fields.Many2one(
        'connect.telnyx.exten', string='Closed Extension', ondelete='restrict',
        help='Leave empty to play the holiday or closed message and hang up.')
    closed_message = fields.Text(
        help='A holiday message takes priority. Leave empty to hang up silently.')

    @api.constrains('gather_attempts', 'silence_action', 'silence_exten', 'invalid_exten',
                    'exhausted_action', 'exhausted_exten')
    def _check_gather_routes(self):
        for flow in self:
            if not 1 <= flow.gather_attempts <= 10:
                raise ValidationError('Maximum attempts must be between 1 and 10.')
            targets = [flow.invalid_exten] if flow.invalid_exten else []
            if flow.silence_action == 'extension':
                targets.append(flow.silence_exten)
            if flow.exhausted_action == 'extension':
                targets.append(flow.exhausted_exten)
            for target in targets:
                dst = target and target._stored_dst()
                if not dst or dst == flow:
                    raise ValidationError('Choose a configured extension outside this menu.')

    @api.constrains('prompt_sound')
    def _check_prompt_sound(self):
        for flow in self:
            if flow.prompt_sound and not flow.prompt_sound.checksum:
                raise ValidationError('Generate or upload audio before using this sound.')

    @api.constrains('month_from', 'month_to', 'day_from', 'day_to')
    def _check_schedule_ranges(self):
        check_ranges(self)

    @api.constrains('schedule_id', 'closed_exten')
    def _check_closed_route(self):
        for flow in self:
            seen = set()
            while flow and flow.schedule_id and flow.closed_exten.model == self._name:
                if flow.id in seen:
                    raise ValidationError('The closed extension leads back to the same call flow.')
                seen.add(flow.id)
                flow = flow.closed_exten._stored_dst()

    def create_extension(self):
        self.ensure_one()
        return self.env['connect.telnyx.exten'].create_extension(self, self._name)

    @api.model
    def _get_language_selection(self):
        """Languages supported by Telnyx TeXML Say (AWS Polly voices).

        Codes are BCP-47 and are passed verbatim to TeXML Say.
        Keep this list in sync with all provider callflows and core
        connect.user (ADR-031 and ADR-037).
        """
        return [
            ('ca-ES', 'Catalan (Spain)'),
            ('cs-CZ', 'Czech'),
            ('da-DK', 'Danish'),
            ('de-DE', 'German'),
            ('en-GB', 'English (UK)'),
            ('en-US', 'English (US)'),
            ('es-ES', 'Spanish (Spain)'),
            ('es-MX', 'Spanish (Mexico)'),
            ('fi-FI', 'Finnish'),
            ('fr-FR', 'French'),
            ('hu-HU', 'Hungarian'),
            ('is-IS', 'Icelandic'),
            ('it-IT', 'Italian'),
            ('nl-BE', 'Dutch (Belgium)'),
            ('nl-NL', 'Dutch (Netherlands)'),
            ('pl-PL', 'Polish'),
            ('pt-BR', 'Portuguese (Brazil)'),
            ('pt-PT', 'Portuguese (Portugal)'),
            ('ro-RO', 'Romanian'),
            ('ru-RU', 'Russian'),
            ('sk-SK', 'Slovak'),
            ('sv-SE', 'Swedish'),
            ('tr-TR', 'Turkish'),
            ('uk-UA', 'Ukrainian'),
            ('vi-VN', 'Vietnamese'),
            ('zh-CN', 'Chinese (Mandarin)'),
        ]

    def _get_gather_action_url(self):
        api_url = self.env['connect.settings'].get_param('api_url')
        for rec in self:
            rec.gather_action_url = callback_url(api_url,
                'telnyx/webhook/callflow/{}/gather'.format(rec.id))

    @api.model
    @api.private
    def gather_action(self, flow_id, request):
        flow = self.sudo().browse(flow_id).exists()
        response = VoiceResponse()
        raw = str(request.get('attempt', '1'))
        sid = request.get('CallSid')
        if (not flow or request.get('CallStatus') in CALL_END_STATUSES
                or self.env['connect.call']._telnyx_call_for_sid(sid)._telnyx_dial_ended(sid)
                or not re.fullmatch(r'[1-9]|10', raw) or int(raw) > flow.gather_attempts):
            response.hangup()
            return response
        attempt = int(raw)
        digits = (request.get('Digits') or '').strip()
        speech = (request.get('SpeechResult') or '').strip()
        silent = request.get('silence') == '1' or not (digits or speech)
        if not silent:
            choices = flow.choices.filtered(
                lambda c: (digits and c.choice_digits == digits)
                or (speech and (c.speech or '').strip() and re.search(
                    r'(?<!\w)' + re.escape(c.speech.strip().casefold()) + r'(?!\w)', speech.casefold())))
            if choices:
                return choices[0].exten.render(request=request)
            if flow.invalid_exten:
                return flow.invalid_exten.render(request=request)
        elif flow.silence_action != 'retry':
            return flow._finish_menu(request, flow.silence_action, flow.silence_exten)
        if attempt >= flow.gather_attempts:
            return flow._finish_menu(request, flow.exhausted_action, flow.exhausted_exten,
                                     flow.exhausted_message)
        return flow._render_standard_flow(request, invalid_input=not silent,
                                          attempt=attempt + 1, silence=silent)

    def _finish_menu(self, request, action, extension, message=None):
        response = VoiceResponse()
        if message:
            response.say(message, language=self.language, voice=self._get_say_voice())
        if action == 'continue':
            return self._after_menu(request, response)
        if action == 'extension' and extension and extension._stored_dst() != self:
            result = extension.render(request=request)
            if not message:
                return result
            response.append_response(result)
        else:
            response.hangup()
        return response

    def _get_gather_hints(self):
        self.ensure_one()
        hints = (self.gather_hints or '').strip()
        if hints and 'speech' in (self.gather_input_type or ''):
            return hints
        return None

    def _get_assigned_salesperson(self, caller_id, company=None):
        users = self.env['connect.user'].sudo()
        if not self.route_to_salesperson:
            return users
        digits = strip_number(caller_id or '')
        if len(digits) < 3 or not digits.isascii() or not digits.isdigit():
            return users
        partners = find_partner_matches(
            self.env['res.partner'].sudo(), caller_id, (company or self.env.company).country_id.code,
            company)
        if len(partners) != 1 or not partners.user_id:
            return users
        if company and company not in partners.user_id.company_ids:
            return users
        return users.search([
            ('user', '=', partners.user_id.id),
            ('user.active', '=', True),
            ('user.share', '=', False),
        ], limit=1)

    def _get_ring_uris(self, users, caller_id, *, check_registration=False, deadline=None,
                       selected_flows=None, allowed_flows=None, company=None, extension=''):
        uris = []
        deadline = deadline or monotonic() + REGISTRATION_BUDGET
        client_headers = self.env['connect.user']._telnyx_from_header(caller_id, extension)
        user_callflows = self.env['connect.telnyx.user_callflow'].sudo()
        for user in users:
            if user._telnyx_dnd_active():
                continue
            callflows = user_callflows.search([
                ('callflow_type', 'in', ['sip', 'client']), ('user', '=', user.id),
            ], order='prio')
            for callflow in callflows:
                if allowed_flows is not None and callflow.id not in allowed_flows:
                    continue
                kind = callflow.callflow_type
                headers = client_headers if kind == 'client' else None
                phones = user._telnyx_usernames(kind, company)
                if check_registration:
                    phones = [username for username in phones if not user._telnyx_device_offline(
                        username, deadline, force=selected_flows is not None)]
                uris.extend(user._telnyx_credential_uri(username, headers) for username in phones)
                if phones and selected_flows is not None:
                    selected_flows.append(callflow.id)
        return uris

    @api.private
    def render(self, request=None, params=None):
        self.ensure_one()
        version = self.sudo().published_version_id
        if version and not (params or {}).get('invalid_input'):
            if len(version.graph) == 2 and any(n['type'] == 'form' for n in version.graph):
                return self._render_form(request, params)
            return version._enter_flow(request or {}, params)
        return self._render_form(request, params)

    def _render_form(self, request=None, params=None):
        self.ensure_one()
        request = request or {}
        invalid_input = (params or {}).get('invalid_input')
        if not invalid_input:
            closed = render_closed(self, request, params)
            if closed is not None:
                return closed
            caller_id = self.env['connect.user']._telnyx_caller(request)
            extension = self.env['connect.user']._telnyx_caller_extension(request)
            call = self.env['connect.call']._telnyx_call_for_sid(request.get('CallSid'))
            salesperson = self._get_assigned_salesperson(caller_id, call._telnyx_route_company())
            path = self.env.context.get('telnyx_forward_path', ())
            if path and (salesperson.id in path or call.telnyx_salesperson_flow):
                # A forwarded call must not start another salesperson loop.
                return self._render_standard_flow(request)
            uris = self._get_ring_uris(salesperson, caller_id, check_registration=bool(call),
                                       company=call._telnyx_route_company(), extension=extension)
            response = VoiceResponse()
            if uris:
                if call and not call.telnyx_salesperson_flow:
                    call.write({
                        'telnyx_salesperson': salesperson.id,
                        'telnyx_salesperson_flow': self.id,
                    })
                api_url = self.env['connect.settings'].sudo().get_param('api_url')
                response.append(self._build_dial(
                    api_url, caller_id, uris,
                    f'telnyx/webhook/callflow/{self.id}/salesperson_action',
                    parent=call._telnyx_prepare_offer(request.get('CallSid'), uris),
                    answerOnBridge=True, extension=extension,
                ))
                debug(self, pretty_xml(str(response)))
                return response
            if salesperson:
                fallback = salesperson._telnyx_fallback(
                    response, call, 'busy' if salesperson._telnyx_dnd_active() else 'unreachable',
                    request, salesperson=True)
                if fallback is not None:
                    return fallback
        return self._render_standard_flow(request, invalid_input=invalid_input)

    def _build_dial(self, api_url, caller_id, uris, action_path, record_calls=None, capture_policy=None,
                    parent=None, extension='', **attrs):
        route = self.record_calls if record_calls is None else record_calls
        attrs.update(self.env['connect.settings']._telnyx_dial_recording(route, policy=capture_policy, parent=parent))
        dial = Dial(callerId=caller_id, action=callback_url(api_url, action_path),
                    fromDisplayName=self.env['connect.user']._telnyx_display_name(extension), **attrs)
        status_url = callback_url(api_url, 'telnyx/webhook/callstatus')
        for uri in uris:
            dial.sip(uri, statusCallbackEvent='initiated answered completed', statusCallback=status_url)
        return dial

    def _render_standard_flow(self, request, invalid_input=False, attempt=1, silence=False):
        response = VoiceResponse()
        if silence:
            if self.silence_message:
                response.say(self.silence_message, language=self.language, voice=self._get_say_voice())
        elif invalid_input:
            if self.invalid_input_message:
                self.get_gather_invalid_input_message(response)
        elif self.intro_playlist:
            self.intro_playlist._play(response)
        has_prompt = self.prompt_sound or self.prompt_message
        # An intro playlist can be the only greeting of a menu.
        if self.gather_input and (has_prompt or self.choices):
            gather = Gather(
                action=f'{self.gather_action_url}?attempt={attempt}',
                method='POST',
                timeout=self.gather_timeout,
                numDigits=str(self.gather_digits),
                input=self.gather_input_type,
                language=self.language,
                hints=self._get_gather_hints(),
                # The default terminator would discard the # key instead of selecting it.
                finishOnKey='' if any('#' in (c.choice_digits or '') for c in self.choices) else None,
            )
            if has_prompt:
                self.get_prompt_message(gather)
            response.append(gather)
            # A fallback may bind the call to a mailbox. Wait for actual silence.
            routing = request.get('CallSid') or self.env.context.get('telnyx_inline_dial')
            if self.silence_action != 'continue' or (routing and (self.mailbox_id or self.ring_group)):
                response.redirect(f'{self.gather_action_url}?attempt={attempt}&silence=1', method='POST')
                return response
        elif has_prompt:
            self.get_prompt_message(response)
        return self._after_menu(request, response)

    def _after_menu(self, request, response):
        if self.ring_group:
            response.append_response(self.ring_group.render(request=request))
            return response
        api_url = self.env['connect.settings'].sudo().get_param('api_url')
        caller_id = self.env['connect.user']._telnyx_caller(request)
        extension = self.env['connect.user']._telnyx_caller_extension(request)
        call = self.env['connect.call']._telnyx_call_for_sid(request.get('CallSid'))
        uris = self._get_ring_uris(self.ring_users._telnyx_eligible_for_call(call), caller_id,
                                   company=call._telnyx_route_company(), extension=extension)
        if uris:
            if not caller_id or caller_id.startswith('sip:') or '@' in caller_id:
                default = self.env['connect.telnyx.outgoing_callerid'].sudo().search(
                    [('is_default', '=', True)], limit=1).number
                if caller_id and not default:
                    # Keep the menu or message already queued for this caller.
                    response.say('You must configure a default number for caller ID!')
                    return response
                caller_id = default or None
            response.append(self._build_dial(
                api_url, caller_id, uris, f'telnyx/webhook/{self._name}/call_action/{self.id}',
                parent=call._telnyx_prepare_offer(request.get('CallSid'), uris),
                extension=extension,
            ))
        else:
            if self.voicemail_enabled and self.mailbox_id:
                if not call and self.env.context.get('telnyx_inline_dial'):
                    raise ValidationError('Dial this mailbox call flow directly from your phone.')
                self.mailbox_id._record(response, request)
            elif self.voicemail_enabled and self.voicemail_prompt:
                self._render_voicemail(response, request)
            else:
                response.say('This callflow has no actions! Goodbye!')
                response.pause(length=1)
                response.hangup()
        debug(self, pretty_xml(str(response)))
        return response

    def _render_voicemail(self, response, request):
        api_url = self.env['connect.settings'].sudo().get_param('api_url')
        response.pause(length=1)
        self.get_voicemail_prompt_message(response)
        # Without an action Telnyx requests the current document again and
        # asks the caller to leave another message.
        response.record(
            action=callback_url(api_url, 'telnyx/webhook/callaction'),
            method='POST',
            maxLength=120,
            finishOnKey='#',
            playBeep=True,
            **self.env['connect.settings']._record_attributes(request.get('CallSid')),
            recordingStatusCallback=callback_url(api_url, 'telnyx/webhook/vm_recordingstatus'))

    @api.model
    def _on_salesperson_call_action(self, flow_id, request):
        response = VoiceResponse()
        reason = dial_outcome(request)
        callflow = self.sudo().browse(flow_id).exists()
        if reason and callflow:
            call = self.env['connect.call']._telnyx_call_for_sid(request.get('CallSid'))
            if call._telnyx_dial_ended(request.get('CallSid')):
                response.hangup()
                return response
            salesperson = call.telnyx_salesperson
            if call.telnyx_salesperson_flow == callflow and salesperson:
                fallback = salesperson._telnyx_fallback(
                    response, call, reason, request, salesperson=True)
                if fallback is not None:
                    return fallback
            return callflow._render_standard_flow(request)
        response.hangup()
        return response

    def get_prompt_message(self, response):
        if self.prompt_sound:
            self.prompt_sound._play(response)
            return
        debug(self, 'Saying prompt message for Call Flow {}'.format(self.name))
        response.say(
            self.prompt_message, language=self.language,
            voice=self._get_say_voice())

    def get_gather_invalid_input_message(self, response):
        response.say(
            self.invalid_input_message, language=self.language,
            voice=self._get_say_voice())

    def get_voicemail_prompt_message(self, response):
        response.say(
            self.voicemail_prompt, language=self.language,
            voice=self._get_say_voice())

    def _get_say_voice(self):
        self.ensure_one()
        return self.voice or self.env['connect.settings'].sudo().get_param(
            'telnyx_system_voice', TELNYX_SYSTEM_VOICE_DEFAULT)

    @api.model
    @api.private
    def on_call_action(self, flow_id, request):
        response = VoiceResponse()
        sid = request.get('CallSid')
        if dial_outcome(request) and not self.env['connect.call']._telnyx_call_for_sid(sid)._telnyx_dial_ended(sid):
            # Public webhook: its user cannot read the callflow record.
            callflow = self.sudo().browse(flow_id)
            if callflow.voicemail_enabled and callflow.mailbox_id:
                callflow.mailbox_id._record(response, request)
            elif callflow.voicemail_enabled and callflow.voicemail_prompt:
                callflow._render_voicemail(response, request)
            else:
                response.say('Sorry, I could not connect your call. Goodbye!')
                response.pause(length=1)
                response.hangup()
        else:
            response.hangup()
        debug(self, pretty_xml(str(response)))
        return response


class CallflowChoice(models.Model):
    _name = 'connect.telnyx.callflow_choice'
    _description = 'Telnyx Callflow Choice'

    callflow = fields.Many2one('connect.telnyx.callflow', required=True, ondelete='cascade')
    choice_digits = fields.Char(required=True)
    exten = fields.Many2one('connect.telnyx.exten', ondelete='restrict', required=True)
    speech = fields.Char()
