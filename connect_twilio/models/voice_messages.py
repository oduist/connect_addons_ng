"""Voice SDK notes travel on a browser leg, independently of Messaging."""

import json
import re

from odoo import api, fields, models
from odoo.exceptions import UserError, ValidationError

from .twilio_api import callback_url, region, reload_form, request, valid_sid, verified_callbacks
from .voice_history import ADMIN


class Settings(models.Model):
    _inherit = 'connect.settings'

    twilio_sdk_messages = fields.Boolean('Voice SDK notes', groups=ADMIN,
        help='Let administrators send short private notes to an active browser phone and receive acknowledgements.')


class Channel(models.Model):
    _inherit = 'connect.channel'

    twilio_sdk_available = fields.Boolean(compute='_compute_sdk_available', groups=ADMIN)
    twilio_sdk_subscription = fields.Char('Subscription SID', readonly=True, copy=False, groups=ADMIN)
    twilio_sdk_epoch = fields.Integer(readonly=True, copy=False, groups=ADMIN)
    twilio_sdk_notice = fields.Char('Latest note ID', readonly=True, copy=False, groups=ADMIN)
    twilio_sdk_note_sid = fields.Char('Voice message SID', readonly=True, copy=False, groups=ADMIN)
    twilio_sdk_sent_at = fields.Datetime('Last note sent', readonly=True, copy=False, groups=ADMIN)
    twilio_sdk_ack_sid = fields.Char('Acknowledgement SID', readonly=True, copy=False, groups=ADMIN)
    twilio_sdk_ack_at = fields.Datetime('Acknowledged', readonly=True, copy=False, groups=ADMIN)
    twilio_sdk_sequence = fields.Integer(readonly=True, copy=False, groups=ADMIN)

    @api.depends('status', 'to', 'caller', 'called', 'twilio_account_sid', 'call', 'sid')
    def _compute_sdk_available(self):
        settings = self.env['connect.settings']
        enabled = region(self.env) != 'au1' and settings.get_param('twilio_sdk_messages')
        account = settings.get_param('account_sid')
        for leg in self:
            leg.twilio_sdk_available = bool(
                enabled and account and leg.twilio_account_sid == account and valid_sid(leg.sid, 'CA')
                and leg.call and leg.status == 'in-progress' and leg._client_uri())

    def _client_uri(self):
        return next((v.split('?', 1)[0] for v in (self.to, self.called, self.caller)
                     if v and v.startswith('client:')), None)

    def _twilio_browser_resource(self):
        settings = self._twilio_admin_leg()
        if region(self.env) == 'au1' or not settings.get_param('twilio_sdk_messages') or not self.twilio_sdk_available:
            raise UserError('Enable Voice SDK notes and choose an active Twilio browser channel.')
        verified_callbacks(self.env)
        client = settings.get_client()
        remote = self._twilio_fetch(client, self.sid)
        endpoints = {(value or '').split('?', 1)[0] for value in (remote._from, remote.to)}
        if remote.status != 'in-progress' or self._client_uri() not in endpoints:
            raise UserError('The selected browser phone is no longer connected to this leg.')
        return client.calls(self.sid)

    def _check_message(self, result, prefix):
        if (result.account_sid != self.twilio_account_sid or result.call_sid != self.sid
                or not valid_sid(result.sid, prefix)):
            raise UserError('Twilio did not confirm the requested Voice SDK operation for this channel.')

    def action_twilio_subscribe(self):
        resource = self._twilio_browser_resource()
        if not self.twilio_sdk_subscription:
            epoch = self.twilio_sdk_epoch + 1
            sub = request('Voice SDK subscription', resource.user_defined_message_subscriptions.create,
                          callback=callback_url(self.env, 'voice_message', edge=False), method='POST',
                          idempotency_key='%s-%s' % (self.sid, epoch))
            self._check_message(sub, 'ZY')
            self.write({'twilio_sdk_subscription': sub.sid, 'twilio_sdk_epoch': epoch,
                        'twilio_sdk_notice': False, 'twilio_sdk_sequence': 0})
        return reload_form()

    def action_twilio_unsubscribe(self):
        # Even if the feature has been switched off, let the administrator
        # stop an existing subscription.
        settings = self._twilio_admin_leg()
        if self.twilio_sdk_subscription:
            if region(self.env) == 'au1':
                raise ValidationError('Switch to the original Voice SDK region to remove this subscription.')
            if not valid_sid(self.twilio_sdk_subscription, 'ZY'):
                raise ValidationError('Invalid subscription SID.')
            resource = settings.get_client().calls(self.sid).user_defined_message_subscriptions(
                self.twilio_sdk_subscription)
            if request('subscription removal', resource.delete, allow_missing=True) is False:
                raise UserError('Twilio did not confirm subscription removal.')
            self.twilio_sdk_subscription = False
        return reload_form()

    def action_twilio_send_note(self, text, notice_id):
        """The note body lives only in the RPC and the SDK delivery."""
        if not isinstance(text, str) or not text.strip() or len(text.strip().encode('utf-8')) > 512:
            raise ValidationError('Enter a note of 1–512 UTF-8 bytes.')
        if not isinstance(notice_id, str) or not re.fullmatch('[a-f0-9]{32}', notice_id):
            raise ValidationError('Invalid note identifier.')
        resource = self._twilio_browser_resource()
        if not self.twilio_sdk_subscription:
            raise UserError('Start the subscription before sending a note.')
        if self.twilio_sdk_notice == notice_id:
            return self.twilio_sdk_note_sid
        payload = {'type': 'connect.note', 'id': notice_id, 'text': text.strip()}
        result = request('Voice SDK message', resource.user_defined_messages.create,
                         content=json.dumps(payload, ensure_ascii=False, separators=(',', ':')),
                         idempotency_key=notice_id)
        self._check_message(result, 'KX')
        self.write({'twilio_sdk_notice': notice_id, 'twilio_sdk_note_sid': result.sid,
                    'twilio_sdk_sent_at': fields.Datetime.now(), 'twilio_sdk_ack_sid': False,
                    'twilio_sdk_ack_at': False})
        return result.sid

    @api.model
    def _twilio_voice_receipt(self, data):
        settings = self.env['connect.settings'].sudo()
        account = settings.get_param('account_sid')
        sid = data.get('CallSid')
        seq = str(data.get('SequenceNumber', ''))
        if (not settings.get_param('twilio_sdk_messages') or not account or data.get('AccountSid') != account
                or not valid_sid(sid, 'CA') or not valid_sid(data.get('Sid'), 'KX')
                or data.get('ContentType') != 'application/json' or not re.fullmatch('[0-9]{1,9}', seq)):
            return False
        try:
            content = json.loads(data.get('Content', ''))
        except (ValueError, TypeError, RecursionError):
            return False
        if not isinstance(content, dict) or content.get('type') != 'connect.note.ack':
            return False
        leg = self.search([('twilio_account_sid', '=', account), ('sid', '=', sid)], limit=1)
        if not leg or not leg.twilio_sdk_subscription or not leg.twilio_sdk_available:
            return False
        # A retry of an old acknowledgement must not mark the new note read.
        if (not leg.twilio_sdk_notice or content.get('id') != leg.twilio_sdk_notice
                or leg.twilio_sdk_ack_sid or int(seq) + 1 <= leg.twilio_sdk_sequence):
            return True
        leg.write({'twilio_sdk_ack_sid': data['Sid'], 'twilio_sdk_sequence': int(seq) + 1,
                   'twilio_sdk_ack_at': fields.Datetime.now()})
        settings.connect_reload_view('connect.channel')
        return True
