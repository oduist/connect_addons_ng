"""PIN-gated, read-only retrieval from a signed Telnyx SIP domain call."""
from odoo.addons.connect import compat
import re
import time
import uuid

from passlib.hash import pbkdf2_sha512

from odoo import api, fields, models
from odoo.exceptions import ValidationError

from .utils import callback_url
from .mailbox import ADMIN
from .queue_agent import SIGNED_DOMAIN
from .texml_response import Gather, VoiceResponse


def _end(prompt=None):
    response = VoiceResponse()
    if prompt:
        response.say(prompt)
    response.hangup()
    return response.to_xml()


class MailboxPhone(models.Model):
    _inherit = 'connect.telnyx.mailbox'

    phone_pin = fields.Char(string='New telephone PIN', compute='_compute_phone_pin',
                            inverse='_set_phone_pin', groups=ADMIN,
                            help='Enter six digits. Leave blank to keep the current PIN.')
    phone_enabled = fields.Boolean(string='Telephone access', compute='_compute_phone_enabled',
                                   compute_sudo=True)
    pin_digest = fields.Char(readonly=True, copy=False, groups='base.group_no_one')
    pin_revision = fields.Char(readonly=True, copy=False, groups='base.group_no_one')
    pin_failures = compat.Json(readonly=True, copy=False, groups='base.group_no_one')

    def _compute_phone_pin(self):
        for box in self:
            box.phone_pin = False

    @api.depends('pin_digest')
    def _compute_phone_enabled(self):
        for box in self:
            box.phone_enabled = bool(box.pin_digest)

    def _set_phone_pin(self):
        compat.check_access(self, 'write')
        for box in self:
            pin = box.phone_pin
            if not pin:
                continue
            if not re.fullmatch('[0-9]{6}', pin):
                raise ValidationError('The telephone PIN must consist of six digits.')
            box.sudo().write({'pin_digest': pbkdf2_sha512.using(rounds=200000).hash(pin),
                              'pin_failures': {}, 'pin_revision': uuid.uuid4().hex})
            compat.invalidate_recordset(box, ['phone_pin'], flush=False)

    def action_disable_phone(self):
        compat.check_access(self, 'write')
        self.sudo().write({'pin_digest': False, 'pin_failures': {}, 'pin_revision': False})

    def _reader(self, agent):
        if not (self and self.pin_digest and agent and agent.active and agent.user.active
                and not agent.user.share and agent.user in self._readers()
                and self.company_id in agent.user.company_ids):
            return False
        box = self.with_user(agent.user).with_context(allowed_company_ids=[self.company_id.id])
        return box if compat.has_access(box, 'read') else False

    def _blocked(self, user_id):
        failure = (self.pin_failures or {}).get(str(user_id), {})
        return failure.get('count', 0) >= 3 and failure.get('until', 0) > time.time()

    def _verify_pin(self, user_id, digits):
        # Serialize attempts across calls. A stale snapshot retries in Odoo.
        self.flush(['pin_failures', 'pin_digest'])
        self.env.cr.execute('SELECT id FROM connect_telnyx_mailbox WHERE id=%s FOR UPDATE', [self.id])
        compat.invalidate_recordset(self, ['pin_failures', 'pin_digest'])
        if self._blocked(user_id) or not self.pin_digest:
            return False
        failures = {k: v for k, v in (self.pin_failures or {}).items() if v['until'] > time.time()}
        key = str(user_id)
        if re.fullmatch('[0-9]{6}', digits) and pbkdf2_sha512.verify(digits, self.pin_digest):
            failures.pop(key, None)
            self.pin_failures = failures
            return True
        failures[key] = {'count': failures.get(key, {}).get('count', 0) + 1,
                         'until': int(time.time()) + 300}
        self.pin_failures = failures
        return False

    @api.model
    def _signed_phone(self):
        return (self.env.context.get('telnyx_signed_domain') is SIGNED_DOMAIN
                and self.env.uid == self.env.ref('connect.user_connect_webhook').id)

    @api.model
    def _mailbox_dial_code(self, code, subdomain, request):
        match = re.fullmatch(r'\*98\*([0-9]{1,18})', code)
        denied = _end('Mailbox unavailable.')
        if (not match or not self._signed_phone() or request.get('Direction') != 'inbound'
                or request.get('ParentCallSid')):
            return denied
        call = self.env['connect.call']._telnyx_call_for_sid(request.get('CallSid'))
        users = self.env['connect.user'].sudo()
        agent = users._get_user_by_telnyx_uri(users._telnyx_caller(request))
        if (not call or not agent or call.caller_pbx_user != agent
                or agent.telnyx_domain.subdomain != subdomain
                or call._telnyx_dial_ended(request.get('CallSid'))):
            return denied
        box = self.sudo().search([('exten.number', '=', match[1])], limit=1)
        if not box._reader(agent) or box._blocked(agent.user.id):
            return denied
        if call.telnyx_vm_session:
            return denied
        state = {'box': box.id, 'agent': agent.id, 'user': agent.user.id, 'sid': request['CallSid'],
                 'version': box.pin_revision, 'step': 0, 'expires': int(time.time()) + 90}
        return box._challenge(call, state, 'Enter your six digit mailbox PIN.')

    def _challenge(self, call, state, prompt, audio=None):
        response = VoiceResponse()
        if audio:
            response.play(audio)
        state['step'] += 1
        call.telnyx_vm_session = state
        base = self.env['connect.settings'].sudo().get_param('api_url')
        gather = Gather(action=callback_url(base, f"telnyx/webhook/mailbox/listen/{state['step']}"),
                        method='POST', input='dtmf', numDigits=1 if state.get('messages') else 6,
                        timeout=8)
        gather.say(prompt)
        response.append(gather)
        response.hangup()
        return response.to_xml()

    @api.model
    def _listen(self, step, request):
        if not self._signed_phone() or request.get('ParentCallSid'):
            return _end()
        call = self.env['connect.call']._telnyx_call_for_sid(request.get('CallSid'))
        if not call or call._telnyx_dial_ended(request.get('CallSid')):
            return _end()
        call.flush(['telnyx_vm_session'])
        self.env.cr.execute('SELECT id FROM connect_call WHERE id=%s FOR UPDATE', [call.id])
        compat.invalidate_recordset(call, ['telnyx_vm_session'])
        state = dict(call.telnyx_vm_session or {})
        if (state.get('sid') != request.get('CallSid') or state.get('step') != step
                or step > 30 or state.get('expires', 0) < time.time()):
            return _end()
        agent = call.caller_pbx_user
        box = self.sudo().browse(state['box']).exists()
        # A challenge cannot be reused, even when playback fails or access was revoked.
        call.telnyx_vm_session = {'done': True}
        reader = box._reader(agent)
        if (not reader or agent.id != state['agent'] or agent.user.id != state['user']
                or box.pin_revision != state['version'] or box._blocked(state['user'])):
            return _end('Mailbox unavailable.')
        digits = request.get('Digits') or ''
        messages = reader.env['connect.telnyx.voicemail']
        if not state.get('messages'):
            if not box._verify_pin(state['user'], digits):
                if box._blocked(state['user']):
                    return _end('Mailbox unavailable.')
                return box._challenge(call, state, 'Incorrect PIN. Try again.')
            state.update(messages=messages.search([
                ('mailbox_id', '=', box.id), ('folder', '=', 'inbox')], limit=10).ids,
                index=0, expires=int(time.time()) + 900)
            if not state['messages']:
                return _end('Your inbox is empty.')
        elif digits == '2':
            state['index'] += 1
        elif digits != '1':
            return _end('Goodbye.')
        while state['index'] < len(state['messages']):
            msg = messages.search([('id', '=', state['messages'][state['index']]),
                                   ('mailbox_id', '=', box.id), ('folder', '=', 'inbox')], limit=1)
            if msg:
                url = msg._audio_url()
                if url and url.startswith('https://'):
                    # Allow for the longest message. The step limit bounds the session.
                    state['expires'] = int(time.time()) + 900
                    return box._challenge(call, state,
                                          'Press one to replay, two for the next message, or zero to exit.',
                                          audio=url)
            state['index'] += 1
        return _end('No more messages available.')


class MailboxPhoneCall(models.Model):
    _inherit = 'connect.call'

    telnyx_vm_session = compat.Json(readonly=True, copy=False, groups=ADMIN)
