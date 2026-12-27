"""Reviewed account-wide Voice dialing permissions (ADR-110)."""

import json
import re

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError

from .catalog import ADMIN, check_review, review_values
from .twilio_api import (
    account_sid, paid_request, read_pages, region, rejection, reload_form, request, require_admin, require_us1, revision,
    valid_sid,
)

PREFIX = 'twilio_dp_review'
RISK = [('low_risk_numbers_enabled', 'Low risk'), ('high_risk_special_numbers_enabled', 'Special services'),
        ('high_risk_tollfraud_numbers_enabled', 'Toll fraud')]
CHOICES = [('keep', 'Keep current value'), ('on', 'Allow'), ('off', 'Block')]
MATCH = [('on', 'Allowed'), ('off', 'Blocked')]
CONTINENTS = ['AFRICA', 'ASIA', 'EUROPE', 'NORTH_AMERICA', 'OCEANIA', 'SOUTH_AMERICA', 'ANTARCTICA']
PROTECTED = {'twilio_dp_result', 'twilio_dp_pending'}


def country_codes(text):
    codes = [k for k in re.split(r'[\s,]+', (text or '').strip().upper()) if k]
    if not codes or any(not re.fullmatch('[A-Z]{2}', code) for code in codes) or len(set(codes)) != len(codes):
        raise ValidationError('Enter distinct two-letter ISO country codes, separated by spaces or commas.')
    return sorted(codes)


def permission(row, expected=None):
    if (not re.fullmatch('[A-Z]{2}', row.iso_code or '') or expected and row.iso_code != expected
            or any(type(getattr(row, k)) is not bool for k, _ in RISK)
            or not isinstance(row.country_codes, list)
            or not all(isinstance(s, str) and re.fullmatch(r'\+?[0-9]{1,9}', s) for s in row.country_codes)):
        raise UserError('Twilio returned incomplete or mismatched dialing permissions.')
    return dict(iso_code=row.iso_code, country_codes=sorted(row.country_codes),
                **{k: getattr(row, k) for k, _ in RISK})


def risk_text(row):
    return ' · '.join('%s %s' % (label, 'allowed' if row[k] else 'blocked') for k, label in RISK)


def label(row):
    return '%s (%s) · %s' % (row['iso_code'], ', '.join(row['country_codes']), risk_text(row))


def inheritance(api):
    value = request('Voice dialing inheritance', api.settings().fetch).dialing_permissions_inheritance
    if type(value) is not bool:
        raise UserError('Unable to verify inheritance on this account.')
    return value


def countries(api, codes):
    if len(codes) == 1:
        row = permission(request('Voice country', api.countries(codes[0]).fetch), codes[0])
        return {codes[0]: row}
    result = {}
    for entry in read_pages(api.countries, 'Voice countries'):
        if entry.iso_code in codes:
            if entry.iso_code in result:
                raise UserError('Ambiguous Voice country permissions.')
            result[entry.iso_code] = permission(entry)
    if set(result) != set(codes):
        raise ValidationError('Twilio did not list all selected countries. Check the country codes in the directory.')
    return result


