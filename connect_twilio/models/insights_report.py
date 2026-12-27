"""Short-lived administrator-only Voice Insights exports (ADR-119)."""

from datetime import timedelta

from odoo import api, fields, models, release
from odoo.addons.connect.compat import binary_value
from odoo.exceptions import AccessError, UserError, ValidationError

from .catalog import check_review, review_values
from .insights_exports import ID, TYPES, filters, phone_csv, report_result, submit_report
from .insights_settings import ADMIN, insights_client
from .twilio_api import account_sid, paid_request, region, rejection, reload_form, require_admin, revision

INPUTS = {'name', 'kind', 'start', 'end', 'size', 'filter_text', 'approval'}
UNIQUE = 'UNIQUE(account_sid, region, report_id)'
DUPLICATE = 'A Voice Insights report is already linked to this job.'
LIFETIME = timedelta(days=5)


class Report(models.Model):
    _name = 'connect.twilio.insights.report'
    _description = 'Twilio Voice Insights report'
    _order = 'id desc'

    name = fields.Char('Report name', required=True)
    kind = fields.Selection(TYPES, default='account', required=True, string='Report type')
    account_sid = fields.Char('Account SID', readonly=True, copy=False, required=True,
                              default=lambda self: account_sid(self.env))
    region = fields.Char('Region', readonly=True, copy=False, required=True, default=lambda self: region(self.env))
    start = fields.Datetime('From', required=True, default=lambda self: fields.Datetime.now() - timedelta(days=7))
    end = fields.Datetime('Until', required=True, default=fields.Datetime.now)
    size = fields.Integer('Maximum phone numbers', default=1000)
    filter_text = fields.Text('Account filters', help='One key per line, for example call_type=client,sip')
    approval = fields.Char('Fee and data handling review', copy=False)
    state = fields.Selection([('draft', 'Draft'), ('created', 'Submitted'), ('running', 'Processing'),
                              ('empty', 'No rows yet'), ('ready', 'Ready'), ('uncertain', 'Check Twilio'),
                              ('expired', 'Expired')], default='draft', required=True, readonly=True, copy=False,
                             index=True)
    report_id = fields.Char('Twilio report ID', copy=False, readonly=True)
    submitted = fields.Datetime('Submitted', readonly=True, copy=False)
    expires = fields.Datetime('Expires', readonly=True, copy=False, index=True)
    checked = fields.Datetime('Last check', readonly=True, copy=False)
    calls = fields.Char('Calls in export', readonly=True, copy=False)
    payload = fields.Text('Report data', readonly=True, copy=False, groups=ADMIN)
    json_file = fields.Binary('JSON export', compute='_compute_files', attachment=False, groups=ADMIN)
    json_name = fields.Char(compute='_compute_files', groups=ADMIN)
    csv_file = fields.Binary('CSV summary', compute='_compute_files', attachment=False, groups=ADMIN)
    csv_name = fields.Char(compute='_compute_files', groups=ADMIN)
    can_submit = fields.Boolean(compute='_compute_can_submit')
    review_revision = fields.Char(readonly=True, copy=False)
    review_preview = fields.Text('Request preview', readonly=True, copy=False)
    review_checked = fields.Datetime(readonly=True, copy=False)
    review_reviewer = fields.Many2one('res.users', readonly=True, copy=False)
    if release.version_info[0] >= 19:
        _account_report = models.Constraint(UNIQUE, DUPLICATE)
    else:
        _sql_constraints = [('account_report', UNIQUE, DUPLICATE)]

    @api.model_create_multi
    def create(self, vals_list):
        require_admin(self, 'create')
        records = super().create(vals_list)
        for rec in records:
            rec._account()
            if (rec.state != 'draft' or rec.report_id or rec.payload or rec.review_revision or rec.submitted
                    or rec.expires or rec.checked or rec.calls or rec.review_preview or rec.review_reviewer):
                raise AccessError('Create a blank Voice Insights job.')
        return records

    def write(self, vals):
        require_admin(self)
        if set(vals) - INPUTS:
            raise AccessError('Use the report actions to update delivery details.')
        for rec in self:
            rec._account()
            if rec.state != 'draft':
                raise UserError('A submitted job cannot be changed. Create a new request.')
        return super().write(dict(vals, **review_values(self, 'review', False, False)))

    def _account_matches(self):
        settings = self.env['connect.settings']
        return self.account_sid == settings.get_param('account_sid') and self.region == region(self.env) == 'us1'

    def _account(self):
        self.ensure_one()
        if not self._account_matches():
            raise ValidationError('Use the same US1 account as this report.')

    def _compute_can_submit(self):
        enabled = self.env['connect.settings'].get_param('twilio_insights_reports')
        for rec in self:
            rec.can_submit = bool(enabled)

    @api.depends('state', 'payload', 'expires', 'report_id')
    def _compute_files(self):
        require_admin(self, 'read')
        for rec in self:
            rec.json_file = rec.csv_file = rec.csv_name = rec.json_name = False
            # Withhold files after an account or region change without
            # blocking access to the rest of the form.
            if (rec.state == 'ready' and rec.payload and rec.expires and rec.expires > fields.Datetime.now()
                    and rec._account_matches()):
                rec.json_file = binary_value(rec.payload.encode())
                rec.json_name = rec.report_id + '.json'
                if rec.kind != 'account':
                    rec.csv_file = binary_value(phone_csv(rec.payload).encode())
                    rec.csv_name = rec.report_id + '.csv'

    def _request_body(self):
        if self.start >= self.end or self.end > fields.Datetime.now():
            raise ValidationError('Choose an elapsed time window with the start before the end.')
        body = {'time_range': {'start_datetime': self.start.isoformat() + 'Z', 'end_datetime': self.end.isoformat() + 'Z'},
                'filters': []}
        if self.kind == 'account':
            body['filters'] = filters(self.filter_text)
        else:
            if self.filter_text:
                raise ValidationError('Clear account-level filters before requesting a number report.')
            if not 1 <= self.size <= 6000:
                raise ValidationError('Request 1 to 6,000 phone numbers.')
            body['size'] = self.size
        return body

    def _plan(self):
        require_admin(self)
        self._account()
        if self.state != 'draft':
            raise UserError('This request has already been submitted. Do not retry it.')
        if not (self.approval or '').strip():
            raise ValidationError('Review the cost and permission to handle account-wide call data.')
        body = self._request_body()
        digest = revision(self.id, self.account_sid, self.region, self.kind, body, self.approval)
        preview = ['%s · %s' % (dict(TYPES)[self.kind], self.account_sid),
                   '%s to %s UTC' % (self.start, self.end), self.approval]
        if self.kind != 'account':
            preview.append('Up to %d phone numbers. This export contains personal data.' % self.size)
        else:
            preview.append(self.filter_text or 'All calls in the selected window.')
        return digest, '\n'.join(preview), body

    def action_review(self):
        digest, preview, _ = self._plan()
        super().write(review_values(self, 'review', digest, preview))
        return reload_form()

    def action_submit(self):
        check_review(self, 'review')
        digest, _, body = self._plan()
        if digest != self.review_revision:
            raise UserError('The request changed. Review it again.')
        client = insights_client(self.env, 'twilio_insights_reports').v2
        now = fields.Datetime.now()
        try:
            receipt = paid_request(self.env, 'VoiceInsightsReport', digest, body,
                                   lambda: submit_report(client, self.kind, self.account_sid, body))
        except UserError as exc:
            if rejection(exc):
                # No report was ordered. Keep the draft for a correction.
                raise UserError('Twilio rejected the report (%s). Nothing was ordered. Correct it and review it again.'
                                % rejection(exc)) from None
            receipt = {'state': 'uncertain'}
        super().write(dict(review_values(self, 'review', False, False), submitted=now, expires=now + LIFETIME,
                           **receipt))
        return reload_form()

    def action_refresh(self):
        require_admin(self)
        self._account()
        if self.state not in ('created', 'running', 'empty') or not ID.fullmatch(self.report_id or ''):
            raise UserError('Select a pending report with a Twilio identifier.')
        if not self.expires or self.expires <= fields.Datetime.now():
            self._expire()
            return reload_form()
        client = insights_client(self.env, 'twilio_insights_reports').v2
        state, data, calls = report_result(client, self.kind, self.account_sid, self.report_id, self._request_body())
        super().write({'state': state, 'payload': data, 'checked': fields.Datetime.now(),
                       'calls': str(calls) if state == 'ready' else False})
        return reload_form()

    def _expire(self):
        super().write({'state': 'expired', 'payload': False, 'calls': False})

    @api.model
    def _cron_expire_insights(self):
        self.search([('expires', '<=', fields.Datetime.now()), ('state', '!=', 'expired')])._expire()
