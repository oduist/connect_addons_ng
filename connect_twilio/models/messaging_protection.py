"""Reviewed account controls and private US carrier reports."""

import re
import time
from urllib.parse import urlsplit

import requests
from odoo import fields, models
from odoo.exceptions import AccessError, UserError, ValidationError
from twilio.base.exceptions import TwilioRestException

from .catalog import ADMIN, check_review, review_values
from .messaging_consent import CONSENT
from .twilio_api import (
    JsonPayload, account_sid, messaging_client, paid_request, request, require_admin,
    require_us1, revision, valid_sid,
)
from .whatsapp import is_phone

FEATURES = [('geo', 'SMS Geo Permissions'), ('inherit', 'Inherit SMS Geo Permissions'),
            ('pump', 'SMS Pumping Protection'), ('safe', 'Global Safe List'), ('report', 'US deactivations')]
LEVELS = [('low', 'Low'), ('medium', 'Medium'), ('high', 'High')]
INTENTS = ('otp', 'notifications', 'fraud', 'security', 'customercare', 'delivery', 'education', 'events',
           'polling', 'announcement', 'marketing', 'ai_classification')
BUCKETS = ('low', 'medium', 'high', 'disabled')
PROTECTION = 'twilio_protection'
REPORT_LIMIT = 32 * 1024 * 1024


def read_report(url):
    """Only the temporary Twilio S3 object, no Twilio auth or implicit redirects."""
    try:
        parts = urlsplit(url or '')
        if (parts.scheme != 'https' or parts.fragment or not parts.path or not parts.query
                or not re.fullmatch(r'[a-z0-9-]*twilio[a-z0-9-]*deactivations?\.s3(?:[.-][a-z0-9-]+)?\.amazonaws\.com',
                                    parts.netloc)):
            raise ValueError()
        data = bytearray()
        deadline = time.monotonic() + 30
        with requests.Session() as session:
            session.trust_env = False
            with session.get(url, timeout=(5, 12), stream=True, allow_redirects=False) as response:
                if response.status_code != 200:
                    raise ValueError()
                for part in response.iter_content(chunk_size=65536):
                    if len(data) + len(part) > REPORT_LIMIT or time.monotonic() > deadline:
                        raise ValueError()
                    data.extend(part)
        return data.decode('utf-8-sig')
    except (ValueError, TypeError, requests.RequestException):
        raise UserError('Cannot read the complete Twilio deactivation report. Check the date and retry.') from None


def matching_numbers(report, known):
    matched = set()
    for line in report.splitlines():
        value = line.strip()
        if not value:
            continue
        if not re.fullmatch(r'(?:\+?1)?[0-9]{10}', value):
            raise UserError('Unexpected deactivation file format. No recipients were changed.')
        number = '+1' + value[-10:]
        if number in known:
            matched.add(number)
    return sorted(matched)


def countries(codes):
    if (not isinstance(codes, (list, tuple))
            or any(not isinstance(c, str) or not re.fullmatch('[A-Z]{2}', c) for c in codes)):
        raise ValidationError('Use two-letter country codes separated by commas.')
    return sorted(codes)


def pump_policy(mode, level, intent, overrides):
    if mode == 'disabled':
        return {'protection_mode': mode}
    if (mode != 'sms-pumping-protection' or level not in dict(LEVELS) or intent not in INTENTS
            or not isinstance(overrides, dict) or set(overrides) != set(BUCKETS)):
        raise ValidationError('Check SMS Pumping Protection mode, level, intent and override lists.')
    groups = {k: countries(overrides[k]) for k in BUCKETS}
    assigned = [c for codes in groups.values() for c in codes]
    if len(set(assigned)) != len(assigned):
        raise ValidationError('Assign each country to only one protection level.')
    return {'protection_mode': mode, 'default_protection_level': level, 'message_intent': intent,
            'country_specific_protection_level': groups}


