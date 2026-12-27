"""Read and review US applications without copying remote business profiles."""

import re

from odoo import fields, models
from odoo.exceptions import AccessError, UserError, ValidationError

from .catalog import ADMIN, check_review, review_values
from .message_api import utc_naive
from .messaging_service import verify
from .registration_inputs import ACTIONS, BRAND_ACTIONS, SERVICE_ACTIONS, clean, identifier
from .twilio_api import (
    account_sid, messaging_client, paid_request, read_pages, rejection, request, require_admin,
    require_us1, revision, valid_sid,
)

PREFIX = 'twilio_registration'
ACCOUNT_FIELDS = {'account_sid', 'twilio_region'}
SUBMIT = {'new_brand', 'retry_brand', 'otp', 'new_vetting', 'new_campaign', 'edit_campaign', 'external',
          'drop_campaign', 'new_verification', 'edit_verification', 'drop_verification'}
UNCONFIRMED = 'Submission unconfirmed. Check Twilio before authorizing any further submission.'


def token(value, label='identifier'):
    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,80}', value):
        raise ValidationError('Check the %s returned by Twilio.' % label)
    return value


def reasons(row):
    """Keep short plain-text review guidance, never raw errors, URLs or evidence."""
    items = []
    for key in ('errors', 'rejection_reasons'):
        entries = getattr(row, key, None)
        if isinstance(entries, list):
            items.extend(entries[:8])
    if not items:
        items = [{'error_code': getattr(row, 'error_code', None),
                  'message': getattr(row, 'failure_reason', None) or getattr(row, 'rejection_reason', None)}]
    result = []
    for item in items:
        if not isinstance(item, dict):
            continue
        code = str(item.get('error_code') or item.get('code') or item.get('errorCode') or '')
        code = code if re.fullmatch('[0-9]{1,8}', code) else ''
        message = (item.get('message') or item.get('error_message') or item.get('description')
                   or item.get('reason') or item.get('rejection_reason'))
        message = ' '.join(message.split())[:300] if isinstance(message, str) else ''
        message = re.sub(r'https?://\S+|\S+@\S+|[A-Za-z0-9_-]{28,}|\+?\d{7,}', '[hidden]', message)
        if code or message:
            result.append(' '.join(v for v in (code, message) if v))
    return ' · '.join(result)


def live_summary(row, key, state):
    status = token(getattr(row, state, None), 'application status')
    return ' · '.join(v for v in (key, status, reasons(row)) if v)


def check_usecases(rows, field):
    if not isinstance(rows, list) or not rows or len(rows) > 250:
        raise UserError('No eligible use cases were returned.')
    values = {}
    for item in rows:
        code = token(item.get(field) if isinstance(item, dict) else None, 'use case')
        if code in values:
            raise UserError('Duplicate use case in the response.')
        values[code] = clean(item.get('name') or item.get('description') or code, 'Use case', 2048)
    return values


def vetting_sid(sid):
    if not isinstance(sid, str) or not re.fullmatch('VT[A-Za-z0-9]{1,64}', sid):
        raise ValidationError('Enter the Twilio brand vetting identifier starting with VT.')
    return sid


