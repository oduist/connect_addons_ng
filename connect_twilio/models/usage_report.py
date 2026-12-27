"""Administrator snapshots of account usage and comparison with the Connect ledger."""

from datetime import datetime, timedelta, timezone
import json

from odoo import api, fields, models, release
from odoo.addons.connect.compat import binary_value
from odoo.exceptions import AccessError, UserError, ValidationError

from . import usage_trigger as trigger
from .catalog import ADMIN, check_review, review_values
from .twilio_api import account_sid, paid_request, region, reload_form, require_admin, require_us1, valid_sid
from .usage_ledger import compare
from .usage_records import CATEGORIES, PERIODS, category_code, collect, csv_text, summary

REPORT = 'connect.twilio.usage.report'
INPUTS = {'name', 'period', 'category', 'other_category', 'start', 'end', 'include_subaccounts'}
OUTPUTS = {'checked', 'through', 'rows', 'summary', 'comparison', 'payload'}


TRIGGER_INPUTS = {'trigger_by', 'trigger_recurring', 'trigger_value', 'trigger_op', 'trigger_name', 'trigger_lookup'}
SCOPE = {'category', 'other_category', 'include_subaccounts', 'trigger_by', 'trigger_recurring', 'trigger_value'}
TRIGGER_OUTPUTS = {'trigger_sid', 'trigger_uncertain', 'trigger_remote_name', 'trigger_directory',
                   'trigger_status', 'trigger_fired', 'trigger_observed', 'trigger_last_token',
                   'threshold_checked', 'threshold_preview', 'threshold_revision', 'threshold_reviewer'}
UNIQUE = 'UNIQUE(account_sid, trigger_sid)'
DUPLICATE = 'This usage threshold is linked to another report.'


def today():
    return datetime.now(timezone.utc).date()


