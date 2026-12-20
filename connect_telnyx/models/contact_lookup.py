"""Bounded, opt-in carrier checks on saved contact numbers."""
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
    if (not isinstance(data, dict) or data.get('phone_number') != number
            or type(data.get('valid_number')) is not bool):
        return {'state': 'unconfirmed'}
    if not data['valid_number']:
        return {'state': 'invalid'}
    carrier = data.get('carrier')
    if not isinstance(carrier, dict) or carrier.get('error_code'):
        return {'state': 'unconfirmed'}
    name = carrier.get('name') or carrier.get('normalized_carrier') or ''
    kind = carrier.get('type', 'unknown')
    if kind in (None, ''):
        kind = 'unknown'
    if (not isinstance(name, str) or not name.isprintable() or len(name) > 120
            or not isinstance(kind, str) or kind not in LINE_TYPES):
        return {'state': 'unconfirmed'}
    return {'state': 'done', 'carrier': name.strip(), 'type': kind}


def advice(entry, stopped):
    if stopped:
        return 'SMS blocked on the default profile. The recipient opted out.'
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
    telnyx_lookup_limit = fields.Integer(
        string='Daily checks per company', company_dependent=True, default=20, groups=ADMIN,
        help='1 to 100. Counts attempts, including timeouts. Resets at midnight UTC.')
    telnyx_lookup_usage = fields.Integer(
        string='Attempts today (UTC)', compute='_compute_lookup_usage', groups=ADMIN)
    telnyx_lookup_book = fields.Text(
        company_dependent=True, readonly=True, copy=False, groups='base.group_no_one')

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

    def _lookup_key(self, number):
        return tools.hmac(self.sudo().env, 'connect.telnyx.contact-check',
                          (self.env.company.id, self._telnyx_installation_key(), number))

    def _store_lookup_page(self, page):
        self.with_context(lookup_internal=INTERNAL, skip_protected_fields=True).write({
            'telnyx_lookup_book': json.dumps(page, separators=(',', ':'))})

    def _lock_lookups(self):
        self.ensure_one()
        self.flush_recordset()
        self.env.cr.execute('SELECT id FROM connect_settings WHERE id=%s FOR UPDATE', [self.id])
        self.invalidate_recordset(['telnyx_lookup_access', 'telnyx_lookup_limit', 'telnyx_lookup_book'])

    @api.model
    def _reset_contact_checks(self):
        settings = self.sudo().search([], limit=1)
        for company in self.env['res.company'].sudo().with_context(active_test=False).search([]):
            current = settings.with_company(company)
            if current.telnyx_lookup_book or current.telnyx_lookup_access in ('user', 'admin'):
                current.with_context(lookup_internal=INTERNAL, skip_protected_fields=True).write({
                    'telnyx_lookup_access': 'off', 'telnyx_lookup_book': False})


