"""One approval per connected employee, caller and related document."""
from odoo.addons.connect.compat import group_rows, has_access
from datetime import timedelta
import logging
import math
import re
import secrets
from urllib.parse import urlsplit

import phonenumbers

from odoo import api, fields, models, tools
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.addons.connect.models.call import CALL_END_STATUSES

from .contact_lookup import normalized
from .recording_control import UUID
from .utils import has_errors


_logger = logging.getLogger(__name__)
ADMIN = 'connect.group_admin'
PRIVATE = 'base.group_no_one'
INTERNAL = object()
DURATION = 300
ALPHABET = '23456789ABCDEFGHJKMNPQRSTUVWXYZ'
FIELDS = {'telnyx_verify_hash', 'telnyx_verify_subject', 'telnyx_verify_data',
          'telnyx_verify_sent', 'telnyx_verify_times'}
BLOCKED = 'This request is unavailable. Check the call, contact, company and document permissions.'
SETUP = 'Use an authorized HTTPS installation, signed callbacks and a dedicated Telnyx Verify profile.'
PROFILE = 'Check the selected Verify channel, approved countries, code length and daily spend limit.'
CHANNELS = [('sms', 'SMS only'), ('whatsapp', 'WhatsApp only'), ('call', 'Voice call only'),
            ('sms_whatsapp', 'SMS or WhatsApp'), ('sms_call', 'SMS or voice call'),
            ('whatsapp_call', 'WhatsApp or voice call'), ('sms_whatsapp_call', 'SMS, WhatsApp or voice call')]
DELIVERY = {'sms': 'verifications/sms', 'call': 'verifications/call', 'whatsapp': 'verifications/whatsapp'}


def reference_hash(env, value):
    if not isinstance(value, str) or len(value) > 24 or not value.isascii():
        return False
    value = value.upper().replace(' ', '').replace('-', '')
    if len(value) != 10 or any(letter not in ALPHABET for letter in value):
        return False
    return tools.hmac(env, 'connect.telnyx.document.check', value)


def checked_profile(response, profile, phone, channel='sms'):
    data = response.get('data') if not has_errors(response) else None
    if (not isinstance(data, dict) or data.get('id') != profile
            or not isinstance(channel, str) or channel not in DELIVERY):
        raise UserError(PROFILE)
    policy = data.get(channel)
    if not isinstance(policy, dict):
        raise UserError(PROFILE)
    digits = policy.get('code_length')
    countries = policy.get('whitelisted_destinations')
    country = phonenumbers.region_code_for_number(phonenumbers.parse(phone))
    budget = data.get('daily_spend_limit')
    if (type(digits) is not int or not 6 <= digits <= 10
            or data.get('daily_spend_limit_enabled') is not True
            or type(budget) not in (int, float) or budget <= 0
            or (type(budget) is float and not math.isfinite(budget))
            or not country or not isinstance(countries, list)
            or (country not in countries and countries != ['*'])):
        raise UserError(PROFILE)
    return digits


def checked_delivery(response, profile, phone, channel='sms'):
    body = response.get('data') if not has_errors(response) else None
    if (isinstance(channel, str) and channel in DELIVERY and isinstance(body, dict)
            and body.get('status') == 'pending' and body.get('type') == channel
            and body.get('phone_number') == phone and body.get('verify_profile_id') == profile
            and not body.get('custom_code') and isinstance(body.get('id'), str)
            and UUID.fullmatch(body['id'])):
        return body['id']
    return False