class Registration:
    """One bounded read plan and at most one explicit mutation."""

    def __init__(self, settings):
        require_admin(settings)
        settings.ensure_one()
        require_us1(settings.env, 'US messaging registrations')
        self.settings = settings
        self.account = account_sid(settings.env)
        self.client = messaging_client(settings)
        self.api = self.client.messaging.v1
        self.op = settings.twilio_reg_operation
        if self.op not in dict(ACTIONS):
            raise ValidationError('Choose a registration operation.')
        self.brand = identifier(settings.twilio_reg_brand, 'BN') if self.op in BRAND_ACTIONS else None
        self.service = None
        self.remote = []
        self.data = {}
        self.lines = [dict(ACTIONS)[self.op] + ' · ' + self.account]
        if self.op in SERVICE_ACTIONS:
            service = settings.twilio_reg_service
            if not service:
                raise ValidationError('Select a linked US1 Messaging Service.')
            service._check_service()
            service._remote(self.client)
            self.service = service.sid
            self.lines.append('Messaging Service ' + self.service)
        if self.op in SUBMIT:
            if settings.twilio_registration_pending:
                raise UserError(UNCONFIRMED)
            self.lines.append('Review applicable registration, vetting, messaging and recurring carrier fees.')
            if self.op.startswith('drop_'):
                self.lines.append('Deletion can interrupt delivery. This does not release a phone number.')
            if self.op == 'otp':
                self.lines.append('Twilio will text the registered mobile phone. No code is stored here.')

    def build(self):
        if self.op in ('brands', 'brand', 'new_brand', 'retry_brand', 'otp'):
            self._brand_plan()
        elif self.op in ('vetting', 'vettings', 'new_vetting'):
            self._vetting_plan()
        elif self.op in SERVICE_ACTIONS or self.op == 'purposes':
            self._campaign_plan()
        else:
            self._verification_plan()
        if self.op not in SUBMIT:
            if len(self.lines) == (2 if self.service else 1):
                self.lines.append('No matching registrations.')
            return '\n'.join(self.lines), None
        self.lines.append('Review the form values above. Submit once, then check status in Twilio.')
        digest = revision(self.account, self.settings.twilio_edge, self.op, self.brand, self.service,
                          self.remote, self.data, self.lines, self.settings.twilio_reg_cost)
        return '\n'.join(self.lines), digest

    def _seen(self, row, summary):
        self.remote.append((summary, getattr(row, 'date_updated', None)))
        self.lines.append(summary)

    def _brand_row(self, row, sid=None):
        verify(row, self.account, 'BN', sid)
        return live_summary(row, row.sid, 'status')

    def _read_brand(self):
        row = request('brand status', self.api.brand_registrations(self.brand).fetch)
        self._seen(row, self._brand_row(row, self.brand))
        return row

    def _brand_plan(self):
        cfg = self.settings
        if self.op in ('brands', 'new_brand'):
            rows = read_pages(self.api.brand_registrations, 'brand registrations')
            for row in rows:
                summary = self._brand_row(row)
                if self.op == 'brands':
                    self.lines.append(summary)
                elif (row.customer_profile_bundle_sid, row.a2p_profile_bundle_sid) == (
                        cfg.twilio_reg_customer, cfg.twilio_reg_profile):
                    raise UserError('This profile pair is already registered. Review the existing brand.')
            if self.op == 'new_brand':
                if not cfg.twilio_reg_brand_type:
                    raise ValidationError('Choose a brand type.')
                self.data = {'customer_profile_bundle_sid': identifier(cfg.twilio_reg_customer, 'BU'),
                             'a2p_profile_bundle_sid': identifier(cfg.twilio_reg_profile, 'BU'),
                             'brand_type': cfg.twilio_reg_brand_type, 'mock': cfg.twilio_reg_mock,
                             'skip_automatic_sec_vet': cfg.twilio_reg_skip_vetting}
                self.lines.append('Mock brand' if cfg.twilio_reg_mock else 'Live brand registration')
            return
        row = self._read_brand()
        if self.op == 'retry_brand' and row.status != 'FAILED':
            raise UserError('Only a failed brand may be resubmitted. Correct the linked profiles first.')
        if self.op == 'otp' and row.brand_type != 'SOLE_PROPRIETOR':
            raise UserError('SMS verification is for a sole proprietor brand.')

    def _vetting_row(self, row, sid=None):
        if row.account_sid != self.account or row.brand_sid != self.brand or sid and row.brand_vetting_sid != sid:
            raise UserError('The vetting result belongs to a different registration.')
        return live_summary(row, vetting_sid(row.brand_vetting_sid), 'vetting_status')

    def _vetting_plan(self):
        cfg = self.settings
        self._read_brand()
        resource = self.api.brand_registrations(self.brand).brand_vettings
        if self.op == 'vetting':
            key = vetting_sid(cfg.twilio_reg_vetting)
            row = request('brand vetting', resource(key).fetch)
            self._seen(row, self._vetting_row(row, key))
            return
        filters = {'vetting_provider': cfg.twilio_reg_vetter} if cfg.twilio_reg_vetter else {}
        # Unlike the other three lists, BrandVetting only declares
        # VettingProvider. Do not send undocumented page parameters.
        page = request('brand vettings', resource.page, **filters)
        rows = list(page)
        if page.next_page_url or len(rows) > 1000:
            raise UserError('Incomplete vetting results. Narrow the provider filter before continuing.')
        if not rows:
            self.lines.append('No vettings returned.')
        for row in rows:
            self._seen(row, self._vetting_row(row))
            if self.op == 'new_vetting' and row.vetting_status in ('PENDING', 'IN_PROGRESS'):
                raise UserError('A vetting is pending. Check its result first.')
        if self.op == 'new_vetting':
            if not filters:
                raise ValidationError('Select a vetting provider.')
            self.data = filters
            if cfg.twilio_reg_token or cfg.twilio_reg_vetter == 'campaign-verify':
                self.data['vetting_id'] = clean(cfg.twilio_reg_token, 'Vetting ID', 4096)

    def _campaign_row(self, row, sid=None):
        verify(row, self.account, 'QE', sid)
        if (row.messaging_service_sid != self.service
                or self.brand and row.brand_registration_sid != self.brand):
            raise UserError('The campaign is not associated with the selected service and brand.')
        return live_summary(row, row.sid, 'campaign_status')

    def _campaign_plan(self):
        cfg = self.settings
        if self.op == 'purposes':
            row = request('Messaging Service use cases', self.api.usecases.fetch)
            uses = check_usecases(row.usecases, 'usecase')
            self.lines += [code + ' · ' + name for code, name in uses.items()]
            return
        service = self.api.services(self.service)
        if self.op in ('uses', 'new_campaign'):
            brand = self._read_brand()
            if self.op == 'new_campaign' and brand.status != 'APPROVED':
                raise UserError('Register a campaign only after brand approval.')
            row = request('eligible campaigns', service.us_app_to_person_usecases.fetch,
                          brand_registration_sid=self.brand)
            uses = check_usecases(row.us_app_to_person_usecases, 'code')
            if self.op == 'uses':
                self.lines += [code + ' · ' + name for code, name in uses.items()]
                return
            if cfg.twilio_reg_use not in uses:
                raise ValidationError('Select one of the eligible use cases for this brand and service.')
        if self.op in ('campaigns', 'new_campaign', 'external'):
            rows = read_pages(service.us_app_to_person, 'service campaigns')
            if self.op == 'campaigns':
                self.lines += [self._campaign_row(row) for row in rows]
            elif rows:
                raise UserError('Review the existing campaign on this service before registering another.')
            elif self.op == 'external':
                value = token(cfg.twilio_reg_external, 'external campaign ID')
                self.data = {'messaging_service_sid': self.service, 'campaign_id': value,
                             'cnp_migration': cfg.twilio_reg_migrate}
                if cfg.twilio_reg_migrate:
                    self.lines.append('Request a connectivity partner migration.')
            else:
                self.data = cfg._registration_campaign(new=True)
            return
        key = identifier(cfg.twilio_reg_campaign, 'QE')
        row = request('campaign status', service.us_app_to_person(key).fetch)
        self._seen(row, self._campaign_row(row, key))
        if self.op == 'edit_campaign':
            if row.campaign_status != 'FAILED' or row.is_externally_registered:
                raise UserError('Select a failed Twilio-managed campaign for correction.')
            self.data = cfg._registration_campaign(new=False)
        elif self.op == 'drop_campaign':
            cfg.twilio_reg_service._check_pending_messages()

    def _verification_row(self, row, sid=None, phone=None):
        verify(row, self.account, 'HH', sid)
        if not valid_sid(row.tollfree_phone_number_sid, 'PN') or phone and row.tollfree_phone_number_sid != phone:
            raise UserError('The toll-free verification belongs to another number.')
        summary = live_summary(row, row.sid, 'status') + ' · ' + row.tollfree_phone_number_sid
        if row.edit_allowed is True:
            summary += ' · editable'
        if row.edit_expiration:
            summary += ' until ' + str(row.edit_expiration)
        return summary

    def _verification_plan(self):
        cfg = self.settings
        if self.op in ('verifications', 'new_verification'):
            filters = {'include_sub_accounts': False}
            phone = None
            if cfg.twilio_reg_number or self.op == 'new_verification':
                phone = filters['tollfree_phone_number_sid'] = cfg._registration_phone()
            if self.op == 'new_verification':
                row = request('number ownership', self.client.incoming_phone_numbers(phone).fetch)
                verify(row, self.account, 'PN', phone)
                if (cfg.twilio_reg_number.phone_number != row.phone_number
                        or not re.fullmatch(r'\+18(?:00|33|44|55|66|77|88)[0-9]{7}', row.phone_number or '')):
                    raise ValidationError('Select a matching North American toll-free number.')
            else:
                if cfg.twilio_reg_reference:
                    filters['external_reference_id'] = clean(cfg.twilio_reg_reference, 'Reference ID', 128)
                if cfg.twilio_reg_filter:
                    filters['status'] = cfg.twilio_reg_filter
                if cfg.twilio_reg_trust:
                    filters['trust_product_sid'] = identifier(cfg.twilio_reg_trust, 'BU')
            rows = read_pages(self.api.tollfree_verifications, 'toll-free verifications', **filters)
            for row in rows:
                self.lines.append(self._verification_row(row, phone=phone))
            if self.op == 'new_verification':
                if rows:
                    raise UserError('This number has an application. Check the existing verification.')
                self.data = cfg._registration_tollfree(new=True)
            return
        key = identifier(cfg.twilio_reg_verification, 'HH')
        row = request('toll-free verification', self.api.tollfree_verifications(key).fetch)
        self._seen(row, self._verification_row(row, key))
        if self.op == 'edit_verification':
            if (row.status != 'TWILIO_REJECTED' or row.edit_allowed is not True
                    or row.edit_expiration and utc_naive(row.edit_expiration) <= fields.Datetime.now()):
                raise UserError('This verification cannot be edited or its correction window expired.')
            self.data = cfg._registration_tollfree(new=False)
            self.remote.append(row.tollfree_phone_number_sid)

    def submit(self):
        try:
            result = self._submit()
        except (UserError, KeyError, TypeError, AttributeError, ValueError) as exc:
            if rejection(exc):
                # Nothing was submitted. Keep the long shared draft for a correction.
                raise UserError('Twilio rejected the submission (%s). Nothing was changed. '
                                'Correct the draft and review it again.' % rejection(exc)) from None
            return {'pending': True, 'result': UNCONFIRMED}
        return {'pending': False, 'result': result}

    def _submit(self):
        cfg, api = self.settings, self.api
        if self.op == 'new_brand':
            row = request('brand registration', api.brand_registrations.create, **self.data)
            if (row.customer_profile_bundle_sid != self.data['customer_profile_bundle_sid']
                    or row.a2p_profile_bundle_sid != self.data['a2p_profile_bundle_sid']):
                raise UserError(UNCONFIRMED)
            return self._brand_row(row)
        if self.op == 'retry_brand':
            row = request('brand resubmission', api.brand_registrations(self.brand).update)
            return self._brand_row(row, self.brand)
        if self.op == 'otp':
            row = request('brand OTP', api.brand_registrations(self.brand).brand_registration_otps.create)
            if row.account_sid != self.account or row.brand_registration_sid != self.brand:
                raise UserError(UNCONFIRMED)
            return self.brand + ' · OTP requested'
        if self.op == 'new_vetting':
            row = request('brand vetting', api.brand_registrations(self.brand).brand_vettings.create, **self.data)
            if row.vetting_provider != self.data['vetting_provider']:
                raise UserError(UNCONFIRMED)
            return self._vetting_row(row)
        if self.op == 'external':
            row = request('external campaign', api.external_campaign.create, **self.data)
            verify(row, self.account, 'QE')
            if row.messaging_service_sid != self.service or row.campaign_id != self.data['campaign_id']:
                raise UserError(UNCONFIRMED)
            return row.sid + ' · check carrier approval'
        if self.op in ('new_campaign', 'edit_campaign', 'drop_campaign'):
            resource = api.services(self.service).us_app_to_person
            if self.op == 'new_campaign':
                return self._campaign_row(request('campaign registration', resource.create, **self.data))
            key = cfg.twilio_reg_campaign
            if self.op == 'edit_campaign':
                return self._campaign_row(request('campaign correction', resource(key).update, **self.data), key)
            if request('campaign deletion', resource(key).delete):
                return key + ' · deleted'
        if self.op == 'new_verification':
            row = request('toll-free submission', api.tollfree_verifications.create, **self.data)
            return self._verification_row(row, phone=self.data['tollfree_phone_number_sid'])
        if self.op in ('edit_verification', 'drop_verification'):
            key = cfg.twilio_reg_verification
            if self.op == 'edit_verification':
                row = request('toll-free correction', api.tollfree_verifications(key).update, **self.data)
                return self._verification_row(row, key, self.remote[-1])
            if request('toll-free verification deletion', api.tollfree_verifications(key).delete):
                return key + ' · deleted'
        raise UserError(UNCONFIRMED)


