"""Reconcile signed delivery receipts that arrived before the sending transaction committed."""
from odoo.addons.connect import compat
from datetime import timedelta

from odoo import api, fields, models, tools

from .ai_results import IDENTIFIER
from .message import FAILED_STATUSES, masked, text_target


class PendingDelivery(models.Model):
    _name = 'connect.telnyx.delivery'
    _description = 'Pending Telnyx final delivery receipt'
    _rec_name = 'sid'

    event_type = fields.Selection([('message.sent', 'Sent'), ('message.finalized', 'Finalized'),
                                   ('message.read', 'Read')], required=True, default='message.finalized')
    sid = fields.Char(required=True, index=True)
    installation = fields.Char(required=True)
    payload = compat.Json(required=True)
    recipient = fields.Char()
    masked_recipient = fields.Char()
    next_check = fields.Datetime(default=fields.Datetime.now, required=True, index=True)

    @api.model
    def _digest(self, phone):
        return tools.hmac(self.sudo().env, 'connect.telnyx.delivery', phone)

    @api.model
    def _defer(self, event_type, payload):
        if self.env.context.get('telnyx_replay') or not self.env['connect.call']._telnyx_signed_event():
            return
        target = text_target(payload)
        sid = payload.get('id')
        if (not IDENTIFIER.fullmatch(sid) or payload.get('cc')
                or payload.get('direction', 'outbound') != 'outbound'
                or payload.get('record_type', 'message') != 'message'
                or target.get('status') not in ('sent', 'delivered', 'delivery_unconfirmed', 'read', *FAILED_STATUSES)):
            return
        # Never retain message contents, raw webhooks or recipient numbers.
        receipt = {k: payload[k] for k in ('id', 'type', 'messaging_profile_id') if k in payload}
        origin = payload.get('from', {})
        if not isinstance(origin, dict):
            return
        sender = {k: origin[k] for k in ('agent_id', 'phone_number') if k in origin}
        if not all(isinstance(v, str) and 0 < len(v) <= 255 for v in (*receipt.values(), *sender.values())):
            return
        if 'from' in payload:
            receipt['from'] = sender
        receipt['to'] = [{'status': target['status']}]
        errors = payload.get('errors') or target.get('errors')
        if isinstance(errors, list) and errors and isinstance(errors[0], dict):
            code = errors[0].get('code')
            if isinstance(code, (str, int)) and str(code).isdigit() and len(str(code)) <= 10:
                receipt['errors'] = [{'code': str(code)}]
        vals = {'sid': sid, 'event_type': event_type, 'payload': receipt,
                'installation': self.env['connect.settings']._telnyx_installation_key()}
        if 'phone_number' in target:
            phone = target['phone_number']
            if not isinstance(phone, str) or not 0 < len(phone) <= 64:
                return
            vals.update(recipient=self._digest(phone), masked_recipient=self._digest(masked(phone)))
        self.with_context({}).sudo().create(vals)

    def _apply_pending(self, messages):
        self.ensure_one()
        match = messages._pending_delivery_target(self.sid)
        if not match:
            return False
        phone, private = match
        digest = self.masked_recipient if private else self.recipient
        if not digest or (phone and self._digest(phone) == digest):
            messages._telnyx_receive({'data': {'event_type': self.event_type, 'payload': self.payload}})
        return True

    @api.model
    def _reconcile(self):
        from .queue_agent import SIGNED_DOMAIN

        now = fields.Datetime.now()
        rows = self.sudo().search([('next_check', '<=', now)], order='next_check, id', limit=250)
        if not rows:
            return
        installation = self.env['connect.settings']._telnyx_installation_key()
        messages = self.env['connect.message'].with_user(self.env.ref('connect.user_connect_webhook')).with_context(
            {}, telnyx_signed_domain=SIGNED_DOMAIN, telnyx_replay=True)
        for row in rows:
            if row.installation != installation:
                row.unlink()
                continue
            if not row._apply_pending(messages) and row.create_date > now - timedelta(hours=1):
                row.next_check = now + timedelta(minutes=1)
                continue
            row.unlink()

    @api.autovacuum
    def _gc_pending(self):
        self.sudo().search([('create_date', '<', fields.Datetime.now() - timedelta(days=1))]).unlink()
