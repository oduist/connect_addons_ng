"""Memberships belong to a service. Removing one never releases a number."""

import re
import time

from odoo import api, fields, models, release
from odoo.exceptions import AccessError, UserError, ValidationError

from .catalog import check_rows
from .messaging_service import MEMBER, SERVICE, changes, verify
from .routing import shown
from .twilio_api import callback_url, paid_request, read_pages, request, require_admin, valid_sid

KINDS = [('phone', 'Phone number'), ('short', 'Short code'), ('channel', 'Channel'),
         ('alpha', 'Alphanumeric sender'), ('destination', 'Alphanumeric by country')]
RESOURCES = {
    'phone': ('phone_numbers', 'PN', 'phone_number'),
    'short': ('short_codes', 'SC', 'short_code'),
    'channel': ('channel_senders', 'XE', 'sender'),
    'alpha': ('alpha_senders', 'AI', 'alpha_sender'),
    'destination': ('destination_alpha_senders', 'AI', 'alpha_sender'),
}


def available_kinds(service):
    return ('phone', 'short', 'alpha') if service.region == 'ie1' else tuple(RESOURCES)


def resource(client, service, kind):
    if kind not in available_kinds(service):
        raise ValidationError('This type of sender is unavailable in the selected region.')
    return getattr(client.messaging.v1.services(service.sid), RESOURCES[kind][0])


def membership(service, kind, row, sid=None):
    _, prefix, field = RESOURCES[kind]
    verify(row, service.account_sid, prefix, sid)
    parent = row.messaging_service_sid if kind == 'channel' else row.service_sid
    address = getattr(row, field)
    if parent != service.sid or not address:
        raise UserError('This sender does not belong to the selected service.')
    country = getattr(row, 'iso_country_code', None) or getattr(row, 'country_code', None)
    caps = getattr(row, 'capabilities', None) or []
    return {'kind': kind, 'sid': row.sid, 'address': address, 'country': country or False,
            'channel_type': getattr(row, 'sender_type', None) or False,
            'capabilities': ', '.join(sorted(str(cap).upper() for cap in caps)) or False}


class MessagingSender(models.Model):
    _name = MEMBER
    _description = 'Twilio sender pool membership'
    _rec_name = 'address'
    _order = 'kind, address, country, sid'

    service_id = fields.Many2one(SERVICE, required=True, index=True, ondelete='cascade')
    kind = fields.Selection(KINDS, required=True)
    sid = fields.Char('Sender SID', required=True)
    address = fields.Char(required=True)
    country = fields.Char('Country')
    channel_type = fields.Char()
    capabilities = fields.Char()
    present = fields.Boolean('In pool')
    checked = fields.Datetime('Checked at')

    if release.version_info[0] >= 19:
        _member = models.Constraint('UNIQUE(service_id, kind, sid)', 'This sender is already in the pool.')
    else:
        _sql_constraints = [('member', 'UNIQUE(service_id, kind, sid)', 'This sender is already in the pool.')]

    @api.model_create_multi
    def create(self, vals_list):
        raise AccessError('Read the sender pool to record verified memberships.')

    def write(self, vals):
        raise AccessError('Refresh the Twilio sender to update its membership.')

    @api.model
    def _record_pool(self, service, rows, kinds=(), country=None):
        """Only mark missing rows for collections read in full."""
        now = fields.Datetime.now()
        old = {(m.kind, m.sid): m for m in service.sender_ids}
        new = []
        for values in rows:
            key = values['kind'], values['sid']
            item = old.pop(key, None)
            values = dict(values, checked=now, present=True)
            if item:
                super(MessagingSender, item).write(values)
            else:
                new.append(dict(values, service_id=service.id))
        if new:
            super().create(new)
        missing = self.browse([m.id for m in old.values()
                               if m.kind in kinds and m.present and (not country or m.country == country)])
        if missing:
            missing._mark_missing()

    def _mark_missing(self):
        super().write({'present': False, 'checked': fields.Datetime.now()})

    def _fetch_member(self, client):
        self.ensure_one()
        ref = resource(client, self.service_id, self.kind)(self.sid)
        row = request('sender association', ref.fetch)
        return ref, membership(self.service_id, self.kind, row, self.sid)

    def action_read_sender(self):
        self.ensure_one()
        require_admin(self)
        service = self.service_id
        service._lock_service()
        _, data = self._fetch_member(service._check_service())
        self._record_pool(service, [data])
        service._save_service({})
        return True


