"""Bounded, opt-in carrier and caller name checks on saved contact numbers."""
from odoo.addons.connect.compat import check_access, has_access
import json
import re
from urllib.parse import quote

import phonenumbers

from odoo import api, fields, models, tools
from odoo.exceptions import AccessError, UserError, ValidationError


ADMIN = 'connect.group_admin'
USER = 'connect.group_user'
INTERNAL = object()
LIMIT = 100
NO_CHECK = 'The lookup could not be confirmed. Check Telnyx before trying again tomorrow.'
CNAM = 'caller-name'
NO_NAME = 'No confirmed caller name. Check Telnyx before trying again tomorrow.'
LINE_TYPES = {'fixed line', 'mobile', 'voip', 'fixed line or mobile', 'toll free', 'premium rate',
              'shared cost', 'personal number', 'pager', 'uan', 'voicemail', 'unknown'}


def normalized(value, country):
    if not value or not re.fullmatch(r'\+?[0-9() .-]{4,36}', value.strip()):
        return False
    try:
        phone = phonenumbers.parse(value.strip(), country or None)
    except phonenumbers.NumberParseException:
        return False
    if not phonenumbers.is_possible_number(phone):
        return False
    return phonenumbers.format_number(phone, phonenumbers.PhoneNumberFormat.E164)


def parse_response(response, number):
    data = response.get('data') if isinstance(response, dict) else None
    if (not isinstance(data, dict) or response.get('errors') or data.get('errors')
            or data.get('phone_number') != number
            or type(data.get('valid_number')) is not bool):
        return {'state': 'unconfirmed'}
    if not data['valid_number']:
        return {'state': 'invalid'}
    carrier = data.get('carrier')
    if not isinstance(carrier, dict) or carrier.get('error_code') or carrier.get('errors'):
        return {'state': 'unconfirmed'}
    name = carrier.get('name') or carrier.get('normalized_carrier') or ''
    kind = carrier.get('type', 'unknown')
    if kind in (None, ''):
        kind = 'unknown'
    if (not isinstance(name, str) or not name.isprintable() or len(name) > 120
            or not isinstance(kind, str) or kind not in LINE_TYPES):
        return {'state': 'unconfirmed'}
    return {'state': 'done', 'carrier': name.strip(), 'type': kind}


def us_number(number):
    if not number or not number.startswith('+1'):
        return False
    try:
        return phonenumbers.region_code_for_number(phonenumbers.parse(number)) == 'US'
    except phonenumbers.NumberParseException:
        return False


def caller_name(response, number):
    data = response.get('data') if isinstance(response, dict) else None
    if (not isinstance(data, dict) or response.get('errors') or data.get('errors')
            or data.get('record_type', 'number_lookup') != 'number_lookup'
            or data.get('phone_number') != number or data.get('valid_number') is not True
            or data.get('country_code', 'US') != 'US' or not us_number(number)):
        return False
    block = data.get('caller_name')
    if not isinstance(block, dict) or block.get('error_code') or block.get('errors'):
        return False
    name = block.get('caller_name')
    if (not isinstance(name, str) or not name.isprintable() or not 1 <= len(name) <= 80
            or any(c in name for c in '<>%') or not name.strip()):
        return False
    return name.strip()


def advice(entry, stopped):
    if stopped:
        return 'SMS and MMS blocked on the default profile. The recipient opted out.'
    if entry.get('state') == 'invalid':
        return 'Invalid number. Check it with the contact before sending.'
    if entry.get('state') != 'done':
        return NO_CHECK
    kind = entry['type']
    if kind == 'mobile':
        return 'Mobile line. SMS may work. Confirm consent and sender support.'
    if kind in ('fixed line', 'pager', 'voicemail'):
        return 'SMS is unlikely. Ask for a mobile number or another channel.'
    return 'SMS support is uncertain. Confirm the preferred channel with the contact.'


