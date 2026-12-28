# -*- coding: utf-8 -*-
import json
import logging

from odoo import fields, models, api

from odoo.addons.connect.models.settings import debug
from .channel import VONAGE_FAIL_STATUSES
from .settings import is_vonage_caller_number, to_vonage_number

logger = logging.getLogger(__name__)


class CallFlow(models.Model):
    _name = 'connect.vonage.callflow'
    _description = 'Vonage Call Flow'
    _order = 'name asc'

    name = fields.Char(required=True)
    exten = fields.Many2one('connect.vonage.exten', ondelete='set null', readonly=True, copy=False)
    exten_number = fields.Char(related='exten.number', store=True)
    language = fields.Selection(
        selection=lambda self: self._get_language_selection(),
        default='en-US',
        required=True,
        string='Language',
    )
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
    choices = fields.One2many(
        'connect.vonage.callflow_choice', 'callflow', copy=True)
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
        return self.env['connect.vonage.exten'].create_extension(self, self._name)

    @api.model
    def _get_language_selection(self):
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
        for rec in self:
            rec.gather_action_url = self.env[
                'connect.settings'].get_vonage_webhook_url(
                    'callflow/{}/input'.format(rec.id))

    @api.private
    @api.model
    def gather_action(self, flow_id, request):
        """Input action event handler (the Twilio Gather analog)."""
        callflow = self.browse(flow_id)
        digits = (request.get('dtmf') or {}).get('digits') or ''
        speech_results = (request.get('speech') or {}).get('results') or []
        speech_text = (speech_results[0].get('text') or '') if speech_results else ''
        if not digits and not speech_text:
            return callflow.render(request=request, params={'timed_out': True})
        # Recognized speech is often in lower case.
        choice = callflow.choices.filtered(
            lambda x: (digits and x.choice_digits == digits) or
                ((x.speech or '').strip() and x.speech.strip().casefold()
                    in speech_text.casefold()))
        if not choice:
            logger.warning(
                'Gather choice digits: %s, speech: %s not found in '
                'Call Flow %s', digits, speech_text, callflow.name)
            return callflow.render(
                request=request, params={'invalid_input': True})
        return choice[0].exten.render(request=request)

    @api.private
    def render(self, request={}, params={}):
        self.ensure_one()
        request = dict(request or {})
        params = dict(params or {})
        settings = self.env['connect.settings']
        vm_recording_url = settings.get_vonage_webhook_url('vm_recording')
        invalid_input = params.get('invalid_input')
        ncco = []
        if invalid_input and self.invalid_input_message:
            self.get_gather_invalid_input_message(ncco)
        if self.prompt_message and self.gather_input and not params.get('timed_out'):
            self.get_prompt_message(ncco, barge_in=True)
            input_action = {
                'action': 'input',
                'type': self.gather_input_type.split(),
                'eventUrl': [self.gather_action_url],
                'eventMethod': 'POST',
            }
            if 'dtmf' in self.gather_input_type:
                input_action['dtmf'] = {
                    # Vonage accepts up to 20 digits.
                    'maxDigits': min(max(self.gather_digits, 1), 20),
                    # And waits 1 to 600 seconds.
                    'timeOut': min(max(self.gather_timeout, 1), 600),
                }
            if 'speech' in self.gather_input_type:
                speech = {'language': self.language}
                if self.gather_hints:
                    speech['context'] = [
                        k.strip() for k in self.gather_hints.split(',')]
                input_action['speech'] = speech
            ncco.append(input_action)
            debug(self, json.dumps(ncco, indent=2))
            return ncco
        elif self.prompt_message and not params.get('timed_out'):
            self.get_prompt_message(ncco)
        clients = self.ring_users.filtered(
            lambda u: u.vonage_client_enabled and u.vonage_username)
        if clients:
            callerId = self.env['connect.channel']._vonage_endpoint_to_uri(
                request.get('from')).lstrip('+')
            if not is_vonage_caller_number(callerId):
                # Web phone, SIP or withheld: Vonage needs a phone number.
                default_callerid = self.env[
                    'connect.vonage.outgoing_callerid'].sudo().search(
                        [('is_default', '=', True)], limit=1)
                callerId = to_vonage_number(default_callerid.number or '')
            # Without any number, let Vonage pick one of the application's.
            caller = {'from': callerId} if callerId else {'randomFromNumber': True}
            if self.record_calls:
                ncco.append({
                    'action': 'record',
                    'format': 'mp3',
                    'split': 'conversation',
                    'eventUrl': [
                        settings.get_vonage_webhook_url('recording')],
                    'eventMethod': 'POST',
                })
            # Vonage connect takes a single endpoint, so users ring
            # sequentially in priority order: the NCCO advances to the
            # next action when a connect is unanswered (ADR-149).
            for user in clients:
                ncco.append({
                    'action': 'connect',
                    'endpoint': [{
                        'type': 'app',
                        'user': user.vonage_username,
                    }],
                    **caller,
                    'timeout': user._vonage_get_ring_timeout(),
                    # Without this Vonage may not wait for the answer and run
                    # the next connect and the voicemail at once.
                    'eventType': 'synchronous',
                    'eventUrl': [
                        settings.get_vonage_webhook_url('event')],
                    'eventMethod': 'POST',
                })
            # After the last unanswered connect, fall through to
            # voicemail (or hang up).
            if self.voicemail_enabled and self.voicemail_prompt:
                self.get_voicemail_prompt_message(ncco)
                ncco.append(self._make_vm_record_action(vm_recording_url))
        else:
            if self.voicemail_enabled and self.voicemail_prompt:
                self.get_voicemail_prompt_message(ncco)
                ncco.append(self._make_vm_record_action(vm_recording_url))
            else:
                ncco.append({
                    'action': 'talk',
                    'text': 'This callflow has no actions! Goodbye!',
                    'language': self.language,
                })
        debug(self, json.dumps(ncco, indent=2))
        return ncco

    def _make_vm_record_action(self, vm_recording_url):
        return {
            'action': 'record',
            'format': 'mp3',
            'endOnKey': '#',
            'beepStart': True,
            'timeOut': 120,
            'eventUrl': [vm_recording_url],
            'eventMethod': 'POST',
        }

    def get_prompt_message(self, ncco, barge_in=False):
        debug(self, 'Saying prompt message for Call Flow {}'.format(self.name))
        action = {
            'action': 'talk',
            'text': self.prompt_message,
            'language': self.language,
        }
        if barge_in:
            action['bargeIn'] = True
        ncco.append(action)

    def get_gather_invalid_input_message(self, ncco):
        ncco.append({
            'action': 'talk',
            'text': self.invalid_input_message,
            'language': self.language,
        })

    def get_voicemail_prompt_message(self, ncco):
        ncco.append({
            'action': 'talk',
            'text': self.voicemail_prompt,
            'language': self.language,
        })

    @api.private
    @api.model
    def on_call_action(self, flow_id, request):
        """Synchronous connect event handler for callflow-dialed legs."""
        self.env['connect.call'].vonage_on_voice_event(request)
        if request.get('status') not in VONAGE_FAIL_STATUSES:
            return None
        ncco = []
        callflow = self.browse(flow_id)
        if callflow.voicemail_enabled and callflow.voicemail_prompt:
            vm_recording_url = self.env[
                'connect.settings'].get_vonage_webhook_url('vm_recording')
            ncco.append({
                'action': 'talk',
                'text': callflow.voicemail_prompt,
                'language': callflow.language,
            })
            ncco.append(callflow._make_vm_record_action(vm_recording_url))
        else:
            ncco.append({
                'action': 'talk',
                'text': 'Sorry, I could not connect your call. Goodbye!',
            })
        debug(self, json.dumps(ncco, indent=2))
        return ncco


class CallflowChoice(models.Model):
    _name = 'connect.vonage.callflow_choice'
    _description = 'Vonage Callflow Choice'

    callflow = fields.Many2one('connect.vonage.callflow', required=True, ondelete='cascade')
    choice_digits = fields.Char(required=True)
    exten = fields.Many2one('connect.vonage.exten', ondelete='restrict', required=True)
    speech = fields.Char()
