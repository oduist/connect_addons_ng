"""RCS messages and delivery evidence on the shared Twilio ledger."""

from odoo.addons.connect.compat import check_access
from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError

from .catalog import ADMIN
from .message_event import ORDER, TERMINAL
from .rcs_route import is_agent
from .service_delivery import sender_address
from .twilio_api import JsonPayload, account_sid
from .whatsapp import is_phone

CHANNELS = [('rcs', 'RCS'), ('sms', 'SMS'), ('mms', 'MMS'), ('fallback', 'SMS or MMS')]
FINAL = ('delivered', 'read', *TERMINAL)


def rcs_sender(source, senders, fallback):
    if is_agent(source):
        if source not in senders:
            raise ValidationError('Twilio reported an unexpected RCS agent.')
        return source
    actual = sender_address(source, False)
    if fallback and actual != fallback:
        raise ValidationError('Twilio reported a different fallback sender.')
    return actual


def evidence(source, status, media, count=None):
    """The channel is only known from the reported sender, never from To or the receipt SID."""
    if is_agent(source):
        channel = 'rcs'
    elif media and (not str(count).isdecimal() or status not in ('sent', 'delivered', 'read')):
        channel = 'fallback'
    elif str(count).isdecimal() and int(count):
        channel = 'mms'
    else:
        channel = 'sms'
    return {'from_number': source, 'twilio_actual_sender': source,
            'twilio_delivery_channel': channel, 'twilio_rcs_observed': status}


def button_values(params):
    """Do not store raw ChannelMetadata or interpret postback values as commands."""
    kind = params.get('ButtonType')
    values = {}
    for key, field, limit in [('ButtonText', 'twilio_button_text', 512), ('ButtonPayload', 'twilio_button_payload', 2048)]:
        value = params.get(key)
        if isinstance(value, str) and value and len(value) <= limit and '\x00' not in value:
            values[field] = value
    if values and kind in ('REPLY', 'ACTION'):
        values['twilio_button_type'] = kind
    return values


