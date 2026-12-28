# -*- coding: utf-8 -*-
import logging
from odoo import fields, models, api
from .voiceml_response import Gather, VoiceResponse, Dial
from odoo.addons.connect.models.settings import debug
from .settings import system_only
from .voiceml import pretty_xml

logger = logging.getLogger(__name__)


class CallFlow(models.Model):
    _name = 'connect.voicetel.callflow'
    _description = 'VoiceTel Call Flow'
    _order = 'name asc'

    name = fields.Char(required=True)
    exten = fields.Many2one('connect.voicetel.exten', ondelete='set null', readonly=True, copy=False)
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
    choices = fields.One2many('connect.voicetel.callflow_choice', 'callflow', copy=True)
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
        return self.env['connect.voicetel.exten'].create_extension(self, self._name)

    @api.model
    def _get_language_selection(self):
        """Languages offered for <Say>.

        Codes are BCP-47 and are passed verbatim to the VoiceML Say verb.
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
        settings = self.env['connect.settings'].sudo()
        for rec in self:
            rec.gather_action_url = settings.voicetel_webhook_url(
                'voicetel/webhook/callflow/{}/gather'.format(rec.id))

    @system_only
    @api.model
    def gather_action(self, flow_id, request):
        callflow = self.browse(flow_id)
        choice = callflow.choices.filtered(
            lambda x: x.choice_digits == request.get('Digits'))
        if not choice:
            # Recognized speech is capitalized and punctuated ('Sales.').
            # 'Technical support' also contains the phrase 'support': the
            # longest phrase is the option the caller named.
            speech = (request.get('SpeechResult') or '').casefold()
            choice = callflow.choices.filtered(
                lambda x: (x.speech or '').strip() and x.speech.strip().casefold() in speech
            ).sorted(lambda x: len(x.speech.strip()), reverse=True)
        if not choice:
            logger.warning('No matching choice in VoiceTel call flow %s', callflow.id)
            return callflow.render(request=request, params={'invalid_input': True})
        return choice[0].exten.render(request=request)

    def _get_gather_hints(self):
        self.ensure_one()
        hints = (self.gather_hints or '').strip()
        if hints and 'speech' in (self.gather_input_type or ''):
            return hints
        return None

    @system_only
    def render(self, request=None, params=None):
        self.ensure_one()
        request = dict(request or {})
        params = dict(params or {})
        settings = self.env['connect.settings'].sudo()
        status_url = settings.voicetel_webhook_url('voicetel/webhook/callstatus')
        action_url = settings.voicetel_webhook_url(
            'voicetel/webhook/{}/call_action/{}'.format(self._name, self.id))
        record_status_url = settings.voicetel_webhook_url('voicetel/webhook/recordingstatus')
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
        # A <Dial> without a destination fails. Continue to voicemail instead.
        ring_users = self.ring_users.filtered(
            lambda u: u.voicetel_sip_enabled and u.voicetel_uri)
        if ring_users:
            # A menu choice reports the calling extension 101 as +101.
            callerId = self.env['connect.channel']._strip_exten_plus(
                request.get('Caller')) or ''
            if callerId.startswith('sip:') or callerId.startswith('client:'):
                callerId = self.env['connect.voicetel.outgoing_callerid'].sudo().search(
                    [('is_default', '=', True)], limit=1).number
                if not callerId:
                    response = VoiceResponse()
                    response.say('You must configure a default number for caller ID!')
                    return response
            else:
                # A registered device reports its bare username.
                caller_user = self.env['connect.user']._voicetel_request_user(request)
                if caller_user:
                    callerId = caller_user.voicetel_caller_id()
            callerId = callerId or None
            if self.record_calls:
                dial = Dial(callerId=callerId, action=action_url,
                    record='record-from-answer-dual', recordingStatusCallback=record_status_url)
            else:
                dial = Dial(callerId=callerId, action=action_url)
            for user in ring_users:
                # One <Sip> per user: the registrar rings every device
                # registered with that credential, browser phone included.
                dial.sip('sip:{}'.format(user.voicetel_uri),
                    statusCallbackEvent='answered completed',
                    statusCallback=status_url)
            response.append(dial)
        else:
            if self.voicemail_enabled and self.voicemail_prompt:
                self._render_voicemail(response)
            else:
                response.say('This callflow has no actions! Goodbye!')
                response.pause(length=1)
                response.hangup()
        debug(self, pretty_xml(str(response)))
        return response

    def _render_voicemail(self, response):
        settings = self.env['connect.settings'].sudo()
        response.pause(length=1)
        self.get_voicemail_prompt_message(response)
        # Without an action VoiceML requests the current document again and
        # asks the caller to leave another message.
        response.record(
            action=settings.voicetel_webhook_url('voicetel/webhook/callaction'),
            method='POST',
            maxLength=120,
            finishOnKey='#',
            playBeep=True,
            recordingStatusCallback=settings.voicetel_webhook_url(
                'voicetel/webhook/vm_recordingstatus'))

    def get_prompt_message(self, response):
        debug(self, 'Saying prompt message for Call Flow {}'.format(self.name))
        response.say(self.prompt_message, language=self.language, voice=self.voice)

    def get_gather_invalid_input_message(self, response):
        response.say(self.invalid_input_message, language=self.language, voice=self.voice)

    def get_voicemail_prompt_message(self, response):
        response.say(self.voicemail_prompt, language=self.language, voice=self.voice)

    @system_only
    @api.model
    def voicetel_on_call_action(self, flow_id, request):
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
        debug(self, pretty_xml(str(response)))
        return response


class CallflowChoice(models.Model):
    _name = 'connect.voicetel.callflow_choice'
    _description = 'VoiceTel Callflow Choice'

    callflow = fields.Many2one('connect.voicetel.callflow', required=True, ondelete='cascade')
    choice_digits = fields.Char(required=True)
    exten = fields.Many2one('connect.voicetel.exten', ondelete='restrict', required=True)
    speech = fields.Char()