class DialingPermissions(models.Model):
    _inherit = 'connect.settings'

    twilio_dp_enabled = fields.Boolean('Allow Voice permission changes', groups=ADMIN)
    twilio_dp_action = fields.Selection([('list', 'Search permissions'), ('countries', 'Review countries'),
                                         ('inherit', 'Subaccount inheritance')],
                                        'Voice permissions', default='list', groups=ADMIN)
    twilio_dp_iso = fields.Char('ISO code', groups=ADMIN)
    twilio_dp_continent = fields.Selection([(k, k.replace('_', ' ').title()) for k in CONTINENTS],
                                           'Continent', groups=ADMIN)
    twilio_dp_dial_code = fields.Char('Dialing code', groups=ADMIN)
    twilio_dp_match_low = fields.Selection(MATCH, 'Filter low-risk numbers', groups=ADMIN)
    twilio_dp_match_special = fields.Selection(MATCH, 'Filter special services', groups=ADMIN)
    twilio_dp_match_fraud = fields.Selection(MATCH, 'Filter high-risk toll fraud', groups=ADMIN)
    twilio_dp_countries = fields.Char('Country codes', groups=ADMIN)
    twilio_dp_low = fields.Selection(CHOICES, 'Low-risk numbers', default='keep', groups=ADMIN)
    twilio_dp_special = fields.Selection(CHOICES, 'High-risk special services', default='keep', groups=ADMIN)
    twilio_dp_fraud = fields.Selection(CHOICES, 'High-risk toll fraud', default='keep', groups=ADMIN)
    twilio_dp_inherit = fields.Selection([('keep', 'Read only'), ('on', 'Inherit from parent'),
                                          ('off', 'Use independent permissions')],
                                         'Voice inheritance', default='keep', groups=ADMIN)
    twilio_dp_authorized = fields.Boolean('I reviewed high-risk charges and the effect on all applications',
                                          groups=ADMIN, copy=False)
    twilio_dp_reference = fields.Char('Permission review reference', groups=ADMIN, copy=False)
    twilio_dp_review_preview = fields.Text('Permission review', groups=ADMIN, readonly=True, copy=False)
    twilio_dp_review_revision = fields.Char(groups=ADMIN, readonly=True, copy=False)
    twilio_dp_review_checked = fields.Datetime(groups=ADMIN, readonly=True, copy=False)
    twilio_dp_review_reviewer = fields.Many2one('res.users', groups=ADMIN, readonly=True, copy=False)
    twilio_dp_result = fields.Text('Last permission change', groups=ADMIN, readonly=True, copy=False)
    twilio_dp_pending = fields.Text('Unconfirmed permissions', groups=ADMIN, readonly=True, copy=False)

    @api.onchange('twilio_dp_action')
    def _onchange_dp_action(self):
        self.twilio_dp_authorized = False
        self.twilio_dp_reference = False
        self.twilio_dp_low = self.twilio_dp_special = self.twilio_dp_fraud = self.twilio_dp_inherit = 'keep'

    def write(self, vals):
        if (PROTECTED.intersection(vals) or any(k.startswith(PREFIX + '_') for k in vals)):
            raise AccessError('Use the dialing permissions actions to refresh the review.')
        if any(k in vals and any(row[k] != vals[k] for row in self) for k in ('account_sid', 'twilio_region')):
            # Never prevent credential rotation or apply an old account's pending change to the new one.
            vals = dict(vals, twilio_dp_enabled=False, twilio_dp_result=False, twilio_dp_action='list',
                        twilio_dp_pending=False, twilio_dp_countries=False)
        if 'twilio_dp_action' in vals or vals.get('twilio_dp_enabled') is False:
            defaults = dict(twilio_dp_authorized=False, twilio_dp_reference=False, twilio_dp_low='keep',
                            twilio_dp_special='keep', twilio_dp_fraud='keep', twilio_dp_inherit='keep')
            vals = dict(defaults, **vals) if vals.get('twilio_dp_enabled') is not False else dict(vals, **defaults)
        if set(vals).intersection({'twilio_dp_countries', 'twilio_dp_special', 'twilio_dp_fraud', 'twilio_dp_inherit'}):
            vals = dict(vals)
            vals.setdefault('twilio_dp_authorized', False)
        if any(k.startswith('twilio_dp_') for k in vals) or 'twilio_edge' in vals:
            vals = dict(vals, **review_values(self, PREFIX, False, False))
        return super().write(vals)

    def _dp_api(self):
        require_admin(self)
        self.ensure_one()
        require_us1(self.env, 'Voice dialing permissions')
        if not valid_sid(account_sid(self.env), 'AC'):
            raise ValidationError('Configure a Twilio account first.')
        client = self.get_client()
        client.edge = client.region = None
        return client.voice.v1.dialing_permissions

    def _dp_directory(self, api):
        params = {}
        if self.twilio_dp_iso:
            codes = country_codes(self.twilio_dp_iso)
            if len(codes) != 1:
                raise ValidationError('Enter one ISO code for this search.')
            params['iso_code'] = codes[0]
        if self.twilio_dp_dial_code:
            if not re.fullmatch(r'\+[1-9][0-9]{0,8}', self.twilio_dp_dial_code):
                raise ValidationError('Include the plus sign in the dialing code.')
            params['country_code'] = self.twilio_dp_dial_code
        if self.twilio_dp_continent:
            params['continent'] = self.twilio_dp_continent
        for (key, _), field in zip(RISK, (self.twilio_dp_match_low, self.twilio_dp_match_special,
                                           self.twilio_dp_match_fraud)):
            if field:
                params[key] = field == 'on'
        rows = [permission(x) for x in read_pages(api.countries, 'Voice countries', **params)]
        return '\n'.join(sorted(label(row) for row in rows)) or 'No countries matched.'

    def _dp_plan(self, api):
        if self.twilio_dp_pending:
            raise UserError('Check the last submission before making another change.')
        lines = [self.account_sid]
        high_risk, before, desired = False, {}, {}
        if self.twilio_dp_action == 'list':
            lines.append(self._dp_directory(api))
        elif self.twilio_dp_action == 'inherit':
            current = inheritance(api)
            before['inherit'] = current
            lines.append('Inheriting from parent' if current else 'Independent country permissions')
            if self.twilio_dp_inherit in ('off', 'on') and current != (self.twilio_dp_inherit == 'on'):
                desired['inherit'] = not current
                high_risk = True
                lines.append('Switch to independent settings' if current else 'Replace permissions with parent policy')
        elif self.twilio_dp_action == 'countries':
            codes = country_codes(self.twilio_dp_countries)
            rows = countries(api, codes)
            before['country'] = rows
            if len(codes) == 1:
                prefixes = read_pages(api.countries(codes[0]).highrisk_special_prefixes, 'Voice special prefixes')
                if any(not isinstance(p.prefix, str) or not re.fullmatch(r'\+[0-9]{1,15}', p.prefix) for p in prefixes):
                    raise UserError('Invalid special prefix response.')
                before['prefixes'] = sorted(p.prefix for p in prefixes)
                lines.append('High-risk special prefixes · ' + (', '.join(before['prefixes']) or 'none returned'))
            updates = []
            modes = (self.twilio_dp_low, self.twilio_dp_special, self.twilio_dp_fraud)
            for code in codes:
                row = rows[code]
                lines.append(label(row))
                updated = {'iso_code': code}
                for (k, _), mode in zip(RISK, modes):
                    updated[k] = row[k] if mode not in ('on', 'off') else mode == 'on'
                    if k.startswith('high_') and updated[k] and not row[k]:
                        high_risk = True
                if any(updated[k] != row[k] for k, _ in RISK):
                    updates.append(updated)
                    lines.append('Proposed for %s · %s' % (code, risk_text(updated)))
            if updates:
                if inheritance(api):
                    raise ValidationError('Review subaccount inheritance separately before changing countries.')
                desired['country'] = updates
        else:
            raise ValidationError('Select a Voice permission action.')
        if desired:
            if high_risk and not self.twilio_dp_authorized:
                raise ValidationError('Acknowledge the risk and effect on other applications before reviewing this change.')
            if not (self.twilio_dp_reference or '').strip():
                raise ValidationError('Enter a review reference before changing dialing permissions.')
            lines.append('Review · ' + self.twilio_dp_reference)
        digest = revision(self.account_sid, region(self.env), before, desired, self.twilio_dp_reference,
                          self.twilio_dp_authorized) if desired else False
        return digest, '\n'.join(lines), desired

    def action_twilio_dialing_review(self):
        digest, preview, _ = self._dp_plan(self._dp_api())
        super().write(review_values(self, PREFIX, digest, preview))
        return reload_form()

    def _dp_reconcile(self, api, desired):
        if 'inherit' in desired:
            current = inheritance(api)
            text = 'Inheriting from parent' if current else 'Independent permissions'
            return current == desired['inherit'], text
        expected = desired['country']
        current = countries(api, [item['iso_code'] for item in expected])
        matched = all(current[item['iso_code']][k] == item[k] for item in expected for k, _ in RISK)
        return matched, '\n'.join(label(current[k]) for k in sorted(current))

    def action_twilio_dialing_apply(self):
        check_review(self, PREFIX)
        if not self.twilio_dp_enabled:
            raise AccessError('Changing Voice dialing permissions is disabled.')
        api = self._dp_api()
        digest, text, desired = self._dp_plan(api)
        if not digest or digest != self.twilio_dp_review_revision:
            raise UserError('The current permissions changed. Review them again.')

        def submit():
            if 'inherit' in desired:
                request('Voice inheritance change', api.settings().update,
                        dialing_permissions_inheritance=desired['inherit'])
            else:
                reply = request('dialing permissions update', api.bulk_country_updates.create,
                                update_request=json.dumps(desired['country'], separators=(',', ':')))
                if type(reply.update_count) is not int or reply.update_count != len(desired['country']):
                    raise UserError('Twilio did not confirm the entire change.')
            return {'accepted': True}

        accepted = None
        try:
            accepted = paid_request(self.env, 'VoiceDialingPermissions', digest, desired, submit)
            matched, result = self._dp_reconcile(api, desired)
        except UserError as exc:
            if accepted is None and rejection(exc):
                raise UserError('Twilio rejected the change (%s). Nothing was changed. Correct it and review it again.'
                                % rejection(exc)) from None
            matched, result = False, 'Check the requested settings before retrying.'
        message = 'Verified in Twilio' if matched else 'Change unconfirmed'
        super().write(dict(review_values(self, PREFIX, False, False),
                           twilio_dp_pending=False if matched else json.dumps(desired),
                           twilio_dp_result='%s · %s UTC\n%s\n%s' % (message, fields.Datetime.now(), text, result),
                           twilio_dp_authorized=False, twilio_dp_reference=False,
                           twilio_dp_special='keep', twilio_dp_fraud='keep', twilio_dp_low='keep',
                           twilio_dp_inherit='keep'))
        return reload_form()

    def action_twilio_dialing_verify(self):
        api = self._dp_api()
        if not self.twilio_dp_pending:
            raise UserError('There is no outstanding change.')
        matched, text = self._dp_reconcile(api, json.loads(self.twilio_dp_pending))
        state = 'Verified in Twilio' if matched else 'Different remote settings. Review before another submission.'
        super().write({'twilio_dp_result': '%s · %s UTC\n%s\n\nPrevious request\n%s' % (
            state, fields.Datetime.now(), text, self.twilio_dp_result), 'twilio_dp_pending': False})
        return reload_form()
