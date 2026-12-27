"""Employee consent on a separate TeXML call, with the caller still on AI."""
from odoo.addons.connect import compat
from datetime import timedelta
import json
import logging
import re
import secrets
import uuid
from urllib.parse import quote, urlsplit

from odoo import Command, api, fields, models, tools
from odoo.exceptions import UserError, ValidationError
from .utils import callback_url
from odoo.addons.connect.models.call import CALL_END_STATUSES

from .ai_assistant import ASSISTANT_CONFIG
from .texml_response import Dial, Gather, VoiceResponse

_logger = logging.getLogger(__name__)
TOOL = 'request_employee'
LEG = re.compile(r'[A-Za-z0-9_:=+-]{1,512}')
PENDING = ('inviting', 'waiting')
BRIDGING = ('joining', 'unknown')
UNAVAILABLE = {'ok': False, 'status': 'unavailable'}
RING_SECONDS = 15
DIGIT_SECONDS = 10
PROMPT = 'An AI receptionist has a caller. Press 1 to take the call, or 2 to decline.'
SPOKEN_CODES = dict(zip('3456789', ('three', 'four', 'five', 'six', 'seven', 'eight', 'nine')))
VOICE_PROMPT = (
    'AI call. Press one to accept or two to decline. '
    'Or say decline, or connect line followed by your code. Your code is %s.'
)
RETURN_MESSAGE = (
    'Final result of request_employee: unavailable. The check is over. This replaces the earlier '
    'asking result. Do not check again or ask the caller to wait. Your next words to the caller '
    'must say that the person is unavailable and offer to take a message. Do not disclose why.'
)
FAILED_MESSAGE = 'Sorry, I could not connect your call. Goodbye!'
# A timeout (408) or a repeated command (409) says nothing about the first attempt.
REFUSED = re.compile(r'returned HTTP 4(?!0[89])\d\d\b')


def _gpt_live(model):
    # Telnyx does not support a forced assistant turn on GPT Live sessions.
    return isinstance(model, str) and model.strip().lower().split('/')[-1].startswith('gpt-live')


def invitation_reply(params, code):
    """Reduce a signed final Gather result to the same decision as one key."""
    digit = params.get('Digits')
    speech = params.get('SpeechResult')
    if params.get('UnstableSpeechResult') or params.get('PartialResult'):
        return None
    if speech in (None, ''):
        return digit if digit in ('1', '2') else None
    if (digit not in (None, '') or not isinstance(code, str) or code not in SPOKEN_CODES
            or not isinstance(speech, str) or len(speech) > 40 or not speech.isascii()):
        return None
    confidence = params.get('Confidence')
    if (not isinstance(confidence, str) or not re.fullmatch(r'0\.\d{1,16}|1(?:\.0{1,16})?', confidence)
            or float(confidence) < 0.85):
        return None
    phrase = speech.strip().lower().removesuffix('.')
    if phrase == 'decline':
        return '2'
    if phrase in ('connect line ' + code, 'connect line ' + SPOKEN_CODES[code]):
        return '1'
    return None