class VerificationSettings(models.Model):
    _inherit = 'connect.settings'

    telnyx_verify_documents = fields.Boolean(
        'Verify callers before opening related records', groups=ADMIN, copy=False,
        help='Applies to existing records opened from Number details. Requires a signed incoming web phone call.')
    telnyx_verify_profile = fields.Char('Verify profile ID', groups=ADMIN, copy=False)
    telnyx_verify_channels = fields.Selection(
        CHANNELS, string='Code delivery', groups=ADMIN, default='sms', copy=False,
        help='Allow only channels enabled on this Verify profile. Each delivery requires separate consent.')
    telnyx_verify_page = fields.Char('Caller verification page', compute='_compute_verification_page', groups=ADMIN)

    def _verification_page(self):
        base = self.sudo().get_param('api_url') or ''
        parts = urlsplit(base)
        if (parts.scheme != 'https' or not parts.hostname or parts.path not in ('', '/')
                or parts.username or parts.password or parts.query or parts.fragment):
            return False
        return base.rstrip('/') + '/telnyx/verify'

    def _compute_verification_page(self):
        for row in self:
            row.telnyx_verify_page = row._verification_page()

    def _verification_channels(self):
        policy = self.sudo().get_param('telnyx_verify_channels')
        return policy.split('_') if policy in dict(CHANNELS) else []

    def _document_profile(self):
        settings = self.sudo()
        settings._telnyx_check_binding()
        profile = settings.get_param('telnyx_verify_profile')
        if (not settings.get_param('telnyx_verify_documents') or not settings.get_param('telnyx_verify_requests')
                or not settings._verification_channels()
                or not settings._verification_page() or not UUID.fullmatch(profile or '')):
            raise UserError(SETUP)
        return profile

    @api.constrains('telnyx_verify_documents', 'telnyx_verify_profile', 'telnyx_verify_requests',
                    'telnyx_verify_channels')
    def _check_verification_access(self):
        for row in self.sudo():
            if row.telnyx_verify_documents and row.telnyx_verify_profile:
                row._document_profile()


