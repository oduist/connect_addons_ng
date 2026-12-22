from datetime import timedelta

from odoo import api, fields, models, release
from odoo.exceptions import ValidationError

from .whatsapp import is_phone

ORDER = {'accepted': 1, 'scheduled': 2, 'queued': 3, 'sending': 4,
         'sent': 5, 'delivered': 6, 'read': 7}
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
    def _ingest(self, data):
        account = data.get('AccountSid')
        sid = data.get('MessageSid') or data.get('SmsSid')
        status = (data.get('MessageStatus') or data.get('SmsStatus') or '').lower()
        if (not account or account != self.env['connect.settings'].get_param('account_sid')
                or not sid or (status not in ORDER and status not in TERMINAL)):
            return False
        event = self._claim(account, sid, status, data.get('ErrorCode'), data.get('ErrorMessage'))
        if event:
            event._apply()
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
            message._apply_twilio_status(event.status, event.error_code, event.error_message)
            event.processed = True

    @api.model
    def _reconcile(self):
        cutoff = fields.Datetime.now() - timedelta(days=7)
        self.search([('create_date', '<', cutoff)], limit=2000).unlink()
        pending = self.search([('processed', '=', False), ('create_date', '>=', cutoff)],
                              order='write_date, id', limit=200)
        pending._apply()
        # Round-robin unknown SIDs so they cannot starve the next batch.
        pending.filtered(lambda e: not e.processed).write({'processed': False})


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

    @api.model
    def _record_reply(self, message, data):
        if (not is_phone(message.to_number) or not is_phone(message.from_number)
                or message.body != 'VOICE_CALL_REQUEST'
                or data.get('ButtonPayload') not in ('ACCEPTED', 'REJECTED')):
            return
        accepted = data['ButtonPayload'] == 'ACCEPTED'
        temporary = str(data.get('CallPermissionIsPermanent')).lower() != 'true'
        self.create({
            'account_sid': message.account_sid, 'message_sid': message.message_sid,
            'sender': message.to_number, 'recipient': message.from_number,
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
        if decision.expires_at and decision.expires_at <= fields.Datetime.now():
            return 'expired'
        return decision.decision

    @api.model
    def _require_grant(self, sender, recipient):
        account = self.env['connect.settings'].get_param('account_sid')
        if not is_phone(sender) or not is_phone(recipient):
            raise ValidationError('WhatsApp calling requires two international phone numbers.')
        if not account or self._state(account, sender, recipient) != 'accepted':
            raise ValidationError('Request WhatsApp calling permission from this customer first.')