class Partner(models.Model):
    _inherit = 'res.partner'

    telnyx_lookup_visible = fields.Boolean(compute='_compute_contact_checks', groups=USER)
    telnyx_phone_check = fields.Char(compute='_compute_contact_checks', groups=USER, string='Phone check')
    telnyx_mobile_check = fields.Char(compute='_compute_contact_checks', groups=USER, string='Mobile check')
    telnyx_phone_advice = fields.Char(compute='_compute_contact_checks', groups=USER, string='Phone SMS guidance')
    telnyx_mobile_advice = fields.Char(compute='_compute_contact_checks', groups=USER, string='Mobile SMS guidance')
    telnyx_can_check_phone = fields.Boolean(compute='_compute_contact_checks', groups=USER)
    telnyx_can_check_mobile = fields.Boolean(compute='_compute_contact_checks', groups=USER)

    def _can_lookup(self, settings):
        access = settings.telnyx_lookup_access
        if not access or access == 'off' or not self.env.user.active or self.env.user.share:
            return False
        return bool(self.env.user.has_group(ADMIN) or (access == 'user' and self.env.user.has_group(USER)))

    def _lookup_number(self, column):
        # A local number needs the contact's own country. Never infer it
        # from a caller's context or a different company.
        return normalized(self[column], self.country_id.code) if column in ('phone', 'mobile') else False

    @api.depends_context('uid', 'company')
    @api.depends('phone', 'mobile', 'country_id', 'country_id.code', 'company_id', 'active')
    def _compute_contact_checks(self):
        settings = self.env['connect.settings'].sudo().search([], limit=1)
        allowed = bool(settings and self._can_lookup(settings) and settings._telnyx_binding_state() == 'ready')
        page = settings._lookup_page() if allowed else {}
        profile = settings.telnyx_messaging_profile_id if allowed else False
        for row in self:
            show = allowed and row.active and (not row.company_id or row.company_id == self.env.company)
            row.telnyx_lookup_visible = bool(show and (row.phone or row.mobile))
            for column in ('phone', 'mobile'):
                number = row._lookup_number(column) if show else False
                entry = page['checks'].get(settings._lookup_key(number)) if number else None
                summary = note = False
                if entry:
                    summary = entry['at'] + ' UTC'
                    if entry['state'] == 'done':
                        kind = 'VoIP' if entry['type'] == 'voip' else entry['type'].capitalize()
                        summary = ' · '.join([entry['carrier'] or 'Carrier unavailable', kind, summary])
                    consent = self.env['connect.telnyx.sms.consent']
                    note = advice(entry, profile and consent._latest(number, profile).blocked)
                elif show and row[column] and not number:
                    note = 'Enter a single international number or set the contact country.'
                elif number and len(page['checks']) >= settings.telnyx_lookup_limit:
                    note = 'The company has reached its daily limit. Try again after midnight UTC.'
                row['telnyx_%s_check' % column] = summary
                row['telnyx_%s_advice' % column] = note
                row['telnyx_can_check_%s' % column] = bool(number and not entry and not note)

    def action_telnyx_check_phone(self):
        return self._check_contact_line('phone')

    def action_telnyx_check_mobile(self):
        return self._check_contact_line('mobile')

    def _check_contact_line(self, column):
        self.ensure_one()
        self.check_access('read')
        if not self.env.user.has_group(USER):
            raise AccessError('Carrier checks are restricted to Connect users.')
        ctx = {'allowed_company_ids': [self.env.company.id]}
        # A billable GET must not repeat on a transaction retry. A second
        # tab sees the pending check even if the first response is lost.
        with self.env.registry.cursor() as cr:
            env = api.Environment(cr, self.env.uid, ctx)
            contact = env['res.partner'].browse(self.id).exists()
            contact.check_access('read')
            settings = env['connect.settings'].sudo().search([], limit=1)
            if (not contact or not contact.active or not settings or not contact._can_lookup(settings)
                    or contact.company_id and contact.company_id != env.company):
                raise AccessError('Carrier checks are unavailable for this contact.')
            number = contact._lookup_number(column)
            if not number:
                raise UserError('Save a valid phone number on this contact first.')
            settings._lock_lookups()
            settings._telnyx_check_binding()
            key = settings._lookup_key(number)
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
        if settings._lookup_key(number) != key:
            raise UserError('The Telnyx account changed. Review it before checking a number.')
        try:
            response = settings._telnyx_api_request(
                'GET', 'number_lookup/' + quote(number, safe=''), params={'type': 'carrier'}, timeout=8)
            result = parse_response(response, number)
        except UserError:
            result = {'state': 'unconfirmed'}
        with self.env.registry.cursor() as cr:
            settings = api.Environment(cr, self.env.uid, ctx)['connect.settings'].sudo().search([], limit=1)
            settings._lock_lookups()
            page = settings._lookup_page()
            if page['date'] == day and page['checks'].get(key) == attempt:
                page['checks'][key] = dict(result, at=attempt['at'])
                settings._store_lookup_page(page)
        return {'type': 'ir.actions.client', 'tag': 'reload'}
