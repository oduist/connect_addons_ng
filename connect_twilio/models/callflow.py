# -*- coding: utf-8 -*-
import logging
from urllib.parse import urljoin
from odoo import fields, models, api
from odoo.exceptions import ValidationError
from twilio.twiml.voice_response import Gather, VoiceResponse, Client, Dial
from odoo.addons.connect.models.settings import debug
from .settings import MAX_EXTEN_LEN

logger = logging.getLogger(__name__)


class CallFlow(models.Model):
    _name = 'connect.twilio.callflow'
    _description = 'Twilio Call Flow'
    _order = 'name asc'

    name = fields.Char(required=True)
    exten = fields.Many2one('connect.twilio.exten', ondelete='set null', readonly=True, copy=False)
    exten_number = fields.Char(related='exten.number', store=True)
    language = fields.Selection(
        selection=lambda self: self._get_language_selection(),
        default='en-US',
        required=True,
        string='Language',
    )
    voice = fields.Char(required=True, default='Woman')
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
    invalid_input_message = fields.Text(default='We received wrong input. Please try again!')
    gather_digits = fields.Integer(required=True, default=1)
    choices = fields.One2many('connect.twilio.callflow_choice', 'callflow')
    ring_contact_manager = fields.Boolean('Ring contact manager first')
    ring_contact_manager_timeout = fields.Integer('Manager ring timeout', default=15)
    ring_contact_manager_prompt = fields.Text(
        'Manager prompt', default='Please wait while I connect you to your account manager.')
    ring_users = fields.Many2many('connect.user')
    record_calls = fields.Boolean()
    voicemail_prompt = fields.Text(
        help='Message played before recording callflow voicemail. '
             'Callflow voicemail takes precedence over user voicemail inside '
             'callflows; direct user routing keeps user voicemail behavior.')
    voicemail_enabled = fields.Boolean(
        help='Enable callflow voicemail after no callflow action handles the '
             'caller. Requires a voicemail prompt.')
    gather_action_url = fields.Char(compute='_get_gather_action_url')

    def create_extension(self):
        self.ensure_one()
        return self.env['connect.twilio.exten'].create_extension(self, self._name)

    @api.model
    def _get_language_selection(self):
        """Languages supported by Twilio Say (Polly).

        Codes are BCP-47 and are passed verbatim to Twilio Say.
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
        edge = self.env['connect.settings'].get_param('twilio_edge')
        for rec in self:
            rec.gather_action_url = urljoin(api_url,
                'twilio/webhook/callflow/{}/gather#e={}'.format(rec.id, edge))

    @api.model
    def gather_action(self, flow_id, request):
        callflow = self.browse(flow_id)
        # Twilio capitalizes and punctuates recognized speech ('Sales.').
        speech = (request.get('SpeechResult') or '').casefold()
        choice = callflow.choices.filtered(lambda x: x.choice_digits == request.get('Digits'))
        if not choice:
            # 'Technical support' also contains the phrase 'support'. The
            # longest phrase is the option the caller named.
            choice = callflow.choices.filtered(
                lambda x: (x.speech or '').strip() and x.speech.strip().casefold() in speech
            ).sorted(lambda x: len(x.speech.strip()), reverse=True)
        if not choice:
            logger.warning('No matching IVR choice in Twilio call flow %s', callflow.id)
            return callflow.render(request=request, params={'invalid_input': True})
        return choice[0].exten.render(request=request)

    def _get_gather_hints(self):
        self.ensure_one()
        hints = (self.gather_hints or '').strip()
        if hints and 'speech' in (self.gather_input_type or ''):
            return hints
        return None

    @api.constrains('ring_contact_manager', 'ring_contact_manager_timeout')
    def _check_manager_timeout(self):
        for flow in self:
            if flow.ring_contact_manager and not 5 <= flow.ring_contact_manager_timeout <= 60:
                raise ValidationError('Manager ring timeout must be between 5 and 60 seconds.')

    def _ring_manager(self, request):
        caller = request.get('Caller') or request.get('From') or ''
        if not self.env['connect.settings'].get_param('twilio_verify_requests'):
            return
        if not caller.startswith('+') or request.get('Direction', 'inbound') != 'inbound':
            return
        # Ambiguous ownership must not direct a customer to a different
        # account's salesperson. Leave those calls on the normal IVR.
        partners = self.env['res.partner'].sudo().search([('phone_mobile_search', '=', caller)], limit=2)
        if len(partners) != 1 or not partners.user_id.active:
            return
        manager = partners.user_id.connect_user[:1]
        if not manager or not manager.active:
            return
        flow = self.env['connect.twilio.user_callflow'].sudo().search([
            ('user', '=', manager.id), ('callflow_type', 'in', ['client', 'sip'])],
            order='prio, id', limit=1)
        if not flow:
            return
        settings = self.env['connect.settings']
        url = urljoin(settings.get_param('api_url'), 'twilio/webhook/callflow/%s/manager#e=%s' % (
            self.id, settings.get_param('twilio_edge')))
        response = VoiceResponse()
        if self.ring_contact_manager_prompt:
            response.say(self.ring_contact_manager_prompt, language=self.language, voice=self.voice)
        options = {'dial_action_url': url, 'ring_timeout': self.ring_contact_manager_timeout,
                   'record_calls': self.record_calls, 'CallerName': partners.name}
        renderer = manager.render_sip if flow.callflow_type == 'sip' else manager.render_client
        renderer(response, dict(request, Caller=caller), options)
        return response

    def _manager_result(self, data):
        if (data.get('DialCallStatus') in ('no-answer', 'busy', 'failed')
                and data.get('CallStatus') not in ('completed', 'canceled', 'failed', 'no-answer', 'busy')):
            return self.render(data, {'skip_manager': True})
        return '<Response><Hangup/></Response>'

    def render(self, request=None, params=None):
        self.ensure_one()
        request, params = request or {}, params or {}
        if self.ring_contact_manager and not (params.get('invalid_input') or params.get('skip_manager')):
            manager_dial = self._ring_manager(request)
            if manager_dial:
                return manager_dial
        api_url = self.env['connect.settings'].sudo().get_param('api_url')
        edge = self.env['connect.settings'].sudo().get_param('twilio_edge')
        status_url = urljoin(api_url, 'twilio/webhook/callstatus#e={}'.format(edge))
        action_url = urljoin(api_url, 'twilio/webhook/{}/call_action/{}#e={}'.format(self._name, self.id, edge))
        record_status_url = urljoin(api_url, 'twilio/webhook/recordingstatus#e={}&rp=ct,rt,5xx&rc=2'.format(edge))
        invalid_input = params.get('invalid_input')
        response = VoiceResponse()
        if invalid_input and self.invalid_input_message:
            self.get_gather_invalid_input_message(response)
        if self.prompt_message and self.gather_input:
            gather = Gather(
                action=self.gather_action_url,
                method='POST',
                timeout=self.gather_timeout,
                numDigits=str(self.gather_digits),
                input=self.gather_input_type,
                language=self.language,
                hints=self._get_gather_hints(),
            )
            self.get_prompt_message(gather)
            response.append(gather)
        elif self.prompt_message:
            self.get_prompt_message(response)
        callflows = self.env['connect.twilio.user_callflow'].sudo()
        for user in self.ring_users:
            callflows += callflows.search(
                [('callflow_type', 'in', ['sip', 'client']), ('user', '=', user.id)], order='prio')
        # A <Dial> without a destination fails. Continue to voicemail instead.
        if callflows:
            callerId = request.get('Caller') or request.get('From') or ''
            if callerId.startswith('sip:') or callerId.startswith('client:'):
                callerId = self.env['connect.twilio.outgoing_callerid'].sudo()._active().number
                if not callerId:
                    response = VoiceResponse()
                    response.say('You must configure a default number for caller ID!')
                    return response
            # After a menu choice Twilio reports the calling extension 101 as +101.
            callerId = self.env['connect.channel']._twilio_strip_exten_plus(callerId)
            if self.record_calls:
                dial = Dial(callerId=callerId, action=action_url,
                    record='record-from-answer-dual', recordingStatusCallbackEvent='completed absent', recordingStatusCallback=record_status_url)
            else:
                dial = Dial(callerId=callerId, action=action_url)
            for callflow in callflows:
                user = callflow.user
                if callflow.callflow_type == 'sip':
                    dial.sip('sip:{}'.format(user.uri),
                        statusCallbackEvent='answered completed',
                        statusCallback=status_url)
                else:
                    client = Client(
                        statusCallbackEvent='answered completed',
                        statusCallback=status_url)
                    client.identity(user.get_client_identity())
                    if callerId.isdigit() and len(callerId) <= MAX_EXTEN_LEN:
                        # The web phone finds the colleague by the bare extension.
                        client.parameter(name='From', value=callerId)
                    client.parameter(name='CallerName', value=callerId)
                    dial.append(client)
            response.append(dial)
        else:
            if self.voicemail_enabled and self.voicemail_prompt:
                self._render_voicemail(response)
            else:
                response.say('This callflow has no actions! Goodbye!')
                response.pause(length=1)
                response.hangup()
        debug(self, 'Rendered Twilio call flow %s' % self.id)
        return response

    def _render_voicemail(self, response):
        settings = self.env['connect.settings'].sudo()
        api_url = settings.get_param('api_url')
        edge = settings.get_param('twilio_edge')
        response.pause(length=1)
        self.get_voicemail_prompt_message(response)
        # Without an action Twilio requests the current document again and
        # asks the caller to leave another message.
        response.record(
            action=urljoin(api_url, 'twilio/webhook/callaction#e={}'.format(edge)),
            method='POST',
            maxLength=120,
            finishOnKey='#',
            playBeep=True,
            recordingStatusCallbackEvent='completed absent',
            recordingStatusCallback=urljoin(api_url, 'twilio/webhook/vm_recordingstatus#e={}&rp=ct,rt,5xx&rc=2'.format(edge)))

    def get_prompt_message(self, response):
        debug(self, 'Playing prompt for call flow %s' % self.id)
        response.say(self.prompt_message, language=self.language, voice=self.voice)

    def get_gather_invalid_input_message(self, response):
        response.say(self.invalid_input_message, language=self.language, voice=self.voice)

    def get_voicemail_prompt_message(self, response):
        response.say(self.voicemail_prompt, language=self.language, voice=self.voice)

    @api.model
    def on_call_action(self, flow_id, request):
        response = VoiceResponse()
        if request.get('DialCallStatus') != 'completed':
            callflow = self.browse(flow_id)
            if callflow.voicemail_enabled and callflow.voicemail_prompt:
                callflow._render_voicemail(response)
            else:
                response.say('Sorry, I could not connect your call. Goodbye!')
                response.pause(length=1)
                response.hangup()
        else:
            response.hangup()
        debug(self, 'Rendered dial result for call flow %s' % flow_id)
        return response


class CallflowChoice(models.Model):
    _name = 'connect.twilio.callflow_choice'
    _description = 'Twilio Callflow Choice'

    callflow = fields.Many2one('connect.twilio.callflow', required=True, ondelete='cascade')
    choice_digits = fields.Char(required=True)
    exten = fields.Many2one('connect.twilio.exten', ondelete='restrict', required=True)
    speech = fields.Char()