class RcsMessage(models.Model):
    _inherit = 'connect.message'

    twilio_delivery_channel = fields.Selection(CHANNELS, 'Reported channel', readonly=True, copy=False)
    twilio_rcs_fallback = fields.Char('Requested fallback number', readonly=True, copy=False)
    twilio_rcs_route = fields.Char(readonly=True, copy=False, groups=ADMIN)
    twilio_rcs_senders = fields.Json(readonly=True, copy=False, groups=ADMIN)
    twilio_rcs_observed = fields.Char(readonly=True, copy=False, groups=ADMIN)
    twilio_rcs_media = fields.Boolean(readonly=True, copy=False, groups=ADMIN)
    twilio_rcs_content = fields.Char(readonly=True, copy=False, groups=ADMIN)
    twilio_rcs_alternatives = fields.Text('Fallback preview', readonly=True, copy=False)
    twilio_button_text = fields.Char('Button', readonly=True, copy=False)
    twilio_button_type = fields.Selection([('REPLY', 'Reply'), ('ACTION', 'Action')], 'Button type',
                                          readonly=True, copy=False)
    twilio_button_payload = fields.Char('Button payload', readonly=True, copy=False, groups=ADMIN)
    twilio_can_reply_rcs = fields.Boolean(compute='_compute_can_reply_rcs')

    @api.model
    def _twilio_buttons(self, params):
        return button_values(params)

    @api.model
    def _rcs_submission_identity(self, row, route, media):
        source = rcs_sender(row.from_, route.senders, route.fallback)
        return evidence(source, row.status, media, row.num_media)

    def _rcs_identity(self, service_sid, source, destination, status, count=None, *, signed=False):
        if destination and destination not in (self.to_number, 'rcs:' + self.to_number):
            raise ValidationError('The RCS recipient does not match the receipt.')
        if not source or signed and not (destination or service_sid):
            return {}
        original = self.sudo()
        actual = rcs_sender(source, original.twilio_rcs_senders or [], self.twilio_rcs_fallback)
        current, previous = self.twilio_actual_sender, original.twilio_rcs_observed
        if current and current != actual:
            # Fallback is one-way. Never replace a final sender or accept a stale channel change.
            if (not is_agent(current) or is_agent(actual) or previous in FINAL
                    or not status or status not in ('sent', 'delivered', 'read', 'undelivered')
                    or signed and (not destination or service_sid != self.messaging_service_sid)):
                raise ValidationError('The reported sender conflicts with the RCS delivery history.')
        if previous in FINAL and status != 'read' and previous != status:
            return {}
        if status in ORDER and ORDER.get(previous, 0) > ORDER[status]:
            return {}
        values = evidence(actual, status, original.twilio_rcs_media, count)
        if current == actual and values['twilio_delivery_channel'] == 'fallback' and self.twilio_delivery_channel in (
                'sms', 'mms'):
            values.pop('twilio_delivery_channel')
        return {key: value for key, value in values.items() if original[key] != value}

    def _rcs_checked(self, row):
        incoming = self.direction == 'incoming'
        route_matches = row.messaging_service_sid == self.messaging_service_sid
        if incoming and not row.messaging_service_sid:
            # An agent-addressed webhook need not include the service SID.
            live = self._incoming_rcs_service(self.account_sid, False, self.to_number)
            route_matches = bool(live and live.sid == self.messaging_service_sid)
        if not row.direction or (row.direction == 'inbound') != incoming or not row.to or not route_matches:
            raise UserError('The RCS message and service do not match the ledger.')
        if incoming:
            if row.to != self.to_number or row.from_ != 'rcs:' + self.from_number:
                raise UserError('The incoming RCS addresses do not match the ledger.')
        else:
            if not self.twilio_rcs_route or self.twilio_actual_sender and not row.from_:
                raise UserError('Twilio has not confirmed the original RCS route.')
            self._service_identity(row.messaging_service_sid, row.from_, row.to,
                                   status=row.status, count=row.num_media)
        return row

    def _twilio_matchable(self):
        return self.message_type != 'RCS' and super()._twilio_matchable()

    def _check_retry_service(self):
        other = self.filtered(lambda m: m.message_type != 'RCS')
        if other:
            super(RcsMessage, other)._check_retry_service()
        for msg in self - other:
            if not msg.sudo().twilio_rcs_route:
                raise ValidationError('Reopen the original RCS receipt.')
            self.env['connect.settings'].with_company(msg.twilio_company_id)._rcs_route(
                msg.twilio_company_id, media=msg.sudo().twilio_rcs_media, expected=msg.sudo().twilio_rcs_route)

    def _rcs_reply_service(self):
        self.ensure_one()
        check_access(self, 'read')
        settings = self.env['connect.settings']
        if (self.message_type != 'RCS' or self.direction != 'incoming' or self.status != 'received'
                or not self.account_sid or self.twilio_deleted or self.twilio_unmatched or not is_phone(self.from_number)
                or self.account_sid != account_sid(self.env) or not self._twilio_can_read_files()
                or settings._get_message_provider() != 'twilio'):
            raise ValidationError('Select an incoming RCS message from the active account.')
        service = self._incoming_rcs_service(self.account_sid, self.messaging_service_sid, self.to_number)
        if not service or service.company_id != self.twilio_company_id or service.company_id != self.env.company:
            raise ValidationError('Check the RCS agent and switch to its original company.')
        self._twilio_document(self.res_model, self.res_id)
        return settings._rcs_route(service.company_id)

    @api.depends_context('uid', 'company')
    @api.depends('message_type', 'direction', 'account_sid', 'twilio_unmatched', 'twilio_deleted',
                 'twilio_company_id', 'status', 'to_number', 'from_number', 'messaging_service_sid', 'res_model', 'res_id')
    def _compute_can_reply_rcs(self):
        for msg in self:
            try:
                msg.twilio_can_reply_rcs = bool(msg.message_type == 'RCS' and msg.direction == 'incoming'
                                                and msg._rcs_reply_service())
            except (UserError, AccessError):
                msg.twilio_can_reply_rcs = False

    def action_twilio_rcs_reply(self):
        route = self._rcs_reply_service()
        context = {
            'active_id': False, 'active_ids': [], 'active_model': False,
            'default_twilio_use_rcs': True, 'default_twilio_rcs_expected': route.digest,
            'default_recipient_single_number_itf': self.from_number,
            'default_composition_mode': 'comment' if self.res_id else 'numbers',
            'default_res_model': self.res_model or False, 'default_res_id': self.res_id or False,
            'default_numbers': False if self.res_id else self.from_number,
        }
        return {'type': 'ir.actions.act_window', 'name': 'Reply via RCS', 'res_model': 'sms.composer',
                'view_mode': 'form', 'target': 'new', 'context': context}

    def _channel_typing_data(self):
        if self.message_type != 'RCS':
            return super()._channel_typing_data()
        self._rcs_reply_service()
        if not self.env['connect.settings'].sudo().get_param('twilio_rcs_typing'):
            raise ValidationError('RCS typing is disabled for this company.')
        return 'v3', {'typing_indicator_request': JsonPayload(
            channel='RCS', to='rcs:' + self.from_number, event='START', **{'from': self.to_number})}


class RcsChatterMessage(models.Model):
    _inherit = 'mail.message'

    message_type = fields.Selection(selection_add=[('RCS', 'RCS')],
                                     ondelete={'RCS': lambda recs: recs.write({'message_type': 'comment'})})


class RcsNotification(models.Model):
    _inherit = 'mail.notification'

    notification_type = fields.Selection(selection_add=[('RCS', 'RCS')], ondelete={'RCS': 'cascade'})