class ServicePool(models.Model):
    _inherit = SERVICE

    pool_filter = fields.Selection(KINDS, 'Sender type to read', copy=False)
    pool_country = fields.Many2one('res.country', string='Destination to read', copy=False)
    short_label = fields.Char('New short code name', size=64, copy=False)
    short_current_api = fields.Boolean('Use TwiML API 2010-04-01 for this short code', copy=False)
    add_kind = fields.Selection(KINDS, 'Sender type', default='phone', copy=False)
    add_sid = fields.Char('Sender SID', copy=False)
    add_alpha = fields.Char('Sender text', size=11, copy=False)
    add_country = fields.Many2one('res.country', string='Destination', copy=False)
    selected_sender = fields.Many2one(MEMBER, string='Current member', copy=False, ondelete='set null')

    def _save_service(self, vals, notice=False):
        if any(('operation' in vals and vals['operation'] != rec.operation) or
               ('selected_sender' in vals and vals['selected_sender'] != rec.selected_sender.id) for rec in self):
            vals = {'keep_fallback': False, 'short_label': False, 'short_current_api': False,
                    'publish_status': False, 'inbound_mode': 'keep', **vals}
        return super()._save_service(vals, notice)

    @api.onchange('operation', 'selected_sender')
    def _onchange_route_target(self):
        self.review_revision = self.review_preview = False
        self.keep_fallback = self.short_label = self.short_current_api = False
        self.publish_status = False
        self.inbound_mode = 'keep'

    def _read_members(self, client, kinds=(), *, country=None):
        deadline = time.monotonic() + 30
        result = []
        for kind in kinds or available_kinds(self):
            ref = resource(client, self, kind)
            filters = {'iso_country_code': country} if country and kind == 'destination' else {}
            rows = read_pages(ref, 'sender pool (%s)' % kind, deadline=deadline, **filters)
            for row in check_rows(rows, RESOURCES[kind][1], self.account_sid, kind):
                data = membership(self, kind, row)
                if country and data['country'] != country:
                    raise UserError('Twilio returned a sender outside the requested country. Refresh the full pool.')
                result.append(data)
        return result

    def action_read_pool(self):
        self._lock_service()
        client = self._check_service()
        self._remote(client)
        kinds = [self.pool_filter] if self.pool_filter else available_kinds(self)
        country = self.pool_country.code if self.pool_filter == 'destination' else None
        rows = self._read_members(client, kinds, country=country)
        self.env[MEMBER]._record_pool(self, rows, kinds, country=country)
        scope = ' for %s' % country if country else ''
        self._save_service({'selected_sender': False, 'short_label': False, 'short_current_api': False,
                            'keep_fallback': False}, 'Sender count%s · %s' % (scope, len(rows)))
        return True

    def _sender_plan(self, client, row):
        if self.operation == 'add':
            return self._addition(client, row)
        member = self.selected_sender
        if not member or member.service_id != self or not member.present:
            raise ValidationError('Select a current sender of this service. Refresh the pool if needed.')
        ref, data = member._fetch_member(client)
        if data['address'] != member.address or data['country'] != member.country:
            raise UserError('This sender changed. Refresh the pool before continuing.')
        if self.operation in ('short_route', 'short_name'):
            return self._short_change(client, row, data)
        if self.operation != 'remove':
            raise ValidationError('Select a supported pool operation.')
        self._check_pending_messages()
        if member.kind in ('phone', 'short', 'channel') and not row.use_inbound_webhook_on_number:
            self._routing_allowed()
        text = 'Remove %s (%s) from this service only. Sender configuration is retained.' % (
            member.address, member.sid)
        return text, data, lambda: self._remove_sender(ref, member)

    def _short_change(self, client, row, data):
        if data['kind'] != 'short':
            raise ValidationError('Choose a short code in this service.')
        ref = client.short_codes(data['sid'])
        old = verify(request('short code', ref.fetch), self.account_sid, 'SC', data['sid'])
        if old.short_code != data['address']:
            raise UserError('The account short code differs from the service member.')
        note = ''
        before = {key: getattr(old, key) for key in ('friendly_name', 'api_version', 'sms_url', 'sms_method',
                                                   'sms_fallback_url', 'sms_fallback_method')}
        if self.operation == 'short_name':
            label = (self.short_label or '').strip()
            if not label or not label.isprintable():
                raise ValidationError('Enter a short code name of up to 64 printable characters.')
            wanted = {'friendly_name': label}
        else:
            self._routing_allowed()
            if not row.use_inbound_webhook_on_number:
                raise ValidationError('Choose a short code on a service using individual sender webhooks.')
            wanted = {'sms_url': callback_url(self.env, 'message'), 'sms_method': 'POST'}
            if self.short_current_api:
                wanted['api_version'] = '2010-04-01'
            elif old.api_version and old.api_version != '2010-04-01':
                raise ValidationError('Review the API version and enable TwiML API 2010-04-01 for this code.')
            note = self._message_fallback(wanted, old.sms_fallback_url, 'sms_')
        delta = {key: val for key, val in wanted.items() if val != before[key]}
        if not delta:
            return 'The short code already has these settings.', {}, None

        def publish():
            result = verify(request('short code update', ref.update, **delta), self.account_sid, 'SC', data['sid'])
            if result.short_code != data['address'] or any(getattr(result, k) != v for k, v in delta.items()):
                raise UserError('Twilio did not confirm the requested short code change.')

        text = 'Short code %s\n%s' % (old.short_code, changes(delta, before))
        return text + note, (data, before, delta), publish

    def _addition(self, client, row):
        kind = self.add_kind
        if kind not in available_kinds(self):
            raise ValidationError('Select a supported sender type for the service region.')
        metadata = {}
        if kind in ('alpha', 'destination'):
            alpha = (self.add_alpha or '').strip()
            if not re.fullmatch(r'[A-Za-z0-9 +_&-]{1,11}', alpha) or not re.search('[a-zA-Z]', alpha):
                raise ValidationError('Use up to 11 sender characters, including at least one letter.')
            payload = {'alpha_sender': alpha}
            if kind == 'destination' and self.add_country:
                payload['iso_country_code'] = self.add_country.code
            members = self._read_members(client, [kind])
            if any(m['address'].casefold() == alpha.casefold()
                   and m['country'] == payload.get('iso_country_code', False) for m in members):
                raise UserError('This sender is already present. Refresh the pool.')
            label = '%s · %s' % (alpha, payload.get('iso_country_code') or 'all countries')
            metadata['members'] = members
        else:
            sid = (self.add_sid or '').strip()
            if not valid_sid(sid, RESOURCES[kind][1]):
                raise ValidationError('Use the sender SID for the selected type.')
            assigned = read_pages(client.messaging.v1.services, 'sender assignment', sender_sid_query=sid)
            if check_rows(assigned, 'MG', self.account_sid, 'service'):
                raise UserError('The sender already belongs to a service. Connect will not move it.')
            if kind == 'channel':
                if client.username != self.account_sid:
                    raise ValidationError('Use the account Auth Token to confirm channel ownership.')
                sender = request('channel sender', client.messaging.v2.channels_senders(sid).fetch)
                if sender.sid != sid or not sender.sender_id:
                    raise UserError('Check the channel sender in the active Twilio account.')
                label = sender.sender_id
                payload = {'sid': sid}
            else:
                is_code = kind == 'short'
                source = client.short_codes if is_code else client.incoming_phone_numbers
                sender = verify(request('account sender', source(sid).fetch), self.account_sid,
                                RESOURCES[kind][1], sid)
                label = sender.short_code if is_code else sender.phone_number
                if self.region == 'ie1' and not is_code and (
                        not label or label.startswith('+1')
                        or not any(k.lower() == 'sms' and v for k, v in (sender.capabilities or {}).items())):
                    raise ValidationError('Select an SMS-capable number outside +1 for IE1.')
                if not label or not is_code and not any(
                        str(k).lower() in ('sms', 'mms') and v for k, v in (sender.capabilities or {}).items()):
                    raise UserError('Select an account sender with messaging capability.')
                payload = {'short_code_sid' if is_code else 'phone_number_sid': sid}
                metadata = {k: getattr(sender, k, None) for k in (
                    'sms_url', 'sms_method', 'sms_fallback_url', 'sms_fallback_method', 'sms_application_sid')}
            if not row.use_inbound_webhook_on_number:
                self._routing_allowed()
                if not row.inbound_request_url:
                    raise UserError('Configure an inbound route or preserve the sender’s own webhook before adding it.')
        text = 'Add %s   %s' % (dict(KINDS)[kind], label)
        if kind not in ('alpha', 'destination'):
            text += '\n' + sid
            if row.use_inbound_webhook_on_number:
                text += '\nPreserve this sender’s inbound route.'
            else:
                text += '\nIncoming messages will use %s.' % shown('inbound_request_url', row.inbound_request_url)
        return text, (kind, label, payload, metadata), lambda: self._add_sender(client, kind, payload, label)

    def _add_sender(self, client, kind, payload, label):
        def submit():
            ref = resource(client, self, kind)
            row = request('sender addition', ref.create, **payload)
            sid = payload.get('phone_number_sid') or payload.get('short_code_sid') or payload.get('sid')
            data = membership(self, kind, row, sid)
            if (data['address'] != payload.get('alpha_sender', label)
                    or kind == 'destination' and data['country'] != payload.get('iso_country_code', False)):
                raise UserError('Review the returned address and country in Twilio before continuing.')
            return data

        data = paid_request(self.env, 'AddMessagingSender', (self.sid, kind), payload, submit)
        self.env[MEMBER]._record_pool(self, [data])
        self._save_service({'add_sid': False, 'add_alpha': False, 'add_country': False})

    def _remove_sender(self, ref, member):
        if not request('sender removal', ref.delete):
            raise UserError('Twilio did not confirm the removal. Read the sender pool.')
        self.sender_ids.filtered(lambda m: m.sid == member.sid)._mark_missing()
        self._save_service({'selected_sender': False})