class RegistrationSettings(models.Model):
    _inherit = 'connect.settings'

    twilio_manage_registration = fields.Boolean('Allow submissions, SMS verification and deletion', groups=ADMIN)
    twilio_reg_cost = fields.Char('Fee and impact review', groups=ADMIN,
        help='Record the applicable fees and business impact or the reference to your approval.')
    twilio_registration_pending = fields.Boolean('Check last submission', groups=ADMIN, readonly=True)
    twilio_registration_receipt = fields.Text('Last submission', groups=ADMIN, readonly=True)
    twilio_registration_preview = fields.Text('Registration review', groups=ADMIN, readonly=True)
    twilio_registration_revision = fields.Char(groups=ADMIN, readonly=True)
    twilio_registration_checked = fields.Datetime(groups=ADMIN, readonly=True)
    twilio_registration_reviewer = fields.Many2one('res.users', groups=ADMIN, readonly=True)

    def _clear_registration(self):
        return {key: False for key in self._fields if key.startswith('twilio_reg_') and key != 'twilio_reg_operation'}

    def write(self, vals):
        if any(k.startswith('twilio_registration_') for k in vals):
            raise AccessError('Use the registration review actions.')
        if 'twilio_reg_operation' in vals and any(
                rec.twilio_reg_operation != vals['twilio_reg_operation'] for rec in self):
            vals = dict(vals)
            vals.setdefault('twilio_reg_token', False)
            vals.setdefault('twilio_reg_cost', False)
        if any(k in vals and any(row[k] != vals[k] for row in self) for k in ACCOUNT_FIELDS):
            vals = dict(vals, **self._clear_registration(), twilio_manage_registration=False,
                        twilio_registration_receipt=False, twilio_registration_pending=False)
        if (any(k.startswith('twilio_reg_') for k in vals)
                or {'twilio_manage_registration', 'twilio_edge'}.intersection(vals)):
            vals = dict(vals, **review_values(self, PREFIX, False, False))
        return super().write(vals)

    def action_twilio_read_registration(self):
        plan = Registration(self)
        if plan.op in SUBMIT:
            clean(self.twilio_reg_cost, 'Fee and impact review', 256)
        report, digest = plan.build()
        super().write(review_values(self, PREFIX, digest, report))
        return True

    def action_twilio_submit_registration(self):
        check_review(self, PREFIX)
        if not self.twilio_manage_registration:
            raise UserError('Enable US messaging submissions and review the application again.')
        plan = Registration(self)
        if plan.op not in SUBMIT:
            raise UserError('Select a submission and review it first.')
        _text, digest = plan.build()
        if digest != self.twilio_registration_revision:
            raise UserError('The application or Twilio status changed. Review it again.')
        result = paid_request(self.env, 'USRegistration', (self.id, digest), plan.data, plan.submit)
        values = self._clear_registration()
        values.update(review_values(self, PREFIX, False, False))
        values.update(twilio_registration_receipt='%s\n%s' % (dict(ACTIONS)[plan.op], result['result']),
                      twilio_registration_pending=result['pending'], twilio_reg_operation='brands')
        super().write(values)
        return True

    def action_twilio_reset_registration(self):
        require_admin(self)
        self.ensure_one()
        values = self._clear_registration()
        values.update(review_values(self, PREFIX, False, False))
        super().write(dict(values, twilio_reg_operation='brands'))
        return True

    def action_twilio_reconcile_registration(self):
        require_admin(self)
        self.ensure_one()
        if not self.twilio_registration_pending:
            raise UserError('There is no unconfirmed application to review.')
        super().write({'twilio_registration_pending': False, 'twilio_manage_registration': False,
                       'twilio_registration_receipt': 'Reviewed in Twilio by %s.' % self.env.user.name,
                       **review_values(self, PREFIX, False, False)})
        return True