class UsageReport(models.Model):
    _name = REPORT
    _description = 'Twilio usage report'
    _order = 'checked desc, id desc'

    name = fields.Char(required=True, default='Account usage')
    account_sid = fields.Char('Account SID', required=True, readonly=True, copy=False,
                              default=lambda self: account_sid(self.env))
    category = fields.Selection(CATEGORIES, required=True, default='totalprice')
    other_category = fields.Char('Usage code')
    period = fields.Selection(list(PERIODS.items()), required=True, default='range')
    start = fields.Date('From (UTC)', default=lambda self: today() - timedelta(days=6))
    end = fields.Date('Through (UTC)', default=lambda self: today())
    include_subaccounts = fields.Boolean('Include subaccounts')
    checked = fields.Datetime('Last successful read', readonly=True, copy=False)
    through = fields.Datetime('Oldest provider update', readonly=True, copy=False)
    rows = fields.Integer('Records', readonly=True, copy=False)
    summary = fields.Text('Usage', readonly=True, copy=False)
    comparison = fields.Text('Connect ledger', readonly=True, copy=False)
    payload = fields.Text('Normalized entries', readonly=True, copy=False, groups=ADMIN)
    csv_file = fields.Binary('Usage CSV', attachment=False, compute='_compute_csv', groups=ADMIN)
    csv_name = fields.Char(compute='_compute_csv', groups=ADMIN)

    trigger_op = fields.Selection(list(trigger.OPS.items()), 'Action', required=True, default='create', copy=False)
    trigger_recurring = fields.Selection(trigger.RECUR, 'Recurrence', required=True, default='monthly')
    trigger_by = fields.Selection(trigger.MEASURES, 'Measure', required=True, default='price')
    trigger_name = fields.Char('Threshold label', size=64)
    trigger_value = fields.Char('Threshold')
    trigger_lookup = fields.Char('Recover UT SID', copy=False)
    trigger_sid = fields.Char('Usage Trigger SID', readonly=True, copy=False)
    trigger_remote_name = fields.Char(readonly=True, copy=False)
    trigger_uncertain = fields.Boolean(readonly=True, copy=False)
    trigger_directory = fields.Text('Account thresholds', readonly=True, copy=False)
    trigger_status = fields.Char('Threshold status', readonly=True, copy=False)
    trigger_enabled = fields.Boolean(compute='_compute_trigger_enabled')
    trigger_fired = fields.Datetime('Last signed alert', readonly=True, copy=False)
    trigger_observed = fields.Char('Observed value', readonly=True, copy=False)
    trigger_last_token = fields.Char(readonly=True, copy=False)
    threshold_checked = fields.Datetime(readonly=True, copy=False)
    threshold_preview = fields.Text(readonly=True, copy=False)
    threshold_revision = fields.Char(readonly=True, copy=False)
    threshold_reviewer = fields.Many2one('res.users', readonly=True, copy=False)

    if release.version_info[0] >= 19:
        _usage_trigger = models.Constraint(UNIQUE, DUPLICATE)
    else:
        _sql_constraints = [('usage_trigger', UNIQUE, DUPLICATE)]

    def _compute_trigger_enabled(self):
        flag = self.env['connect.settings'].get_param('twilio_manage_usage_triggers')
        for rec in self:
            rec.trigger_enabled = bool(flag)

    @api.depends('payload')
    def _compute_csv(self):
        for rec in self:
            rec.csv_name = 'twilio-usage-%s.csv' % rec.id
            rec.csv_file = (binary_value(csv_text(rec, json.loads(rec.payload)).encode('utf-8-sig'))
                            if rec.payload else False)

    def _account(self):
        self.ensure_one()
        require_admin(self)
        require_us1(self.env, 'Usage reports')
        if not valid_sid(self.account_sid, 'AC') or account_sid(self.env) != self.account_sid:
            raise ValidationError('Use the original Twilio account for this report.')

    def _client(self):
        self._account()
        client = self.env['connect.settings'].get_client()
        client.region = client.edge = None
        return client

    def _category(self):
        if self.category == 'all':
            return None
        if self.category == 'other':
            return category_code(self.other_category)
        return category_code(self.category)

    @api.model_create_multi
    def create(self, vals_list):
        require_admin(self, 'create')
        if any(set(values) - INPUTS - TRIGGER_INPUTS for values in vals_list):
            raise AccessError('Create a report using filters only.')
        reports = super().create(vals_list)
        for rec in reports:
            rec._account()
            if any(rec[field] for field in OUTPUTS | TRIGGER_OUTPUTS):
                raise AccessError('The usage snapshot is read from Twilio.')
        return reports

    def write(self, vals):
        require_admin(self)
        keys = set(vals)
        if keys - INPUTS - TRIGGER_INPUTS:
            raise AccessError('Use the report actions to update Twilio data.')
        for rec in self:
            rec._account()
            if keys & SCOPE and (rec.trigger_sid or rec.trigger_uncertain):
                raise UserError('Keep the original category and threshold until the alert is removed.')
            if rec.trigger_uncertain and keys & (TRIGGER_INPUTS - {'trigger_lookup'}):
                raise UserError('Recover the original threshold by SID before editing it.')
        changes = dict(vals)
        if keys & (INPUTS - {'name'}):
            changes.update(dict.fromkeys(OUTPUTS, False))
        if keys & (TRIGGER_INPUTS | SCOPE):
            changes.update(review_values(self, 'threshold', False, False), trigger_directory=False)
        return super().write(changes)

    @api.ondelete(at_uninstall=False)
    def _protect_threshold(self):
        if any(rec.trigger_sid or rec.trigger_uncertain for rec in self):
            raise UserError('Reconcile and remove the active usage threshold first.')

    def _save(self, values):
        return super().write(values)

    def action_refresh(self):
        client = self._client()
        data, contiguous = collect(self, client)
        category = self._category()
        updated = min((row['as_of'] for row in data), default='')
        self._save(dict(checked=fields.Datetime.now(), through=updated or False, rows=len(data),
                        summary=summary(data, category), comparison=compare(self, category, data, contiguous),
                        payload=json.dumps(data, separators=(',', ':')) if data else False))
        return reload_form()

    def action_trigger_list(self):
        rows = trigger.directory(self, self._client().usage.triggers)
        self._save({'trigger_directory': rows})
        return reload_form()

    def _bind(self, sid, row):
        values = dict(review_values(self, 'threshold', False, False), trigger_uncertain=False, trigger_lookup=False,
                      trigger_directory=False)
        if row is None:
            values.update(trigger_sid=False, trigger_remote_name=False, trigger_status='Removed', trigger_op='create')
        else:
            if self.search_count([('id', '!=', self.id), ('account_sid', '=', self.account_sid), ('trigger_sid', '=', sid)]):
                raise UserError(DUPLICATE)
            name = trigger.label(row.friendly_name)
            if not self.trigger_sid:
                values.update(trigger_fired=False, trigger_observed=False, trigger_last_token=False)
            values.update(trigger_sid=sid, trigger_remote_name=name, trigger_name=name,
                          trigger_op='update', trigger_status='Verified in Twilio')
        self._save(values)

    def action_trigger_refresh(self):
        api = self._client().usage.triggers
        sid = self.trigger_sid or self.trigger_lookup
        if not self.trigger_sid and not self.trigger_uncertain:
            raise UserError('Recover only a threshold submitted from this report.')
        row = trigger.fetch(self, api, sid, missing=bool(self.trigger_sid))
        if row is not None and not self.trigger_sid and row.friendly_name != trigger.label(self.trigger_name):
            raise UserError('The label does not match the submitted request.')
        if row is None:
            # A missing read must also match the account directory.
            if sid in trigger.directory(self, api):
                raise UserError('The threshold is still listed in Twilio.')
        self._bind(sid, row)
        return reload_form()

    def action_trigger_review(self):
        plan = trigger.TriggerPlan(self, self._client().usage.triggers)
        self._save(review_values(self, 'threshold', plan.digest, plan.preview))
        return reload_form()

    def action_trigger_apply(self):
        check_review(self, 'threshold')
        if not self.env['connect.settings'].get_param('twilio_manage_usage_triggers'):
            raise AccessError('Enable threshold changes in Twilio Settings first.')
        resource = self._client().usage.triggers
        plan = trigger.TriggerPlan(self, resource)
        if plan.digest != self.threshold_revision:
            raise UserError('The alert changed. Review it again.')
        sid = self.trigger_sid
        try:
            receipt = paid_request(self.env, 'UsageTrigger', plan.digest, plan.body, plan.submit)
            if receipt.get('rejected'):
                self._save(dict(review_values(self, 'threshold', False, False),
                                trigger_status='Twilio rejected the threshold (%s). Nothing was created.'
                                               % receipt['rejected']))
                return reload_form()
            sid = receipt['sid']
            row = trigger.fetch(self, resource, sid, missing=plan.op == 'delete')
            if plan.op == 'delete' and row or row and row.friendly_name != plan.body.get('friendly_name'):
                raise UserError('Twilio did not confirm the requested configuration.')
        except UserError:
            self._save(dict(review_values(self, 'threshold', False, False), trigger_uncertain=True,
                            trigger_status='Check Twilio before making another change.', trigger_sid=sid))
        else:
            self._bind(sid, row)
        return reload_form()

    @api.model
    def _usage_fired(self, data):
        sid = data.get('UsageTriggerSid')
        if (not valid_sid(sid, 'UT') or region(self.env) != 'us1'
                or data.get('AccountSid') != account_sid(self.env)):
            return False
        report = self.search([('account_sid', '=', data['AccountSid']), ('trigger_sid', '=', sid)], limit=1)
        if not report:
            return False
        return trigger.accept_event(report, data)


class Settings(models.Model):
    _inherit = 'connect.settings'

    twilio_manage_usage_triggers = fields.Boolean('Allow usage threshold changes', groups=ADMIN, copy=False)

    def write(self, vals):
        if any(key in vals and any(row[key] != vals[key] for row in self) for key in ('account_sid', 'twilio_region')):
            vals = dict(vals, twilio_manage_usage_triggers=False)
        return super().write(vals)