class Settings(models.Model):
    _inherit = 'connect.settings'

    telnyx_lookup_access = fields.Selection(
        [('off', 'Disabled'), ('admin', 'Connect administrators'), ('user', 'Connect users')],
        string='Carrier checks on contacts', company_dependent=True, default='off', groups=ADMIN)
    telnyx_lookup_cnam = fields.Boolean(
        'Allow US caller name checks', company_dependent=True, default=False, groups=ADMIN,
        help='Enable separate paid CNAM requests for the same users. Only the requester sees the name.')
    telnyx_lookup_limit = fields.Integer(
        string='Daily checks per company', company_dependent=True, default=20, groups=ADMIN,
        help='1 to 100. Counts attempts, including timeouts. Resets at midnight UTC.')
    telnyx_lookup_usage = fields.Integer(
        string='Attempts today (UTC)', compute='_compute_lookup_usage', groups=ADMIN)
    # A readonly company-dependent field has no inverse before Odoo 18 and is never
    # stored. write() below keeps the allowance restricted to the check service.
    telnyx_lookup_book = fields.Text(company_dependent=True, copy=False, groups='base.group_no_one')

    @api.constrains('telnyx_lookup_limit', 'telnyx_lookup_access')
    def _check_lookup_limit(self):
        for row in self:
            if row.telnyx_lookup_access in ('user', 'admin') and not 1 <= row.telnyx_lookup_limit <= LIMIT:
                raise ValidationError('Set a daily limit between 1 and 100 carrier checks.')

    def write(self, vals):
        if 'telnyx_lookup_book' in vals and self.env.context.get('lookup_internal') is not INTERNAL:
            raise AccessError('Only the carrier check service can update the daily allowance.')
        return super().write(vals)

    def _lookup_page(self):
        self.ensure_one()
        today = fields.Datetime.to_string(fields.Datetime.now())[:10]
        page = json.loads(self.sudo().telnyx_lookup_book or '{}')
        return page if page.get('date') == today else {'date': today, 'checks': {}}

    @api.depends_context('company')
    @api.depends('telnyx_lookup_book')
    def _compute_lookup_usage(self):
        for row in self:
            row.telnyx_lookup_usage = len(row._lookup_page()['checks'])

    def _lookup_key(self, number, kind='carrier'):
        # Preserve existing carrier reservations through an upgrade.
        identity = (self.env.company.id, self._telnyx_installation_key(), number)
        if kind == CNAM:
            identity += (CNAM,)
        return tools.hmac(self.sudo().env, 'connect.telnyx.contact-check', identity)

    def _store_lookup_page(self, page):
        self.with_context(lookup_internal=INTERNAL, skip_protected_fields=True).write({
            'telnyx_lookup_book': json.dumps(page, separators=(',', ':'))})

    def _lock_lookups(self):
        self.ensure_one()
        self.flush_recordset()
        self.env.cr.execute('SELECT id FROM connect_settings WHERE id=%s FOR UPDATE', [self.id])
        self.invalidate_recordset(['telnyx_lookup_access', 'telnyx_lookup_cnam',
                                   'telnyx_lookup_limit', 'telnyx_lookup_book'])

    @api.model
    def _reset_contact_checks(self):
        settings = self.sudo().search([], limit=1)
        for company in self.env['res.company'].sudo().with_context(active_test=False).search([]):
            current = settings.with_company(company)
            if (current.telnyx_lookup_book or current.telnyx_lookup_cnam
                    or current.telnyx_lookup_access in ('user', 'admin')):
                current.with_context(lookup_internal=INTERNAL, skip_protected_fields=True).write({
                    'telnyx_lookup_access': 'off', 'telnyx_lookup_cnam': False, 'telnyx_lookup_book': False})


