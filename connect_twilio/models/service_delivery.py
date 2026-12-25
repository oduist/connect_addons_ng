"""Company routing and sender evidence on the shared message ledger."""

import re

from odoo import api, fields, models
from odoo.exceptions import UserError, ValidationError

from .catalog import ADMIN
from .messaging_service import MEMBER, SERVICE, current
from .twilio_api import messaging_client, valid_sid, verified_callbacks
from .whatsapp import is_phone

SMS_POLICIES = [('pool', 'Twilio selects the sender'), ('caller', 'Selected caller ID'),
                ('fixed', 'One sender for this company')]
PENDING = 'Awaiting sender'


class DeliveryBlocked(ValidationError):
    # Only use with fixed guidance safe to show on the shared receipt.
    pass


def ie_sender(value):
    """Distinguish international numbers, short codes and alphanumeric IDs."""
    return isinstance(value, str) and (
        is_phone(value) and not value.startswith('+1')
        or bool(re.fullmatch(r'[0-9]{2,10}', value))
        or bool(re.fullmatch(r'(?=.*[A-Za-z])[A-Za-z0-9 +_&-]{1,11}', value)))


def has_rcs(rows):
    return any((m['channel_type'] or '').strip().lower() == 'rcs'
               or m['address'].strip().lower().startswith('rcs:') for m in rows)


def sender_address(value, whatsapp):
    if not value:
        return False
    if whatsapp:
        if isinstance(value, str) and re.fullmatch(r'whatsapp:\+[1-9]\d{5,14}', value):
            return value.split(':', 1)[1]
    elif isinstance(value, str) and re.fullmatch(r'(?:\+[1-9]\d{5,14}|[A-Za-z0-9 +_&-]{1,11})', value):
        return value
    raise ValidationError('Twilio returned an unexpected sender for this channel.')