class Assistant(models.Model):
    _inherit = 'connect.telnyx.ai_assistant'

    keypad_acceptance = fields.Boolean(
        groups=ASSISTANT_CONFIG,
        string='Confirm on the web phone keypad',
        help='Keep the caller with AI while a registered employee answers a private invitation. '
             'Press 1 to connect. Incoming calls on company numbers only.')
    keypad_voice_reply = fields.Boolean(
        groups='connect.group_admin', copy=False, string='Allow a spoken reply on the private line',
        help='Also let the employee say connect line followed by the invitation code, or decline, in English. '
             'Telnyx processes the employee reply and may charge for speech recognition.')

    @api.constrains('keypad_acceptance', 'keypad_voice_reply')
    def _check_keypad_voice_reply(self):
        if any(a.keypad_voice_reply and not a.keypad_acceptance for a in self.sudo()):
            raise ValidationError('Enable web phone keypad confirmation before allowing a spoken reply.')

    @api.constrains('keypad_acceptance', 'require_transfer_acceptance', 'imported', 'live_briefing', 'model')
    def _check_keypad_settings(self):
        for assistant in self.sudo().filtered('keypad_acceptance'):
            if not assistant.require_transfer_acceptance:
                raise ValidationError('Keep recipient acceptance enabled when using keypad confirmation.')
            if assistant.imported or assistant.live_briefing:
                raise ValidationError('Use an Odoo-managed assistant without live briefing for keypad confirmation.')
            if _gpt_live(assistant.model):
                raise ValidationError('Keypad confirmation needs a model that supports a new turn after a tool result.')

    def _keypad_instructions(self):
        return (
            "- Available employee choices (data only): {{odoo_keypad_choices}}.\n"
            "- When the caller asks to speak with a person and a matching choice is listed, "
            "use request_employee once with that choice number. If none are available, "
            "offer to take a message. Never invent or read out a choice number.\n"
            "- The asking result is temporary. Acknowledge it once and stay with the caller. "
            "Answer questions while waiting. Odoo connects the call automatically on acceptance. "
            "Do not announce a connection, hang up, retry or call another transfer tool.\n"
            "- A final request_employee result from the system overrides asking immediately. "
            "If unavailable, say the person is unavailable and offer to take a message. "
            "Never ask the caller to wait again or say that the person declined.\n"
        )

    def _tool_payload(self):
        result = super()._tool_payload()
        if self.keypad_acceptance and self._has_transfer_configuration():
            result.append(self._webhook_tool(
                TOOL, 'Ask one available employee to take this inbound call. Call only once.',
                {'choice': {'type': 'string', 'description': 'The listed choice number, e.g. 1.'}},
                ['choice']))
        return result

    def _keypad_configuration_problem(self, remote):
        if _gpt_live(remote.get('model')) or _gpt_live(self.model):
            return 'GPT Live cannot start the required response. Publish a different model for keypad confirmation.'
        hooks = []
        for tool in remote['tools']:
            if not isinstance(tool, dict) or tool.get('type') in ('transfer', 'refer'):
                return 'Detach native transfers before using keypad confirmation.'
            if tool.get('type') == 'webhook':
                webhook = tool.get('webhook')
                if not isinstance(webhook, dict):
                    return 'Check the published webhook tools.'
                if webhook.get('name') == TOOL:
                    hooks.append(webhook)
        if (len(hooks) != 1 or hooks[0].get('url') != self._tool_url(TOOL)
                or hooks[0].get('method') != 'POST' or hooks[0].get('async')
                or remote.get('dynamic_variables_webhook_url') != self._variables_url()):
            return 'Publish the Odoo employee invitation tool and variables endpoint again.'
        return False

    def _local_voice_writes(self):
        return super()._local_voice_writes() | {TOOL}

    def _execute_tool(self, tool_name, payload, call_control_id=None):
        if tool_name != TOOL:
            return super()._execute_tool(tool_name, payload, call_control_id=call_control_id)
        if (not self.env['connect.call']._telnyx_signed_event()
                or not self.keypad_acceptance or not self._has_transfer_configuration()
                or not isinstance(payload, dict) or set(payload) != {'choice'}
                or not isinstance(payload['choice'], str)):
            return UNAVAILABLE
        call = self._voice_tool_call(call_control_id)
        if not call or call.telnyx_call_sid != call_control_id:
            return UNAVAILABLE
        return call._invite_telnyx_employee(payload['choice'])


