"""Read existing US reputation labels without enrolling or refreshing a number."""
from odoo.addons.connect.compat import check_access
from datetime import datetime, timezone
import json
import re
from uuid import UUID

import phonenumbers

from odoo import api, fields, models, tools
from odoo.exceptions import AccessError, UserError, ValidationError

from .utils import has_errors


ADMIN = 'connect.group_admin'
INTERNAL = object()
INVALID = 'The reputation response did not identify this number and enterprise. Check Mission Control.'
RISKS = [
    ('country', 'US only'), ('unchecked', 'Not checked'), ('missing', 'Not monitored'),
    ('ownership', 'Review ownership'), ('waiting', 'Waiting for data'), ('unrated', 'Unrated'),
    ('low', 'Low'), ('medium', 'Medium'), ('high', 'High'),
]
SCORES = {'maturity_score': 'Maturity', 'connection_score': 'Connection',
          'engagement_score': 'Engagement', 'sentiment_score': 'Sentiment'}
STAGES = {'pending': 'Pending', 'in_progress': 'In progress', 'completed': 'Completed',
          'failed': 'Failed', 'cancelled': 'Cancelled'}
OUTCOMES = {'remediated': 'Remediated', 'not_flagged': 'No flag found',
            'requires_review': 'Further review needed', 'ineligible': 'Ineligible',
            'refused': 'Remediation declined'}


def us_line(number):
    if not re.fullmatch(r'\+1[2-9][0-9]{9}', number or ''):
        return False
    parsed = phonenumbers.parse(number)
    return phonenumbers.is_valid_number_for_region(parsed, 'US')


def identifier(value):
    try:
        if isinstance(value, str) and str(UUID(value)) == value.lower():
            return value.lower()
    except ValueError:
        pass
    raise ValidationError('Use the full Telnyx request or enterprise ID, including hyphens.')


def instant(value):
    if value is None:
        return False
    try:
        stamp = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if stamp.tzinfo:
            return fields.Datetime.to_string(stamp.astimezone(timezone.utc).replace(tzinfo=None))
    except (ValueError, TypeError, AttributeError, OverflowError):
        pass
    raise UserError(INVALID)


def risk_report(response, phone):
    rows = response.get('data') if isinstance(response, dict) else None
    meta = response.get('meta') if isinstance(response, dict) else None
    if (has_errors(response) or not isinstance(rows, list) or not isinstance(meta, dict) or len(rows) > 1
            or type(meta.get('total_results')) is not int or meta['total_results'] != len(rows)
            or meta.get('page_number') != 1 or meta.get('total_pages') not in ((1,) if rows else (0, 1))):
        raise UserError(INVALID)
    if not rows:
        return {'risk': 'missing'}
    row = rows[0]
    if has_errors(row) or row.get('phone_number') != phone:
        raise UserError(INVALID)
    if row.get('ownership_status') != 'verified':
        return {'risk': 'ownership'}
    enterprise = identifier(row.get('enterprise_id'))
    data = row.get('reputation_data')
    if data is None:
        return {'risk': 'waiting', 'enterprise': enterprise}
    if has_errors(data) or data.get('spam_risk') not in ('low', 'medium', 'high', None):
        raise UserError(INVALID)
    label = data.get('spam_category')
    if label is not None and (not isinstance(label, str) or not label.isprintable() or len(label) > 160):
        raise UserError(INVALID)
    scores = []
    for key, title in SCORES.items():
        score = data.get(key)
        if score is not None:
            if type(score) is not int or not 0 <= score <= 100:
                raise UserError(INVALID)
            scores.append('%s %d/100' % (title, score))
    return {'risk': data.get('spam_risk') or 'unrated', 'category': label or False, 'enterprise': enterprise,
            'refreshed': instant(data.get('last_refreshed_at')), 'scores': ' · '.join(scores)}


def review_report(data, request_id, phone):
    if (has_errors(data) or identifier(data.get('id')) != request_id
            or not isinstance(data.get('status'), str) or data['status'] not in STAGES):
        raise UserError(INVALID)
    results = data.get('results')
    if results is not None and not isinstance(results, dict):
        raise UserError(INVALID)
    matches = []
    for key, values in (results or {}).items():
        if key not in OUTCOMES or not isinstance(values, list) or not all(isinstance(n, str) for n in values):
            raise UserError(INVALID)
        matches.extend([key] * values.count(phone))
    if len(matches) > 1:
        raise UserError(INVALID)
    return {'id': request_id, 'stage': STAGES[data['status']],
            'result': OUTCOMES[matches[0]] if matches else False,
            'updated': instant(data.get('updated_at')), 'first': instant(data.get('tier1_completed_at')),
            'second': instant(data.get('tier2_completed_at'))}