class ServiceSelection(models.Model):
    _inherit = 'connect.settings'

    twilio_service_company = fields.Many2one('res.company', compute='_compute_service_company', groups=ADMIN)

    @api.depends_context('company')
    def _compute_service_company(self):
        self.twilio_service_company = self.env.company

    twilio_sms_service_id = fields.Many2one(SERVICE, 'SMS and MMS service', company_dependent=True,
                                            groups=ADMIN, ondelete='restrict', copy=False)
    twilio_sms_policy = fields.Selection(SMS_POLICIES, 'Sender selection', default='pool',
                                         company_dependent=True, groups=ADMIN, copy=False)
    twilio_sms_sender_id = fields.Many2one(MEMBER, 'Fixed sender', company_dependent=True,
                                           groups=ADMIN, ondelete='restrict', copy=False)
    twilio_wa_service_id = fields.Many2one(SERVICE, 'WhatsApp service', company_dependent=True,
                                           groups=ADMIN, ondelete='restrict', copy=False)

    @api.onchange('twilio_sms_service_id', 'twilio_sms_policy')
    def _onchange_sms_service(self):
        if self.twilio_sms_policy != 'fixed' or self.twilio_sms_sender_id.service_id != self.twilio_sms_service_id:
            self.twilio_sms_sender_id = False

    @api.constrains('twilio_wa_service_id')
    def _check_whatsapp_service(self):
        for rec in self.sudo():
            if rec.twilio_wa_service_id:
                if rec.twilio_region != 'us1':
                    raise ValidationError('WhatsApp requires a US1 Messaging Service.')
                rec.twilio_wa_service_id._check_delivery_service(rec.env.company)

    @api.constrains('twilio_sms_service_id', 'twilio_sms_policy', 'twilio_sms_sender_id')
    def _check_service_selection(self):
        for rec in self.sudo():
            if rec.twilio_sms_service_id:
                rec.twilio_sms_service_id._check_delivery_service(rec.env.company)
                if rec.twilio_sms_policy == 'fixed':
                    rec.twilio_sms_service_id._fixed_address(rec.twilio_sms_sender_id)
            if rec.twilio_sms_sender_id and (not rec.twilio_sms_service_id or rec.twilio_sms_policy != 'fixed'):
                raise ValidationError('Clear the previous fixed sender before changing the service.')

    @api.model
    def _delivery_service(self, whatsapp):
        return self.sudo().get_param('twilio_wa_service_id' if whatsapp else 'twilio_sms_service_id')

    @api.model
    def _check_sms_channels(self, company, sid):
        # A Console change since the last pool refresh can silently enable RCS.
        settings = self.sudo().with_company(company)
        service = settings._delivery_service(False)
        if not service or service.sid != sid:
            raise ValidationError('The SMS service changed. Open a new message.')
        service._check_delivery_service(company)
        if service.region == 'ie1':
            return
        try:
            rows = service._read_members(messaging_client(settings), ('channel',))
        except UserError:
            raise DeliveryBlocked('Cannot verify the SMS service. No message was sent. '
                                  'Ask your administrator to check the sender pool.') from None
        if has_rcs(rows) or any((r['channel_type'] or '').strip().lower() not in ('whatsapp', 'messenger')
                                for r in rows):
            raise DeliveryBlocked('Automatic SMS selection is unavailable for this service. '
                                  'Ask your administrator to check the sender pool.')

    @api.model
    def _message_route(self, company, sender, whatsapp, scheduled, media=False):
        settings = self.sudo().with_company(company)
        service = settings._delivery_service(whatsapp)
        if not service:
            sid = settings.get_param('twilio_message_service_sid') if scheduled else False
            if scheduled and not valid_sid(sid, 'MG'):
                raise ValidationError('Configure the Messaging Service SID for scheduling.')
            return sender, sid, 'schedule' if sid else False, False
        service._check_delivery_service(company)
        verified_callbacks(settings.env)
        policy = 'whatsapp' if whatsapp else settings.get_param('twilio_sms_policy') or 'pool'
        members = service.sender_ids.filtered('present')
        if service.region == 'ie1' and any(
                m.kind not in ('phone', 'short', 'alpha') or not ie_sender(m.address)
                for m in members):
            raise ValidationError('Check the IE1 service before sending. Use a supported SMS pool without +1.')
        if whatsapp:
            matches = members.filtered(lambda m: m.kind == 'channel' and m.address == 'whatsapp:' + sender)
            if len(matches) != 1:
                raise ValidationError('The selected WhatsApp sender must belong to this company’s service.')
        elif policy == 'pool':
            # Twilio ranks RCS ahead of SMS. Do not silently use that channel.
            if has_rcs(members):
                raise ValidationError('Choose a fixed SMS sender for a service with RCS senders.')
            if not any(m.kind != 'channel' and (not media or m.kind in ('phone', 'short')) for m in members):
                raise ValidationError('Refresh the sender pool and check the available SMS or MMS senders.')
            sender = False
        else:
            if policy == 'fixed':
                sender = service._fixed_address(settings.get_param('twilio_sms_sender_id'))
            allowed = ('phone', 'short') if media or policy == 'caller' else ('phone', 'short', 'alpha', 'destination')
            if not sender or not any(m.kind in allowed and m.address == sender for m in members):
                raise ValidationError('Choose an active sender from the configured service for this message type.')
        return sender, service.sid, policy, service.friendly_name


