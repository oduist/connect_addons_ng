from datetime import timedelta

from odoo import api, fields, models, release
from odoo.exceptions import ValidationError

from .twilio_api import require_us1
from .whatsapp import is_phone

ORDER = {'accepted': 1, 'scheduled': 2, 'queued': 3, 'sending': 4,
         'sent': 5, 'delivered': 6, 'read': 7}
UNSUBSCRIBED = 'Twilio reported an opt-out (21610). Do not retry. Confirm renewed consent before a new message.'
ERRORS = ('failed', 'undelivered')
TERMINAL = (*ERRORS, 'canceled', 'read')


class MessageEvent(models.Model):
    _name = 'connect.twilio.message.event'
    _description = 'Twilio message receipt'
    _order = 'id'

    account_sid = fields.Char(required=True)
    message_sid = fields.Char(required=True)
    status = fields.Char(required=True)
    error_code = fields.Char()
    error_message = fields.Char()
    processed = fields.Boolean(default=False, index=True)
    service_sid = fields.Char()
    sender = fields.Char()
    recipient = fields.Char()
    verified = fields.Boolean()
    keep_decision = fields.Boolean(index=True)

    if release.version_info[0] >= 19:
        _event_unique = models.Constraint('UNIQUE(account_sid, message_sid, status)',
                                          'Duplicate Twilio receipt.')
    else:
        _sql_constraints = [('event_unique', 'UNIQUE(account_sid, message_sid, status)',
                             'Duplicate Twilio receipt.')]

    @api.model
    def _claim(self, account, sid, status, code=None, detail=None):
        # Claim before any chatter or contact creation, even when two HTTP
        # workers receive the same delivery. Keep bodies out of the inbox.
        self.env.cr.execute("""
            INSERT INTO connect_twilio_message_event
                (account_sid, message_sid, status, error_code, error_message,
                 processed, create_uid, create_date, write_uid, write_date)
            VALUES (%s, %s, %s, %s, %s, false, %s, NOW() AT TIME ZONE 'UTC',
                    %s, NOW() AT TIME ZONE 'UTC')
            ON CONFLICT (account_sid, message_sid, status) DO NOTHING RETURNING id
        """, (account, sid, status, code, detail, self.env.uid, self.env.uid))
        row = self.env.cr.fetchone()
        return self.browse(row[0] if row else [])

    @api.model
    def _ingest(self, data, *, verified=False):
        account = data.get('AccountSid')
        sid = data.get('MessageSid') or data.get('SmsSid')
        status = (data.get('MessageStatus') or data.get('SmsStatus') or '').lower()
        if (not account or account != self.env['connect.settings'].get_param('account_sid')
                or not sid or (status not in ORDER and status not in TERMINAL)):
            return False
        # WhatsApp and RCS callbacks explain a failure in ChannelStatusMessage.
        event = self._claim(account, sid, status, data.get('ErrorCode'),
                            data.get('ErrorMessage') or data.get('ChannelStatusMessage'))
        if event:
            if verified:
                event.write({'verified': True, 'service_sid': data.get('MessagingServiceSid'),
                             'sender': data.get('From'), 'recipient': data.get('To')})
            event._apply()
        elif verified and data.get('From'):
            # A repeated state can be the first callback to include a sender.
            msg = self.env['connect.message'].search([
                ('account_sid', '=', account), ('message_sid', '=', sid), ('direction', '=', 'outgoing'),
                ('twilio_sender_policy', '!=', False), '|',
                ('twilio_actual_sender', '=', False), ('twilio_sender_policy', '=', 'rcs')], limit=2)
            if not msg:
                # The send may still be uncommitted. Enrich its earlier
                # status-only event, without replacing an address already seen.
                # An empty From is stored as '', which "= False" does not match on
                # Odoo 15.
                pending = self.search([('account_sid', '=', account), ('message_sid', '=', sid),
                                       ('status', '=', status), ('processed', '=', False),
                                       ('verified', '=', True), ('sender', 'in', [False, ''])], limit=1)
                if (pending and (not pending.recipient or pending.recipient == data.get('To'))
                        and (not pending.service_sid or pending.service_sid == data.get('MessagingServiceSid'))):
                    pending.write({'sender': data['From'], 'recipient': data.get('To'),
                                   'service_sid': data.get('MessagingServiceSid')})
            elif len(msg) == 1:
                try:
                    binding = msg._service_identity(data.get('MessagingServiceSid'), data.get('From'),
                                                    data.get('To'), signed=True, status=status)
                except ValidationError:
                    return False
                if binding:
                    msg.write(binding)
        return True

    def _apply(self):
        for event in self.filtered(lambda e: not e.processed):
            message = self.env['connect.message'].search([
                ('account_sid', '=', event.account_sid),
                ('message_sid', '=', event.message_sid),
                ('direction', '=', 'outgoing'),
            ], limit=1)
            if not message:
                # The sending transaction may still be open.
                continue
            if event.status in ('link-preview', 'link-click'):
                event._apply_link(message)
                continue
            if message.twilio_sender_policy and not event.verified and message.twilio_sender_policy != 'schedule':
                event.unlink()
                continue
            if event.verified and (message.twilio_sender_policy or event.service_sid):
                try:
                    binding = message._service_identity(event.service_sid, event.sender, event.recipient,
                                                        signed=True, status=event.status)
                except ValidationError:
                    # Do not let a conflicting callback reserve the genuine status.
                    event.unlink()
                    continue
                if binding:
                    message.write(binding)
            message._apply_twilio_status(event.status, event.error_code, event.error_message, verified=event.verified)
            event.write({'processed': True, 'sender': False, 'recipient': False})

    @api.model
    def _reconcile(self):
        cutoff = fields.Datetime.now() - timedelta(days=7)
        self.search([('create_date', '<', cutoff), ('keep_decision', '=', False)], limit=2000).unlink()
        pending = self.search([('processed', '=', False), ('create_date', '>=', cutoff)],
                              order='write_date, id', limit=200)
        pending._apply()
        # Round-robin unknown SIDs so they cannot starve the next batch.
        pending.exists().filtered(lambda e: not e.processed).write({'processed': False})