class CallerReputation(models.Model):
    _inherit = 'connect.telnyx.outgoing_callerid'

    reputation_request = fields.Char(
        'Remediation request ID', groups=ADMIN, company_dependent=True, copy=False,
        help='Optional. Paste an existing Telnyx request ID and read the status. No request is submitted.')
    # Without an inverse, a readonly company-dependent field is never stored before
    # Odoo 18. create() and write() restrict this one to the carrier status service.
    reputation_snapshot = fields.Text(copy=False, groups=ADMIN, company_dependent=True)
    reputation_risk = fields.Selection(RISKS, string='Spam risk', groups=ADMIN, compute='_compute_reputation')
    reputation_category = fields.Char('Spam label', groups=ADMIN, compute='_compute_reputation')
    reputation_scores = fields.Char('Scores', groups=ADMIN, compute='_compute_reputation')
    reputation_refreshed = fields.Datetime('Carrier data as of', groups=ADMIN, compute='_compute_reputation')
    reputation_checked = fields.Datetime('Checked in Odoo', groups=ADMIN, compute='_compute_reputation')
    reputation_stage = fields.Char('Request status', groups=ADMIN, compute='_compute_reputation')
    reputation_result = fields.Char('Result for this number', groups=ADMIN, compute='_compute_reputation')
    reputation_updated = fields.Datetime('Request updated', groups=ADMIN, compute='_compute_reputation')
    reputation_first = fields.Datetime('First review completed', groups=ADMIN, compute='_compute_reputation')
    reputation_second = fields.Datetime('Second review completed', groups=ADMIN, compute='_compute_reputation')

    @api.constrains('reputation_request')
    def _check_request_id(self):
        for row in self:
            if row.reputation_request:
                identifier(row.reputation_request)

    @api.model_create_multi
    def create(self, vals_list):
        if any('reputation_snapshot' in values for values in vals_list):
            raise AccessError('Read the carrier status to update reputation data.')
        return super().create([dict(values, reputation_snapshot=False) for values in vals_list])

    def write(self, vals):
        if 'reputation_snapshot' in vals and self.env.context.get('reputation_service') is not INTERNAL:
            raise AccessError('Read the carrier status to update reputation data.')
        if 'number' in vals and any(row.number != vals['number'] for row in self):
            vals = dict(vals, reputation_request=False, reputation_snapshot=False)
        return super().write(vals)

    def _clear_inventory_reputation(self):
        # Both fields are company-dependent. Ownership changes invalidate
        # the previous monitoring data in every company.
        records = self.sudo().with_context(reputation_service=INTERNAL)
        for company in self.env['res.company'].sudo().with_context(active_test=False).search([]):
            records.with_company(company).write({'reputation_request': False, 'reputation_snapshot': False})

    def _reputation_key(self):
        return tools.hmac(self.sudo().env, 'connect.telnyx.reputation',
                          (self.env.company.id, self.number, self.env['connect.settings']._telnyx_installation_key()))

    @api.depends('number', 'reputation_snapshot', 'reputation_request')
    @api.depends_context('company')
    def _compute_reputation(self):
        for row in self:
            report = json.loads(row.reputation_snapshot or '{}')
            if not us_line(row.number):
                report = {'risk': 'country'}
            elif report and report.get('key') != row._reputation_key():
                report = {}
            review = report.get('review', {})
            if review.get('id') != (row.reputation_request or '').lower():
                review = {}
            row.reputation_risk = report.get('risk', 'unchecked')
            for name in ('category', 'scores', 'refreshed', 'checked'):
                row['reputation_' + name] = report.get(name) or False
            for name in ('stage', 'result', 'updated', 'first', 'second'):
                row['reputation_' + name] = review.get(name) or False

    def action_read_reputation(self):
        self.ensure_one()
        check_access(self, 'write')
        settings = self.env['connect.settings']
        settings._telnyx_require_admin()
        if not us_line(self.number):
            raise UserError('Telnyx Number Reputation currently supports US numbers only.')
        settings._telnyx_check_binding()
        routes = self.env['connect.telnyx.number'].sudo().with_context(active_test=False).search([
            ('phone_number', '=', self.number)])
        # A released DID is history, not a second assignment after repurchase.
        assigned = routes.filtered(lambda route: not route.released_at)
        if routes and (len(assigned) != 1 or not assigned.active
                         or assigned.routing_company_id and assigned.routing_company_id != self.env.company):
            raise UserError('Select the company that owns this number and review duplicate or archived routes.')
        request_id = identifier(self.reputation_request) if self.reputation_request else False
        # A first single-number GET can be billed even with fresh=false.
        try:
            settings._telnyx_identity()
            response = settings._telnyx_api_request('GET', 'reputation/numbers', params={
                'filter[phone_number][eq]': self.number, 'page[number]': 1, 'page[size]': 2}, timeout=9)
        except UserError:
            raise UserError('Could not read the monitored number list. Check the Telnyx account and access.') from None
        report = risk_report(response, self.number)
        if request_id and report.get('enterprise'):
            path = 'enterprises/%s/reputation/remediation/%s' % (report['enterprise'], request_id)
            try:
                reply = settings._telnyx_api_request('GET', path, timeout=9)
            except UserError:
                raise UserError('Could not read this request. Check the enterprise and remediation ID.') from None
            report['review'] = review_report(reply.get('data') if not has_errors(reply) else None,
                                             request_id, self.number)
        report.pop('enterprise', None)
        report.update(key=self._reputation_key(), checked=fields.Datetime.to_string(fields.Datetime.now()))
        self.with_context(reputation_service=INTERNAL).write({'reputation_snapshot': json.dumps(report)})
        return True