class DeliveryService(models.Model):
    _inherit = SERVICE

    allow_sms_redaction = fields.Boolean('Offer SMS redaction', copy=False,
        help='Only for a service with Twilio Message Redaction available. Requests do not change the Odoo copy.')
    allow_text_mms = fields.Boolean('Offer text-only MMS', copy=False,
        help='Allow a separate choice for each text message. MMS rates may apply.')

    @api.constrains('allow_text_mms', 'region', 'sid')
    def _check_text_mms_service(self):
        for rec in self:
            if rec.allow_text_mms and (rec.region != 'us1' or not valid_sid(rec.sid, 'MG')):
                raise ValidationError('Link a US1 service before offering text-only MMS.')

    @api.constrains('allow_sms_redaction', 'region', 'sid')
    def _check_redaction_service(self):
        for rec in self:
            if rec.allow_sms_redaction and (rec.region != 'us1' or not valid_sid(rec.sid, 'MG')):
                raise ValidationError('Link a US1 service before offering SMS redaction.')

    def _clear_binding(self):
        if self.allow_text_mms or self.allow_sms_redaction:
            self._save_service({'allow_text_mms': False, 'allow_sms_redaction': False})
        return super()._clear_binding()

    def _check_sms_redaction(self, company, sid, obfuscate):
        if not self or self.sid != sid or self.region != 'us1' or not self.allow_sms_redaction:
            raise ValidationError('Twilio SMS redaction is not enabled for this service.')
        self._check_delivery_service(company)
        verified_callbacks(self.env)
        if obfuscate:
            # Account settings can change independently of the last pool review.
            remote = self._remote(messaging_client(self.env['connect.settings'], services=True))
            if remote.sticky_sender is not False:
                raise ValidationError('Phone redaction requires Sticky Sender to be off at Twilio. '
                                      'No settings were changed and no message was sent.')

    def _check_text_mms(self, company, sid, sender):
        if not self or self.sid != sid or not self.allow_text_mms:
            raise ValidationError('Text-only MMS is not enabled for this service.')
        self._check_delivery_service(company)

        def eligible(member):
            return (member['kind'] in ('phone', 'short') and 'MMS' in (member['capabilities'] or '').split(', ')
                    and (not sender or sender == member['address']))

        approved = {(row.kind, row.sid, row.address) for row in self.sender_ids.filtered('present') if eligible(row)}
        if not approved:
            raise ValidationError('Check the MMS-capable phone numbers and short codes in the service.')
        rows = self._read_members(messaging_client(self.env['connect.settings']), ('phone', 'short'))
        current_senders = {(row['kind'], row['sid'], row['address']) for row in rows if eligible(row)}
        if current_senders != approved:
            raise ValidationError('The MMS sender pool changed. Refresh the service before sending.')

    def _check_delivery_service(self, company):
        self.ensure_one()
        if (self.company_id != company or not valid_sid(self.sid, 'MG')
                or current(self.env) != (self.account_sid, self.region)):
            raise ValidationError('Check the Messaging Service for this company, account and region.')

    def _fixed_address(self, member):
        if not member or not member.present or member.service_id != self or member.kind == 'channel':
            raise ValidationError('Select an active SMS sender in the selected service.')
        return member.address

    def _check_unused(self):
        super()._check_unused()
        settings = self.env['connect.settings'].sudo().with_company(self.company_id)
        if self in (settings._delivery_service(True), settings._delivery_service(False)):
            raise UserError('Remove this service from the sending settings before unlinking it.')

    def _check_pending_messages(self):
        super()._check_pending_messages()
        if self.operation == 'remove':
            settings = self.env['connect.settings'].sudo().with_company(self.company_id)
            pinned = settings.get_param('twilio_sms_sender_id')
            if pinned and pinned.service_id == self and pinned.sid == self.selected_sender.sid:
                raise UserError('Choose a different fixed sender before removing this one.')