class Partner(models.Model):
    _inherit = 'res.partner'

    telnyx_lookup_visible = fields.Boolean(compute='_compute_contact_checks', groups=USER)
    telnyx_phone_check = fields.Char(compute='_compute_contact_checks', groups=USER, string='Phone check')
    telnyx_mobile_check = fields.Char(compute='_compute_contact_checks', groups=USER, string='Mobile check')
    telnyx_phone_advice = fields.Char(compute='_compute_contact_checks', groups=USER, string='Phone SMS guidance')
    telnyx_mobile_advice = fields.Char(compute='_compute_contact_checks', groups=USER, string='Mobile SMS guidance')
    telnyx_phone_sms_blocked = fields.Boolean(compute='_compute_contact_checks', groups=USER)
    telnyx_mobile_sms_blocked = fields.Boolean(compute='_compute_contact_checks', groups=USER)
    telnyx_can_check_phone = fields.Boolean(compute='_compute_contact_checks', groups=USER)
    telnyx_can_check_mobile = fields.Boolean(compute='_compute_contact_checks', groups=USER)
    telnyx_can_name_phone = fields.Boolean(compute='_compute_contact_checks', groups=USER)
    telnyx_can_name_mobile = fields.Boolean(compute='_compute_contact_checks', groups=USER)
    telnyx_phone_name_note = fields.Char(compute='_compute_contact_checks', groups=USER,
                                         string='Phone caller name request')
    telnyx_mobile_name_note = fields.Char(compute='_compute_contact_checks', groups=USER,
                                          string='Mobile caller name request')

    telnyx_same_mobile = fields.Boolean(compute='_compute_telnyx_same_mobile', groups=USER)

    @api.depends('mobile', 'phone')
    def _compute_telnyx_same_mobile(self):
        for row in self:
            row.telnyx_same_mobile = row.mobile == row.phone

    def _can_lookup(self, settings):
        access = settings.telnyx_lookup_access
        if not access or access == 'off' or not self.env.user.active or self.env.user.share:
            return False
        return bool(self.env.user.has_group(ADMIN) or (access == 'user' and self.env.user.has_group(USER)))

    def _lookup_number(self, column):
        # A local number needs the contact's own country. Never infer it
        # from a caller's context or a different company.
        return normalized(self[column], self.country_id.code) if column in ('phone', 'mobile') else False

    @api.depends_context('uid', 'company', 'allowed_company_ids')
    @api.depends('phone', 'mobile', 'country_id', 'country_id.code', 'company_id', 'active')
    def _compute_contact_checks(self):
        settings = self.env['connect.settings'].sudo().search([], limit=1)
        bound = bool(settings and self.env.user.active and not self.env.user.share
                     and self.env.user.has_group(USER) and settings._telnyx_binding_state() == 'ready')
        allowed = bound and self._can_lookup(settings)
        page = settings._lookup_page() if allowed else {}
        profile = settings.telnyx_messaging_profile_id if bound else False
        consent = self.env['connect.telnyx.sms.consent']
        for row in self:
            saved = row._origin
            current = bool(bound and saved and has_access(saved, 'read') and saved.active and row.active
                           and saved.company_id == row.company_id
                           and (not row.company_id or row.company_id == self.env.company))
            show = allowed and current
            visible = bool(show and (row.phone or row.mobile))
            for column in ('phone', 'mobile'):
                number = row._lookup_number(column) if current else False
                if number and number != saved._lookup_number(column):
                    number = False
                stopped = bool(number and profile and consent._latest(number, profile).blocked)
                visible = visible or stopped
                entry = page['checks'].get(settings._lookup_key(number)) if show and number else None
                summary = note = False
                if entry:
                    summary = entry['at'] + ' UTC'
                    if entry['state'] == 'done':
                        kind = 'VoIP' if entry['type'] == 'voip' else entry['type'].capitalize()
                        summary = ' · '.join([entry['carrier'] or 'Carrier unavailable', kind, summary])
                    note = advice(entry, False)
                elif show and row[column] and not number:
                    note = 'Save a single international number or set the contact country.'
                elif show and number and len(page['checks']) >= settings.telnyx_lookup_limit:
                    note = 'The company has reached its daily limit. Try again after midnight UTC.'
                row['telnyx_%s_check' % column] = summary
                row['telnyx_%s_sms_blocked' % column] = stopped
                row['telnyx_%s_advice' % column] = advice({}, True) if stopped else note
                row['telnyx_can_check_%s' % column] = bool(show and number and not entry and not note)
                cnam = bool(show and number and settings.telnyx_lookup_cnam and us_number(number))
                prior = page['checks'].get(settings._lookup_key(number, CNAM)) if cnam else None
                can_request = cnam and not prior and len(page['checks']) < settings.telnyx_lookup_limit
                row['telnyx_can_name_%s' % column] = can_request
                row['telnyx_%s_name_note' % column] = (
                    'Caller name requested at %s UTC. Names are not saved.' % prior['at'] if prior else False)
            row.telnyx_lookup_visible = visible

    def action_telnyx_check_phone(self):
        return self._check_contact_line('phone')

    def action_telnyx_check_mobile(self):
        return self._check_contact_line('mobile')

    def action_telnyx_phone_name(self):
        return self._check_contact_line('phone', CNAM)

    def action_telnyx_mobile_name(self):
        return self._check_contact_line('mobile', CNAM)

    def _check_contact_number(self, column, kind, settings):
        check_access(self, 'read')
        if (not self or not self.active or not settings or not self._can_lookup(settings)
                or self.company_id and self.company_id != self.env.company):
            raise AccessError('Carrier checks are unavailable for this contact.')
        number = self._lookup_number(column)
        if not number:
            raise UserError('Save a valid phone number on this contact first.')
        if kind == CNAM and (not settings.telnyx_lookup_cnam or not us_number(number)):
            raise AccessError('Caller name checks are unavailable for this number.')
        return number

    def _check_contact_line(self, column, kind='carrier'):
        self.ensure_one()
        check_access(self, 'read')
        if not self.env.user.has_group(USER):
            raise AccessError('Carrier checks are restricted to Connect users.')
        ctx = {'allowed_company_ids': [self.env.company.id]}
        # A billable GET must not repeat on a transaction retry. A second
        # tab sees the pending check even if the first response is lost.
        with self.env.registry.cursor() as cr:
            env = api.Environment(cr, self.env.uid, ctx)
            contact = env['res.partner'].browse(self.id).exists()
            settings = env['connect.settings'].sudo().search([], limit=1)
            if not settings:
                raise AccessError('Carrier checks are unavailable.')
            settings._lock_lookups()
            number = contact._check_contact_number(column, kind, settings)
            settings._telnyx_check_binding()
            key = settings._lookup_key(number, kind)
            page = settings._lookup_page()
            if key in page['checks']:
                return {'type': 'ir.actions.client', 'tag': 'reload'}
            if len(page['checks']) >= min(LIMIT, settings.telnyx_lookup_limit):
                raise UserError('The daily company limit for carrier checks has been reached.')
            attempt = {'state': 'pending', 'at': fields.Datetime.to_string(fields.Datetime.now())}
            page['checks'][key] = attempt
            settings._store_lookup_page(page)
            day = page['date']
        settings = self.env['connect.settings'].sudo()
        settings._telnyx_check_binding()
        if settings._lookup_key(number, kind) != key:
            raise UserError('The Telnyx account changed. Review it before checking a number.')
        name = False
        try:
            response = settings._telnyx_api_request(
                'GET', 'number_lookup/' + quote(number, safe=''), params={'type': kind}, timeout=8)
            if kind == CNAM:
                name = caller_name(response, number)
                result = {'state': 'done' if name else 'unconfirmed'}
            else:
                result = parse_response(response, number)
        except UserError:
            result = {'state': 'unconfirmed'}
        with self.env.registry.cursor() as cr:
            env = api.Environment(cr, self.env.uid, ctx)
            settings = env['connect.settings'].sudo().search([], limit=1)
            settings._lock_lookups()
            page = settings._lookup_page()
            if page['date'] == day and page['checks'].get(key) == attempt:
                if name:
                    contact = env['res.partner'].browse(self.id).exists()
                    settings._telnyx_check_binding()
                    current = contact._check_contact_number(column, kind, settings)
                    if current != number or settings._lookup_key(current, kind) != key:
                        raise UserError('The contact number or account changed. Refresh the contact.')
                page['checks'][key] = dict(result, at=attempt['at'])
                settings._store_lookup_page(page)
            else:
                name = False
        if kind == CNAM:
            return {'type': 'ir.actions.client', 'tag': 'display_notification', 'params': {
                'title': 'Caller ID label · unverified' if name else 'Caller name unavailable',
                'message': ('%s · Shown once. This label does not prove identity.' % name) if name else NO_NAME,
                'sticky': True, 'type': 'info' if name else 'warning',
                'next': {'type': 'ir.actions.act_window_close'},
            }}
        return {'type': 'ir.actions.client', 'tag': 'reload'}