def read_pump(row):
    return pump_policy(row.protection_mode, row.default_protection_level, row.message_intent,
                       row.country_specific_protection_level)


def describe_pump(policy):
    if policy['protection_mode'] == 'disabled':
        return 'Disabled for all destinations'
    details = ['%s default, intent %s' % (policy['default_protection_level'], policy['message_intent'])]
    for level, codes in policy['country_specific_protection_level'].items():
        if codes:
            details.append('%s for %s' % (level, ', '.join(codes)))
    return ' · '.join(details)


def geo_rows(response, country, *, updated=False):
    rows = response.permissions
    result = {}
    if not isinstance(rows, list) or not rows or len(rows) > 300:
        raise UserError('Unexpected country list. Check the account in Twilio.')
    for row in rows:
        code = row.get('country_code') if isinstance(row, dict) else None
        if (not isinstance(code, str) or not re.fullmatch('[A-Z]{2}', code) or code in result
                or country and country != code or row.get('type') != 'country'
                or type(row.get('enabled')) is not bool
                or updated and (type(row.get('error_code')) is not int or row['error_code']
                                or row.get('error_messages'))):
            raise UserError('Twilio did not confirm the requested country permission. Check the remote state.')
        result[code] = (row['enabled'], bool(row.get('message')))
    return result


def safe_entry(resource, phone):
    try:
        row = resource.fetch(phone_number=phone)
    except TwilioRestException as exc:
        if exc.status == 404:
            return False
        raise
    if row.phone_number != phone or not valid_sid(row.sid, 'GN'):
        raise UserError('The Safe List response did not match the selected address.')
    return row.sid