class WhatsAppPermission(models.Model):
    _name = 'connect.twilio.whatsapp.permission'
    _description = 'Twilio WhatsApp calling decision'
    _order = 'id desc'

    account_sid = fields.Char(required=True)
    sender = fields.Char(required=True)
    recipient = fields.Char(required=True, index=True)
    message_sid = fields.Char(required=True)
    decision = fields.Selection([('accepted', 'Accepted'), ('rejected', 'Rejected')],
                                required=True)
    expires_at = fields.Datetime()
    sender_sid = fields.Char(readonly=True, copy=False)

    @api.model
    def _record_reply(self, message, data):
        if (not is_phone(message.to_number) or not is_phone(message.from_number)
                or message.message_type != 'WhatsApp' or data.get('Body') != 'VOICE_CALL_REQUEST'
                or message.body != 'VOICE_CALL_REQUEST'
                or data.get('ButtonPayload') not in ('ACCEPTED', 'REJECTED')):
            return
        accepted = data['ButtonPayload'] == 'ACCEPTED'
        temporary = str(data.get('CallPermissionIsPermanent')).lower() != 'true'
        self.create({
            'account_sid': message.account_sid, 'message_sid': message.message_sid,
            'sender': message.to_number, 'recipient': message.from_number,
            'sender_sid': message.twilio_wa_registration,
            'decision': 'accepted' if accepted else 'rejected',
            'expires_at': fields.Datetime.now() + timedelta(days=7) if accepted and temporary else False,
        })

    @api.model
    def _state(self, account, sender, recipient):
        decision = self.sudo().search([
            ('account_sid', '=', account), ('sender', '=', sender),
            ('recipient', '=', recipient),
        ], limit=1)
        if not decision:
            return 'unknown'
        registration = self.env['connect.whatsapp_sender']._registration(account, sender)
        if registration.status == 'REMOVED' or decision.sender_sid != registration.sid:
            return 'unknown'
        if decision.expires_at and decision.expires_at <= fields.Datetime.now():
            return 'expired'
        return decision.decision

    @api.model
    def _require_grant(self, sender, recipient):
        require_us1(self.env, 'WhatsApp Business Calling')
        account = self.env['connect.settings'].get_param('account_sid')
        if not is_phone(sender) or not is_phone(recipient):
            raise ValidationError('WhatsApp calling requires two international phone numbers.')
        if not account or self._state(account, sender, recipient) != 'accepted':
            raise ValidationError('Request WhatsApp calling permission from this customer first.')