class VerifiedDocument(models.Model):
    _inherit = 'connect.user'

    @api.model
    def _document_leg(self, partner, actor):
        if (not partner or not partner.active or actor.telnyx_practice
                or partner.company_id and partner.company_id != self.env.company):
            raise AccessError(BLOCKED)
        candidate = self.env['connect.channel'].sudo().search([
            ('called_pbx_user', '=', actor.id), ('called_user', '=', self.env.uid),
            ('status', '=', 'in-progress'), ('telnyx_capture_verified', '=', True),
            ('call.partner', '=', partner.id), ('call.direction', '=', 'incoming'),
            ('call.answered_user', 'in', [False, self.env.uid]), ('call.status', '=', 'in-progress'),
            ('parent_channel', '!=', False)], limit=2)
        # The shared ledger records the answering user only when the call ends.
        # Until then the only connected employee leg identifies the winner.
        if len(candidate) != 1 or candidate.call.channels.filtered(
                lambda line: line.parent_channel and line.status == 'in-progress') != candidate:
            raise AccessError(BLOCKED)
        leg = self.env['connect.channel']._telnyx_browser_leg({'channel_sid': candidate.sid}, lock=True)
        if (leg != candidate or leg.call._telnyx_route_company() != self.env.company
                or leg.parent_channel.caller != leg.call.caller
                or not re.fullmatch(r'\+[1-9][0-9]{6,14}', leg.call.caller or '')):
            raise AccessError(BLOCKED)
        phone = leg.call.caller
        partners = self.env['res.partner'].sudo()
        # The phone_mobile_search SQL expression can otherwise see a previous
        # number after the contact was edited in this very transaction.
        partners.flush_model(['phone', 'mobile', 'phone_sanitized'])
        match = partners.search([
            ('company_id', 'in', [False, self.env.company.id]),
            '|', ('phone_sanitized', '=', phone), ('phone_mobile_search', '=', phone)], limit=2)
        if (match != partner or phone not in {normalized(partner.phone, partner.country_id.code),
                                             normalized(partner.mobile, partner.country_id.code)}):
            raise AccessError(BLOCKED)
        return leg, phone

    @api.model
    def _document_scope(self, partner_id, key, record_id=None):
        """Resolve the installed bridge and all access rules under the operator's identity."""
        if (type(partner_id) is not int or not isinstance(key, str) or not key or len(key) > 100
                or (record_id is not None and (type(record_id) is not int or record_id <= 0))):
            raise AccessError(BLOCKED)
        employee = self.with_context({}, allowed_company_ids=[self.env.company.id])
        actor = employee._telnyx_operator()
        settings = employee.env['connect.settings'].sudo()
        profile = settings._document_profile()
        partner = employee.env['res.partner'].search([('id', '=', partner_id)], limit=1)
        leg, phone = employee._document_leg(partner, actor)
        choices = partner._connect_contact_documents(key)
        if len(choices) != 1 or not choices[0]['count']:
            raise AccessError(BLOCKED)
        doc = choices[0]
        if record_id is not None:
            model = employee.env[doc['model']]
            record = model.search([('id', '=', record_id), *doc['domain']], limit=1)
            if not record or not has_access(record, 'read'):
                raise AccessError(BLOCKED)
        return leg, phone, profile, doc

    @api.model
    def telnyx_verification_selection(self, partner_id, key):
        _leg, _phone, _profile, doc = self._document_scope(partner_id, key)
        return {'model': doc['model'], 'domain': doc['domain']}

    @api.model
    def telnyx_begin_verification(self, partner_id, key, record_id, agreed=False, channel='sms'):
        if agreed is not True or type(record_id) is not int:
            raise UserError('Select one record and confirm how the caller wants to receive the code.')
        leg, phone, profile, doc = self._document_scope(partner_id, key, record_id)
        settings = leg.env['connect.settings']
        if not isinstance(channel, str) or channel not in settings._verification_channels():
            raise UserError('This verification method is unavailable. Reopen Number details.')
        leg._verification_limits(phone)
        try:
            response = settings._telnyx_api_request('GET', 'verify_profiles/' + profile, timeout=7)
        except UserError:
            raise UserError(PROFILE) from None
        digits = checked_profile(response, profile, phone, channel)
        value = ''.join(secrets.choice(ALPHABET) for _ in range(10))
        token = reference_hash(leg.env, value)
        leg._reserve_verification(token, phone, {
            'uid': self.env.uid, 'company': self.env.company.id, 'partner': partner_id,
            'key': key, 'model': doc['model'], 'record': record_id, 'call': leg.call.id,
            'binding': settings._telnyx_installation_key(), 'profile': profile,
            'channel': channel, 'digits': digits, 'stage': 'queued', 'tries': 0})
        return {'reference': value[:5] + '-' + value[5:], 'page': settings._verification_page(),
                'seconds': DURATION}

    @api.model
    def telnyx_open_verified(self, reference):
        self._telnyx_operator()
        leg = self.env['connect.channel']._find_verification(reference)
        data = leg.telnyx_verify_data if leg else {}
        if not data or data['uid'] != self.env.uid or data['company'] != self.env.company.id:
            raise AccessError(BLOCKED)
        if data['stage'] in ('queued', 'sent'):
            return {'waiting': True}
        if data['stage'] != 'accepted':
            raise AccessError(BLOCKED)
        leg._current_verification(data)
        leg._end_verification()
        return {'model': data['model'], 'id': data['record']}

    @api.model
    def telnyx_cancel_verification(self, reference):
        self._telnyx_operator()
        leg = self.env['connect.channel']._find_verification(reference)
        if leg and leg.telnyx_verify_data['uid'] == self.env.uid and leg.telnyx_verify_data['company'] == self.env.company.id:
            leg._end_verification()
        return True