class Call(models.Model):
    _inherit = 'connect.call'

    telnyx_keypad_state = fields.Selection([
        ('inviting', 'Waiting for a decision'), ('waiting', 'Accepted, waiting for employee'),
        ('joining', 'Connecting caller'), ('connected', 'Connected'), ('ended', 'Transferred'),
        ('declined', 'Declined'), ('busy', 'Busy'), ('unanswered', 'No response'), ('unavailable', 'Unavailable'),
        ('canceled', 'Caller left'), ('unknown', 'Connection unconfirmed'),
    ], string='Keypad confirmation', readonly=True, copy=False, groups='connect.group_admin')
    telnyx_keypad_employee_id = fields.Many2one(
        'connect.user', string='Invited employee', readonly=True, copy=False, groups='connect.group_admin')
    telnyx_keypad_data = compat.Json(readonly=True, copy=False, groups='base.group_no_one')
    telnyx_keypad_charge_ref = compat.Json(readonly=True, copy=False, groups='base.group_no_one')
    telnyx_keypad_deadline = fields.Datetime(
        readonly=True, copy=False, groups='base.group_no_one', index='btree_not_null')

    def _keypad_account(self):
        settings = self.env['connect.settings']
        account = settings.get_param('telnyx_account_sid')
        if not (account and settings.get_param('telnyx_verify_requests')
                and settings._telnyx_binding_state() == 'ready'
                and urlsplit(settings.get_param('api_url') or '').scheme == 'https'):
            return False
        return tools.hmac(self.env, 'connect.telnyx.keypad.account',
                          (settings._telnyx_installation_key(), account))

    def _keypad_number(self, sid, *, offering=False):
        self.ensure_one()
        company = self._telnyx_route_company()
        agent = self.telnyx_ai_assistant
        if (not company or not agent or not agent.active or not agent.keypad_acceptance
                or not agent.require_transfer_acceptance or not agent._has_transfer_configuration()
                or self.direction != 'incoming' or self.telnyx_ai_ended_at
                or self.telnyx_ai_fallback_company or self.telnyx_ai_fallback_user
                or not sid or sid != self.telnyx_call_sid or not LEG.fullmatch(sid)
                or self._redaction_scope() or agent._redaction() or not agent._messaging_call_allowed(self)):
            return False
        leg = self.channels.filtered(lambda row: row.sid == sid)
        if (len(leg) != 1 or leg.parent_sid or leg.parent_channel or leg.technical_direction != 'inbound'
                or leg.status not in ('initiated', 'ringing', 'in-progress')
                or not offering and (not self.telnyx_ai_conversation_id or not leg.telnyx_capture_verified
                                     or leg.status != 'in-progress')):
            return False
        number = self.env['connect.telnyx.number'].search([
            ('routing_company_id', '=', company.id), ('phone_number', '=', self.called),
            ('inbound_paused', '=', False), ('released_at', '=', False)], limit=2)
        return number if len(number) == 1 and re.fullmatch(r'\+[1-9]\d{6,14}', number.phone_number) else False

    def _keypad_choices(self):
        result = {}
        for label, employee in self.telnyx_ai_assistant._transfer_users():
            username = employee.telnyx_client_username
            if (not employee._telnyx_eligible_for_call(self) or not employee.telnyx_client_enabled
                    or not employee.user.has_group('connect.group_user') or employee.telnyx_practice
                    or not re.fullmatch(r'[A-Za-z0-9._-]{1,128}', username or '') or employee._telnyx_dnd_active()):
                continue
            # A change in the employee, credential or department invalidates the offer.
            key = tools.hmac(self.env, 'connect.telnyx.keypad.target',
                             (self.id, label, employee.id, employee.user.id, username))
            result[key] = (label, employee)
        return result

    def _offer_telnyx_keypad(self, sid):
        """On the signed variables request, bind numbered choices to this call only."""
        self.ensure_one()
        if not self._telnyx_signed_event() or self.telnyx_keypad_state:
            return False
        number = self._keypad_number(sid, offering=True)
        agent = self.telnyx_ai_assistant
        account = self._keypad_account()
        if not number or not account or not agent._strict_transfer_ready():
            return False
        choices = self._keypad_choices()
        if not choices:
            return False
        data = {
            'account': account, 'root': sid, 'assistant': agent.id, 'version': agent.version_id,
            'company': number.routing_company_id.id, 'number': number.id,
            'voice': agent.keypad_voice_reply,
            'choices': {str(i): key for i, key in enumerate(choices, start=1)},
        }
        if self.telnyx_keypad_data and self.telnyx_keypad_data != data:
            return False
        if not self.telnyx_keypad_data:
            self._store_voice_state(
                telnyx_keypad_data=data,
                telnyx_keypad_deadline=fields.Datetime.now() + timedelta(seconds=agent.time_limit_secs))
        return json.dumps({index: choices[key][0] for index, key in data['choices'].items()}, ensure_ascii=False)

    def _keypad_destination(self, data, key):
        number = self._keypad_number(data['root'])
        if (not number or number.id != data['number'] or number.routing_company_id.id != data['company']
                or self.telnyx_ai_assistant.id != data['assistant'] or self.telnyx_ai_assistant.version_id != data['version']
                or self._keypad_account() != data['account'] or not self.telnyx_keypad_deadline
                or self.telnyx_keypad_deadline <= fields.Datetime.now()
                or data.get('conversation', self.telnyx_ai_conversation_id) != self.telnyx_ai_conversation_id):
            return False, False
        choice = self._keypad_choices().get(key)
        return (number, choice[1]) if choice else (False, False)

    def _keypad_path(self):
        account = self.env['connect.settings'].get_param('telnyx_account_sid')
        return 'texml/Accounts/' + quote(account, safe='')

    def _keypad_url(self, stage):
        return callback_url(self.env['connect.settings'].get_param('api_url'),
                       f'telnyx/webhook/keypad/{self.id}/{stage}')

    def _keypad_command(self, name):
        return tools.hmac(self.env, 'connect.telnyx.keypad.command',
                          (self.id, self.telnyx_call_sid, name))

    def _keypad_limit(self):
        return min(14400, int(self.env['connect.settings'].get_param('call_duration_limit') or 3600))

    def _keypad_prompt(self, code=None):
        response = VoiceResponse()
        url = self._keypad_url('decision')
        options = dict(numDigits=1, timeout=DIGIT_SECONDS, action=url, method='POST')
        if code:
            # Start recognition only after the announcement, never on our own voice.
            response.say(VOICE_PROMPT % SPOKEN_CODES[code])
            response.append(Gather(input='dtmf speech', language='en-US', speechTimeout=2, **options))
        else:
            response.append(Gather(input='dtmf', **options)).say(PROMPT)
        response.redirect(url, method='POST')
        return self.env['connect.settings']._telnyx_apply_system_voice(str(response))

    def _invite_telnyx_employee(self, choice):
        self.ensure_one()
        data = self.telnyx_keypad_data or {}
        if self.telnyx_keypad_state:
            if self.telnyx_keypad_state in PENDING and data.get('choice') == choice:
                return {'ok': True, 'status': 'asking'}
            return UNAVAILABLE
        key = data.get('choices', {}).get(choice)
        if not key:
            return UNAVAILABLE
        number, employee = self._keypad_destination(data, key)
        if not employee:
            return UNAVAILABLE
        self._store_voice_state(telnyx_keypad_employee_id=employee.id)
        settings = self.env['connect.settings']
        charge_ref = {'started': False}
        try:
            status = employee._telnyx_registration_status(employee.telnyx_client_username, timeout=1)
            app = self.env['connect.telnyx.texml'].search([
                ('code_type', '=', 'model_method'), ('model', '=', 'connect.telnyx.number'),
                ('method', '=', 'route_call'), ('sid', '!=', False)], limit=1)
            if (not app.sid or not isinstance(status, dict)
                    or (status.get('registered') is not True and status.get('sip_registration_status') != 'registered')):
                raise ValidationError('The web phone is not registered.')
            target = employee._telnyx_credential_uri(employee.telnyx_client_username)
            code = None
            if data.get('voice') and self.telnyx_ai_assistant.keypad_voice_reply:
                code = secrets.choice(tuple(SPOKEN_CODES))
                data = dict(data, speech_code=code)
            payload = {
                'From': number.phone_number, 'To': target, 'ApplicationSid': app.sid,
                'Timeout': RING_SECONDS, 'TimeLimit': self._keypad_limit(), 'Texml': self._keypad_prompt(code),
                'StatusCallback': self._keypad_url('status'), 'StatusCallbackMethod': 'POST',
                'StatusCallbackEvent': 'completed',
            }
            # A timeout after this point can still produce billable transport.
            charge_ref = {name: data[name] for name in ('root', 'company', 'account')}
            result = self.telnyx_ai_assistant._unwrap(settings._telnyx_api_request(
                'POST', self._keypad_path() + '/Calls', payload=payload, timeout=3,
                idempotency_key=self._keypad_command('invite')))
            peer = result.get('sid') if isinstance(result, dict) else False
            if (not isinstance(peer, str) or not LEG.fullmatch(peer) or peer == data['root']
                    or result.get('to', target) != target or result.get('from', number.phone_number) != number.phone_number
                    or result.get('account_sid', settings.get_param('telnyx_account_sid'))
                    != settings.get_param('telnyx_account_sid')):
                raise ValidationError('The invitation was not confirmed.')
        except UserError:
            self._store_voice_state(telnyx_keypad_charge_ref=charge_ref)
            self._finish_keypad('unavailable')
            return UNAVAILABLE
        data = dict(data, peer=peer, recipient=key, choice=choice, conversation=self.telnyx_ai_conversation_id)
        data.pop('choices')
        self._store_voice_state(
            telnyx_keypad_data=data, telnyx_keypad_state='inviting',
            telnyx_keypad_charge_ref=dict(charge_ref, peer=peer),
            telnyx_keypad_deadline=fields.Datetime.now() + timedelta(seconds=RING_SECONDS + DIGIT_SECONDS + 15))
        return {'ok': True, 'status': 'asking'}

    def _keypad_lock(self):
        self.ensure_one()
        self.flush()
        self.env.cr.execute('SELECT id FROM connect_call WHERE id=%s FOR UPDATE', [self.id])
        compat.invalidate_recordset(self)

    def _finish_keypad(self, state, *, notify=False, release=False):
        data = self.telnyx_keypad_data or {}
        self._store_voice_state(telnyx_keypad_state=state, telnyx_keypad_data=False,
                                telnyx_keypad_deadline=False)
        if not (notify or release) or not data.get('peer') or data['account'] != self._keypad_account():
            return
        settings = self.env['connect.settings']
        if release:
            try:
                settings._telnyx_api_request(
                    'POST', self._keypad_path() + '/Calls/' + quote(data['peer'], safe=''),
                    payload={'Status': 'completed'}, idempotency_key=self._keypad_command('release'), timeout=3)
            except UserError:
                _logger.warning('Could not confirm invitation release for call %s', self.id)
        if (notify and data['conversation'] == self.telnyx_ai_conversation_id
                and data['assistant'] == self.telnyx_ai_assistant.id and self._keypad_number(data['root'])):
            command = str(uuid.UUID(self._keypad_command('return')[:32]))
            try:
                settings._telnyx_api_request(
                    'POST', 'calls/' + quote(data['root'], safe='') + '/actions/ai_assistant_add_messages',
                    payload={'messages': [{'role': 'system', 'content': RETURN_MESSAGE}],
                             'trigger_response': True, 'command_id': command}, timeout=3)
            except UserError:
                _logger.warning('Could not confirm the assistant update for call %s', self.id)

    def _keypad_room(self):
        return 'kc' + self._keypad_command('room')[:32]

    def _keypad_conference(self, *, customer):
        response = VoiceResponse()
        dial = response.append(Dial(timeLimit=self._keypad_limit()))
        dial.conference(
            self._keypad_room(), maxParticipants=2, startConferenceOnEnter=customer,
            endConferenceOnExit=True, beep=True, statusCallback=self._keypad_url('conference'),
            statusCallbackMethod='POST', statusCallbackEvent='start end join leave')
        response.hangup()
        return str(response)

    def _keypad_decision(self, digit):
        data = self.telnyx_keypad_data
        replay = self.telnyx_keypad_state == 'waiting' and digit == '1'
        if self.telnyx_keypad_state != 'inviting' and not replay:
            return False
        if digit != '1':
            self._finish_keypad('declined' if digit == '2' else 'unanswered', notify=True)
            return False
        _number, employee = self._keypad_destination(data, data['recipient'])
        if not employee or employee != self.telnyx_keypad_employee_id:
            self._finish_keypad('unavailable', notify=True)
            return False
        if not replay:
            self._store_voice_state(
                telnyx_keypad_state='waiting',
                telnyx_keypad_charge_ref=dict(self.telnyx_keypad_charge_ref or {}, conference=True),
                telnyx_keypad_deadline=fields.Datetime.now() + timedelta(seconds=15))
        return self._keypad_conference(customer=False)

    def _keypad_join(self, conference):
        data = self.telnyx_keypad_data
        _number, employee = self._keypad_destination(data, data['recipient'])
        if not employee or employee != self.telnyx_keypad_employee_id:
            self._finish_keypad('unavailable', notify=True, release=True)
            return
        self._store_voice_state(
            telnyx_keypad_data=dict(data, room=conference), telnyx_keypad_state='joining',
            telnyx_keypad_deadline=fields.Datetime.now() + timedelta(seconds=20))
        root = self.channels.filtered(lambda channel: channel.sid == data['root'])
        texml = root._stop_captions(self._keypad_conference(customer=True))
        try:
            self.env['connect.settings']._telnyx_api_request(
                'POST', self._keypad_path() + '/Calls/' + quote(data['root'], safe=''),
                payload={'Texml': str(texml)}, idempotency_key=self._keypad_command('join'), timeout=4)
        except UserError as exc:
            if REFUSED.search(str(exc)):
                # The caller is still with the assistant, which can take a message.
                _logger.warning('Telnyx refused the keypad transfer for call %s', self.id)
                self._finish_keypad('unavailable', notify=True, release=True)
                return
            # The provider may already have applied this command. A signed
            # second join or a participant check can still confirm the bridge.
            _logger.warning('Awaiting confirmation of keypad transfer for call %s', self.id)

    def _fail_keypad_join(self, *, caller_left=False):
        """The redirect replaced the assistant, so nobody else can answer the caller."""
        data = self.telnyx_keypad_data
        self._finish_keypad('unavailable')
        self._store_voice_state(telnyx_ai_ended_at=self.telnyx_ai_ended_at or fields.Datetime.now())
        root = self.channels.filtered(lambda channel: channel.sid == data['root'])
        if caller_left or root.status in CALL_END_STATUSES:
            return
        settings = self.env['connect.settings']
        response = VoiceResponse()
        response.say(FAILED_MESSAGE)
        response.pause(length=1)
        response.hangup()
        try:
            settings._telnyx_api_request(
                'POST', self._keypad_path() + '/Calls/' + quote(data['root'], safe=''),
                payload={'Texml': settings._telnyx_apply_system_voice(str(response))},
                idempotency_key=self._keypad_command('failed'), timeout=4)
        except UserError:
            _logger.warning('Could not confirm the failed transfer message for call %s', self.id)

    def _keypad_peer_ended(self, data):
        try:
            result = self.env['connect.settings']._telnyx_api_request(
                'GET', self._keypad_path() + '/Calls/' + quote(data['peer'], safe=''), timeout=4)
        except UserError:
            return False
        return (isinstance(result, dict) and result.get('sid') == data['peer']
                and result.get('status') in CALL_END_STATUSES)

    def _keypad_connected(self):
        now = fields.Datetime.now()
        self._store_voice_state(telnyx_keypad_state='connected',
                                telnyx_ai_ended_at=self.telnyx_ai_ended_at or now,
                                telnyx_keypad_deadline=now + timedelta(seconds=self._keypad_limit() + 60))
        # The private call is outside the channel ledger. Only the two-party
        # confirmation grants access under the existing own-call rule.
        data = self.telnyx_keypad_data
        employee = self.telnyx_keypad_employee_id
        agent = self.telnyx_ai_assistant
        if (employee and agent and agent.active and agent.id == data.get('assistant')
                and agent.version_id == data.get('version') and self._telnyx_route_company().id == data.get('company')
                and self.company_id.id == data.get('company') and self.telnyx_call_sid == data.get('root')
                and not self.answered_user and not self.answered_pbx_user
                and self._keypad_choices().get(data.get('recipient'), (None, None))[1] == employee):
            self.write({
                'answered_user': employee.user.id, 'answered_pbx_user': employee.id,
                'called_users': [Command.link(employee.user.id)], 'called_pbx_users': [Command.link(employee.id)],
            })

    def _keypad_conference_event(self, params):
        data = self.telnyx_keypad_data
        sid = params.get('CallSid')
        conference = params.get('ConferenceSid')
        event = params.get('StatusCallbackEvent')
        state = self.telnyx_keypad_state
        if (params.get('FriendlyName') != self._keypad_room()
                or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', conference or '')
                or data.get('room', conference) != conference):
            return
        if event == 'participant-join':
            if state == 'waiting' and sid == data['peer']:
                self._keypad_join(conference)
            elif state in BRIDGING and sid == data['root']:
                self._keypad_connected()
        elif ((event == 'conference-end' and data.get('room'))
              or (event == 'participant-leave' and sid in (data['root'], data['peer']))):
            if state == 'connected':
                self._finish_keypad('ended')
            elif state == 'waiting':
                self._finish_keypad('unavailable', notify=True)
            elif state in BRIDGING:
                self._fail_keypad_join(caller_left=event == 'participant-leave' and sid == data['root'])

    def _on_keypad_event(self, stage, params):
        if not self or not self._telnyx_signed_event():
            return False
        self._keypad_lock()
        data = self.telnyx_keypad_data or {}
        if (not data.get('peer') or data['account'] != self._keypad_account()
                or data['root'] != self.telnyx_call_sid
                or params.get('AccountSid') != self.env['connect.settings'].get_param('telnyx_account_sid')):
            return False
        if stage == 'conference':
            self._keypad_conference_event(params)
        elif params.get('CallSid') == data['peer']:
            # TeXML Gather callbacks can omit CallStatus. The signed leg,
            # account, active invitation and deadline still have to match.
            if stage == 'decision' and params.get('CallStatus') in (None, 'in-progress'):
                code = data.get('speech_code') if self.telnyx_ai_assistant.keypad_voice_reply else None
                return self._keypad_decision(invitation_reply(params, code))
            if stage == 'status' and params.get('CallStatus') in CALL_END_STATUSES:
                if self.telnyx_keypad_state in PENDING:
                    outcome = {'busy': 'busy', 'failed': 'unavailable'}.get(params['CallStatus'], 'unanswered')
                    self._finish_keypad(outcome, notify=True)
                elif self.telnyx_keypad_state in BRIDGING:
                    self._fail_keypad_join()
                elif self.telnyx_keypad_state == 'connected':
                    self._finish_keypad('ended')
        return False

    @api.model
    def _on_telnyx_call_status(self, params, *, byon_company=None, capture_parent=None):
        call_id = super()._on_telnyx_call_status(
            params, byon_company=byon_company, capture_parent=capture_parent)
        status = params.get('CallStatus')
        if (call_id and status in (*CALL_END_STATUSES, 'conversation_ended') and self._telnyx_signed_event()):
            call = self.sudo().browse(call_id)
            if call.telnyx_keypad_data and call.telnyx_call_sid == params.get('CallSid'):
                state = call.telnyx_keypad_state
                if not state or state in PENDING:
                    call._finish_keypad('canceled' if state else False, release=bool(state))
                elif state == 'connected' and status in CALL_END_STATUSES:
                    call._finish_keypad('ended')
        return call_id

    def _check_keypad_participants(self, data):
        # A lost response must not trigger a repeat redirect or tear down
        # an already bridged pair. Terminate only a confirmed lone invitee.
        try:
            result = self.env['connect.settings']._telnyx_api_request(
                'GET', self._keypad_path() + '/Conferences/' + quote(data['room'], safe='') + '/Participants',
                timeout=4)
            parties = (result.get('participants') if isinstance(result, dict) and not result.get('errors')
                       and not result.get('next_page_uri') and not result.get('previous_page_uri') else None)
        except UserError:
            parties = None
        if not isinstance(parties, list) or not all(
                isinstance(p, dict) and isinstance(p.get('call_sid'), str) for p in parties):
            parties = []
        live = {item.get('call_sid') for item in parties if item.get('status') == 'connected'
                and item.get('conference_sid') == data['room']}
        if len(parties) == 2 and live == {data['root'], data['peer']}:
            self._keypad_connected()
        elif len(parties) == 1 and live == {data['peer']}:
            self._finish_keypad('unavailable', notify=True, release=True)
        elif len(parties) == 1 and live == {data['root']}:
            self._fail_keypad_join()
        elif self.telnyx_keypad_state == 'joining':
            self._store_voice_state(telnyx_keypad_state='unknown',
                                    telnyx_keypad_deadline=fields.Datetime.now() + timedelta(seconds=30))
        elif self._keypad_peer_ended(data):
            self._fail_keypad_join()
        else:
            self._finish_keypad('unknown')

    @api.model
    def _expire_telnyx_keypad(self):
        now = fields.Datetime.now()
        for call in self.sudo().search([('telnyx_keypad_deadline', '<=', now)], limit=50):
            call._keypad_lock()
            if not call.telnyx_keypad_deadline or call.telnyx_keypad_deadline > now:
                continue
            state = call.telnyx_keypad_state
            data = call.telnyx_keypad_data or {}
            if state in BRIDGING and data.get('room') and data['account'] == call._keypad_account():
                call._check_keypad_participants(data)
            elif state in PENDING:
                call._finish_keypad('unanswered', notify=True, release=True)
            else:
                call._finish_keypad('ended' if state == 'connected' else state)