class ServiceReceipt(models.Model):
    _inherit = 'connect.message'

    twilio_service_name = fields.Char('Messaging Service', readonly=True, copy=False)
    twilio_sender_policy = fields.Selection(SMS_POLICIES + [('whatsapp', 'WhatsApp sender'),
                                             ('schedule', 'Scheduling service'),
                                             ('rcs', 'RCS with automatic fallback')],
                                             string='Sender selection', readonly=True, copy=False)
    twilio_actual_sender = fields.Char('Confirmed sender', readonly=True, copy=False)

    @api.depends('status', 'sender_user', 'from_number', 'account_sid', 'twilio_sender_policy')
    def _compute_direction(self):
        # Only outbound requests store a sender policy. A pending pool may
        # have no local number, and removing the author clears sender_user.
        sent = self.filtered(lambda msg: msg.account_sid and msg.twilio_sender_policy and msg.status != 'received')
        for msg in sent:
            msg.direction = 'outgoing'
        remaining = self - sent
        if remaining:
            super(ServiceReceipt, remaining)._compute_direction()

    @api.depends('from_number', 'create_date', 'message_type', 'twilio_sender_policy',
                 'twilio_actual_sender', 'twilio_service_name', 'status', 'twilio_delivery_channel')
    def _compute_name(self):
        super()._compute_name()
        for rec in self:
            if rec.twilio_sender_policy == 'rcs' and rec.twilio_delivery_channel in ('sms', 'mms', 'fallback'):
                channel = dict(rec._fields['twilio_delivery_channel'].selection)[rec.twilio_delivery_channel]
                rec.name = '%s fallback via %s · %s · %s' % (channel, rec.twilio_service_name,
                                                             rec.status, rec.create_date)
            elif rec.twilio_sender_policy in ('pool', 'rcs') and not rec.twilio_actual_sender:
                rec.name = '%s via %s · %s' % ((rec.message_type or 'SMS').upper(),
                                              rec.twilio_service_name or 'Messaging Service', rec.status)

    def _masked_sms_destination(self, service_sid, destination):
        # This can confirm a status on an already bound message, never establish its SID.
        self.ensure_one()
        return (self.twilio_obfuscate_phone and self.message_type == 'sms' and self.direction == 'outgoing'
                and self.twilio_message_region == 'us1' and self.twilio_sender_policy in dict(SMS_POLICIES)
                and valid_sid(self.message_sid, '(?:SM|MM)') and valid_sid(service_sid, 'MG')
                and service_sid == self.messaging_service_sid and is_phone(self.to_number)
                and destination == self.to_number[:-4] + 'XXXX')

    def _service_identity(self, service_sid, source, destination, *, signed=False, refresh=False,
                          status=None, count=None):
        """Approve one sender binding for a known outgoing receipt."""
        self.ensure_one()
        if service_sid and self.messaging_service_sid and service_sid != self.messaging_service_sid:
            raise ValidationError('The Messaging Service does not match the receipt.')
        if self.twilio_sender_policy == 'rcs':
            return self._rcs_identity(service_sid, source, destination, status, count, signed=signed)
        whatsapp = self.message_type == 'WhatsApp'
        expected = ('whatsapp:' if whatsapp else '') + self.to_number
        if destination and destination != expected and not (
                (signed or refresh) and self._masked_sms_destination(service_sid, destination)):
            raise ValidationError('The recipient does not match the receipt.')
        if not self.twilio_sender_policy or not source:
            return {}
        value = sender_address(source, whatsapp)
        if self.twilio_message_region == 'ie1' and not ie_sender(value):
            raise ValidationError('The sender does not match the IE1 SMS route.')
        if (self.twilio_actual_sender and self.twilio_actual_sender != value
                or self.twilio_sender_policy != 'pool' and value != self.from_number):
            raise ValidationError('Sender mismatch on the Messaging Service receipt.')
        if signed and not (destination or service_sid):
            # A status-only callback is sufficient to advance delivery.
            return {}
        return {'from_number': value, 'twilio_actual_sender': value}

    @api.model
    def _incoming_service(self, account, sid):
        if not valid_sid(sid, 'MG'):
            return self.env[SERVICE]
        region = self.env['connect.settings'].get_param('twilio_region') or 'us1'
        return self.env[SERVICE].sudo().search([
            ('account_sid', '=', account), ('region', '=', region), ('sid', '=', sid)], limit=1)

    def _check_retry_service(self):
        for msg in self.filtered('account_sid'):
            whatsapp = msg.message_type == 'WhatsApp'
            company = msg.twilio_company_id or self.env.company
            sender, sid, policy, _name = self.env['connect.settings']._message_route(
                company, msg.from_number, whatsapp, False)
            if ((msg.twilio_sender_policy or policy) and
                    (msg.twilio_sender_policy != policy or sid != msg.messaging_service_sid
                     or policy != 'pool' and sender != msg.from_number)):
                raise ValidationError('The original sending service or policy changed. Open a new message.')