class VerificationLeg(models.Model):
    _inherit = 'connect.channel'

    telnyx_verify_hash = fields.Char(copy=False, groups=PRIVATE, readonly=True, index=True)
    telnyx_verify_subject = fields.Char(copy=False, groups=PRIVATE, readonly=True, index=True)
    telnyx_verify_sent = fields.Datetime(copy=False, groups=PRIVATE, readonly=True, index=True)
    telnyx_verify_data = fields.Json(copy=False, groups=PRIVATE, readonly=True)
    telnyx_verify_times = fields.Json(copy=False, groups=PRIVATE, readonly=True)

    @api.model_create_multi
    def create(self, vals_list):
        if (any(FIELDS.intersection(vals) for vals in vals_list)
                or any('default_' + key in self.env.context for key in FIELDS)):
            raise AccessError(BLOCKED)
        return super().create(vals_list)

    def write(self, vals):
        if FIELDS.intersection(vals) and self.env.context.get('document_verification') is not INTERNAL:
            raise AccessError(BLOCKED)
        result = super().write(vals)
        if vals.get('status') in CALL_END_STATUSES:
            self.sudo().filtered('telnyx_verify_hash')._end_verification()
        return result

    def _end_verification(self):
        if self:
            self.with_context(document_verification=INTERNAL).write({
                'telnyx_verify_hash': False, 'telnyx_verify_data': False})

    def _set_verification(self, data, **changes):
        self.with_context(document_verification=INTERNAL).write({'telnyx_verify_data': dict(data, **changes)})

    def _subject(self, phone):
        return tools.hmac(self.sudo().env, 'connect.telnyx.document.line', phone)

    def _verification_limits(self, phone):
        # Even transactional codes respect a previously recorded STOP.
        self._verification_consent(phone)
        if self.telnyx_verify_hash and self._verification_live():
            raise UserError('Finish or cancel the current check before requesting a new code.')
        now = fields.Datetime.now()
        window = fields.Datetime.to_string(now - timedelta(hours=1))
        recent = self.sudo().search([
            ('telnyx_verify_sent', '>=', window), '|',
            ('called_user', '=', self.called_user.id), ('telnyx_verify_subject', '=', self._subject(phone)),
        ], limit=20)
        caller_times, employee_count = [], 0
        for row in recent:
            times = [stamp for stamp in row.telnyx_verify_times or [] if stamp >= window]
            if row.called_user == self.called_user:
                employee_count += len(times)
            if row.telnyx_verify_subject == self._subject(phone):
                caller_times.extend(times)
        if (len(recent) >= 20 or employee_count >= 12 or len(caller_times) >= 3
                or caller_times and max(caller_times) > fields.Datetime.to_string(now - timedelta(minutes=1))):
            raise UserError('The verification limit was reached. Wait before requesting another code.')

    def _verification_consent(self, phone):
        consent = self.env['connect.telnyx.sms.consent'].sudo()
        profiles = group_rows(consent,
            [('recipient', '=', phone), ('blocked', '=', True)], ['profile_sid'])
        if any(consent._latest(phone, profile).blocked for profile, in profiles):
            raise UserError('This caller opted out of messages. Do not send a verification code.')

    def _reserve_verification(self, token, phone, data):
        # Different calls (and even employees) can share a caller's limit.
        # Take a write conflict on the installation *after* the profile GET.
        # Under repeatable read the losing request must re-evaluate all limits
        # before it can enqueue a billable request. A row lock alone cannot do this.
        settings = self.env['connect.settings'].sudo().search([], limit=1)
        settings.flush_recordset(['write_date'])
        self.env.cr.execute(
            'UPDATE connect_settings SET write_date = write_date WHERE id = %s', [settings.id],
            log_exceptions=False)
        if self.env.cr.rowcount != 1:
            raise UserError(SETUP)
        self._verification_limits(phone)
        now = fields.Datetime.now()
        hour = fields.Datetime.to_string(now - timedelta(hours=1))
        times = [stamp for stamp in self.telnyx_verify_times or [] if stamp >= hour]
        self.with_context(document_verification=INTERNAL).write({
            'telnyx_verify_hash': token, 'telnyx_verify_subject': self._subject(phone), 'telnyx_verify_sent': now,
            'telnyx_verify_times': times + [fields.Datetime.to_string(now)],
            'telnyx_verify_data': dict(data, until=fields.Datetime.to_string(now + timedelta(seconds=DURATION))),
        })
        registry, uid, leg_id, company = self.env.registry, data['uid'], self.id, data['company']

        @self.env.cr.postcommit.add
        def issue():
            try:
                with registry.cursor() as cr:
                    env = api.Environment(cr, uid, {'allowed_company_ids': [company]})
                    env['connect.channel'].sudo().browse(leg_id)._send_verification(token)
            except Exception:
                _logger.warning('Unable to confirm verification delivery on channel %d', leg_id)

    def _verification_live(self):
        return bool(self and self.telnyx_verify_hash and self.telnyx_verify_data
                    and self.telnyx_verify_data['until'] > fields.Datetime.to_string(fields.Datetime.now())
                    and self.status == 'in-progress' and self.parent_channel.status == 'in-progress')

    def _current_verification(self, data):
        if not self._verification_live():
            raise AccessError(BLOCKED)
        user = self.env['connect.user'].with_user(data['uid']).with_context(
            {}, allowed_company_ids=[data['company']])
        leg, phone, profile, doc = user._document_scope(data['partner'], data['key'], data['record'])
        if (leg != self or self.call.id != data['call'] or doc['model'] != data['model']
                or profile != data['profile'] or self._subject(phone) != self.telnyx_verify_subject
                or data.get('channel', 'sms') not in self.env['connect.settings']._verification_channels()
                or data['binding'] != self.env['connect.settings']._telnyx_installation_key()):
            raise AccessError(BLOCKED)
        return phone

    def _send_verification(self, token):
        self._consult_lock()
        data = self.telnyx_verify_data
        if not data or data['stage'] != 'queued' or self.telnyx_verify_hash != token:
            return
        try:
            phone = self._current_verification(data)
            self._verification_consent(phone)
            channel = data.get('channel', 'sms')
            result = self.env['connect.settings'].sudo()._telnyx_api_request(
                'POST', DELIVERY[channel], payload={
                    'phone_number': phone, 'verify_profile_id': data['profile'], 'timeout_secs': DURATION,
                }, timeout=9)
            sid = checked_delivery(result, data['profile'], phone, channel)
        except UserError:
            sid = False
        if not sid:
            self._end_verification()
            return
        self._set_verification(data, stage='sent', verification=sid)

    @api.model
    def _find_verification(self, value):
        token = reference_hash(self.sudo().env, value)
        if token:
            leg = self.sudo().search([('telnyx_verify_hash', '=', token)], limit=2)
            if len(leg) == 1:
                leg._consult_lock()
                if leg.telnyx_verify_hash == token and leg._verification_live():
                    return leg
        return self.browse()

    @api.model
    def _approve_verification(self, reference, code):
        """Public form. Never return the call, document, operator or provider error."""
        leg = self._find_verification(reference)
        data = leg.telnyx_verify_data if leg else {}
        if (not data or data['stage'] != 'sent' or data['tries'] >= 3
                or not isinstance(code, str) or not code.isascii() or not code.isdigit()
                or len(code) != data['digits']):
            return False
        try:
            phone = leg._current_verification(data)
            response = leg.env['connect.settings'].sudo()._telnyx_api_request(
                'POST', 'verifications/%s/actions/verify' % data['verification'],
                payload={'code': code}, timeout=7)
        except UserError:
            leg._end_verification()
            return False
        result = response.get('data') if not has_errors(response) else None
        if not isinstance(result, dict) or result.get('phone_number') != phone:
            leg._end_verification()
            return False
        if result.get('response_code') == 'accepted' and leg._verification_live():
            until = fields.Datetime.to_string(fields.Datetime.now() + timedelta(seconds=60))
            leg._set_verification(data, stage='accepted', verification=False, until=min(data['until'], until))
            return True
        if result.get('response_code') == 'rejected' and data['tries'] < 2:
            leg._set_verification(data, tries=data['tries'] + 1)
        else:
            leg._end_verification()
        return False

    @api.model
    def _expire_document_checks(self):
        current = fields.Datetime.now()
        closed = self.sudo().search([('telnyx_verify_hash', '!=', False)], limit=1000)
        closed.filtered(lambda row: not row._verification_live())._end_verification()
        old = self.sudo().search([('telnyx_verify_sent', '<', current - timedelta(hours=1))], limit=1000)
        if old:
            old.with_context(document_verification=INTERNAL).write({
                'telnyx_verify_sent': False, 'telnyx_verify_subject': False, 'telnyx_verify_times': False,
                'telnyx_verify_hash': False, 'telnyx_verify_data': False})