class MessagingProtection(models.Model):
    _inherit = 'connect.settings'

    twilio_manage_protection = fields.Boolean('Allow changes to Twilio risk controls', groups=ADMIN)
    twilio_protection_kind = fields.Selection(FEATURES, 'Review', default='geo', groups=ADMIN)
    twilio_protection_goal = fields.Selection([('read', 'Check current state'), ('on', 'Enable or add'),
                                               ('off', 'Disable or remove')], 'Messaging protection change', default='read', groups=ADMIN)
    twilio_protection_country = fields.Char('Country (ISO)', size=2, groups=ADMIN)
    twilio_protection_address = fields.Char('Number or prefix', groups=ADMIN)
    twilio_protection_date = fields.Date('Report date (UTC)', groups=ADMIN)
    twilio_pump_level = fields.Selection(LEVELS, 'Default protection', groups=ADMIN)
    twilio_pump_intent = fields.Selection([(v, v.replace('_', ' ').capitalize()) for v in INTENTS],
                                         'Message intent', groups=ADMIN)
    twilio_pump_low = fields.Char('Low', groups=ADMIN)
    twilio_pump_medium = fields.Char('Medium', groups=ADMIN)
    twilio_pump_high = fields.Char('High', groups=ADMIN)
    twilio_pump_disabled = fields.Char('Disabled', groups=ADMIN)
    twilio_protection_preview = fields.Text('Risk control review', groups=ADMIN, readonly=True)
    twilio_protection_revision = fields.Char(groups=ADMIN, readonly=True)
    twilio_protection_checked = fields.Datetime(groups=ADMIN, readonly=True)
    twilio_protection_reviewer = fields.Many2one('res.users', groups=ADMIN, readonly=True)

    def write(self, vals):
        if set(vals).intersection(review_values(self, PROTECTION, False, False)):
            raise AccessError('Use Review to refresh the protection result.')
        if (any(k.startswith(('twilio_protection_', 'twilio_pump_')) for k in vals)
                or {'account_sid', 'twilio_region', 'twilio_edge', 'twilio_manage_protection'} & vals.keys()):
            vals = dict(vals, **review_values(self, PROTECTION, False, False))
        return super().write(vals)

    def _carrier_matches(self, client):
        day = self.twilio_protection_date
        if not day or day >= fields.Datetime.now().date():
            raise ValidationError('Choose a completed UTC day for the US carrier report.')
        result = request('deactivation report', client.messaging.v1.deactivations().fetch_with_http_info, date=day)
        if result.status_code != 307:
            raise UserError('Expected a signed deactivation report from Twilio.')
        report = read_report(result.data.redirect_to)
        self.env[CONSENT].flush_model()
        self.env['connect.message'].flush_model(['account_sid', 'twilio_message_region', 'to_number',
                                                 'message_type', 'direction'])
        self.env.cr.execute("""
            SELECT recipient FROM connect_twilio_messaging_consent
             WHERE account_sid = %s AND region = 'us1' AND recipient LIKE '+1%%'
            UNION
            SELECT to_number FROM connect_message
             WHERE account_sid = %s AND COALESCE(twilio_message_region, 'us1') = 'us1'
               AND direction = 'outgoing' AND message_type IN ('sms','mms','RCS') AND to_number LIKE '+1%%'
        """, (self.account_sid, self.account_sid))
        matched = matching_numbers(report, {v[0] for v in self.env.cr.fetchall()})
        decisions = self.env[CONSENT].search([
            ('account_sid', '=', self.account_sid), ('region', '=', 'us1'), ('recipient', 'in', matched)],
            order='id')
        done = {r.recipient for r in decisions if r.carrier_date and r.carrier_date >= day}
        pending = [number for number in matched if number not in done]
        evidence = [(r.id, r.write_date, r.decision, r.reference, r.carrier_date) for r in decisions]
        return pending, revision(day, matched, evidence)

    def _protection_plan(self, client):
        kind, goal = self.twilio_protection_kind, self.twilio_protection_goal
        if kind == 'report':
            pending, digest = self._carrier_matches(client)
            text = '%s · %d known US recipients to block in Odoo. Review scheduled messages separately.' % (
                self.twilio_protection_date, len(pending))
            return text, digest, pending
        api = client.accounts.v1
        if goal not in ('read', 'on', 'off'):
            raise ValidationError('Choose a risk control action.')
        enabled, change = goal == 'on', goal != 'read'
        if kind == 'geo':
            code = (self.twilio_protection_country or '').strip().upper()
            if code:
                countries([code])
            elif change:
                raise ValidationError('Select one country to change.')
            kwargs = {'country_code': code} if code else {}
            rows = geo_rows(request('country permissions', api.messaging_geopermissions.fetch, **kwargs), code)
            text = '\n'.join('%s · %s%s' % (k, 'enabled' if v[0] else 'disabled',
                                            ' · check Twilio risk warning' if v[1] else '')
                             for k, v in sorted(rows.items()))
            desired = None
            if change and rows[code][0] != enabled:
                desired = {'country_code': code, 'type': 'country', 'enabled': enabled}
                text += '\nApply to %s only. %s' % (code, 'Allow messages and associated charges.' if enabled
                                                     else 'Block messaging to this country.')
            return text, rows, desired
        if kind == 'inherit':
            current = request('Geo Permissions inheritance', api.messaging_geopermissions_inheritance().fetch).inheritance
            if type(current) is not bool:
                raise UserError('Twilio did not return the inheritance status for this account.')
            text = 'Currently ' + ('inheriting parent settings.' if current else 'using independent permissions.')
            desired = None
            if change and current != enabled:
                desired = {'inheritance': enabled}
                text += '\n' + ('Use parent permissions for all destinations.' if enabled
                                else 'Stop inheriting parent settings. Review all country permissions.')
            return text, current, desired
        if kind == 'pump':
            policy = read_pump(request('SMS Pumping Protection', api.messaging_sms_pumping_protection.fetch))
            text = 'Current policy · ' + describe_pump(policy)
            if not change:
                return text, policy, None
            overrides = {k: [c.strip().upper() for c in (self['twilio_pump_' + k] or '').split(',') if c.strip()]
                         for k in BUCKETS}
            desired = pump_policy('sms-pumping-protection' if enabled else 'disabled',
                                  self.twilio_pump_level, self.twilio_pump_intent, overrides)
            if desired != policy:
                text += '\nReplace the entire policy, including all country overrides.\n' + describe_pump(desired)
            return text, policy, desired if desired != policy else None
        if kind == 'safe':
            phone = (self.twilio_protection_address or '').strip()
            if not is_phone(phone) and not re.fullmatch(r'\+[1-9][0-9]{5,11}xxx', phone):
                raise ValidationError('Enter an international phone number or a 1k prefix ending in xxx.')
            sid = request('Global Safe List lookup', safe_entry, resource=api.safelist, phone=phone)
            text = '%s · %s' % (phone, 'on the Global Safe List' if sid else 'absent from the Global Safe List')
            desired = None
            if change and bool(sid) != enabled:
                desired = {'phone_number': phone}
                text += '\n' + ('Bypass Twilio fraud checks across products until removed.' if enabled
                                else 'Restore Twilio fraud checks.')
                if phone.endswith('xxx'):
                    text += ' This affects up to 1,000 phone numbers.'
            return text, (phone, sid), desired
        raise ValidationError('Choose a risk control or report.')

    def _compare_protection(self):
        require_admin(self)
        self.ensure_one()
        require_us1(self.env, 'Messaging protection')
        client = messaging_client(self)
        text, current, desired = self._protection_plan(client)
        digest = revision(account_sid(self.env), self.twilio_region, self.twilio_edge, self.twilio_protection_kind,
                          self.twilio_protection_goal, current, desired)
        return client, text, digest, desired

    def action_twilio_review_protection(self):
        _, text, digest, desired = self._compare_protection()
        super().write(review_values(self, PROTECTION, digest if desired else False, text))
        return True

    def _update_protection(self, api, desired):
        kind = self.twilio_protection_kind
        if kind == 'geo':
            row = request('country permission', api.messaging_geopermissions.update, permissions=[desired])
            code = desired['country_code']
            confirmed = geo_rows(row, code, updated=True)[code][0] == desired['enabled']
        elif kind == 'inherit':
            row = request('inheritance', api.messaging_geopermissions_inheritance().update,
                          update_messaging_geopermissions_inheritance_request=JsonPayload(desired))
            confirmed = row.inheritance is desired['inheritance']
        elif kind == 'pump':
            row = request('SMS Pumping Protection', api.messaging_sms_pumping_protection.update, **desired)
            confirmed = read_pump(row) == desired
        elif self.twilio_protection_goal == 'on':
            row = request('Global Safe List addition', api.safelist.create, **desired)
            confirmed = row.phone_number == desired['phone_number'] and valid_sid(row.sid, 'GN')
        else:
            confirmed = request('Global Safe List removal', api.safelist.delete, **desired)
        if not confirmed:
            raise UserError('Twilio did not confirm the requested change. Recheck the remote state.')
        return {'confirmed': True}

    def action_twilio_apply_protection(self):
        check_review(self, PROTECTION)
        local = self.twilio_protection_kind == 'report'
        if not local and not self.twilio_manage_protection:
            raise UserError('Enable changes to risk controls after reviewing the impact.')
        client, text, digest, desired = self._compare_protection()
        if not desired or digest != self.twilio_protection_revision:
            raise UserError('The report or risk control changed. Preview it again.')
        if local:
            self.env[CONSENT]._deactivate(self.account_sid, self.twilio_protection_date, desired)
            result = 'Applied in Odoo. No changes were made to Twilio.'
        else:
            paid_request(self.env, 'MessagingProtection', (self.id, digest), desired,
                         lambda: self._update_protection(client.accounts.v1, desired))
            result = 'Twilio confirmed the change. Review the current state before further changes.'
        super().write(review_values(self, PROTECTION, False, result + '\n' + text))
        return True
