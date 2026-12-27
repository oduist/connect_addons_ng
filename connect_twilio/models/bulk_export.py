"""Reviewed account-wide log exports and on-demand, administrator-only access."""

from odoo.addons.connect import compat
from datetime import timedelta
from uuid import uuid4

from odoo import api, fields, models, release
from odoo.exceptions import AccessError, UserError, ValidationError

from . import bulk_files as files, bulk_jobs as jobs
from .catalog import ADMIN, check_review, review_values
from .twilio_api import (
    account_sid, paid_request, rejection, reload_form, require_admin, require_us1, revision, valid_sid,
)

EXPORT = 'connect.twilio.bulk.export'
ACTIONS = [('submit', 'Request a date range'), ('cancel', 'Cancel unfinished job'),
           ('enable', 'Enable daily export'), ('disable', 'Disable daily export')]
STATES = [('draft', 'Draft'), ('uncertain', 'Check Twilio'), ('pending', 'Status pending'),
          ('active', 'In progress'), ('complete', 'Completed'), ('failed', 'Failed or partial'),
          ('canceling', 'Cancellation requested'), ('canceled', 'Canceled'), ('expired', 'No longer listed')]
INPUTS = {'name', 'resource', 'start', 'end', 'file_day', 'operation'}
FINAL = ('complete', 'canceled', 'expired', 'failed')
DUPLICATE = 'Another export already holds this exact account, resource and range.'
UNIQUE = 'UNIQUE(account_sid, reservation)'
DUPLICATE_JOB = 'This provider job already has an export record.'
UNIQUE_JOB = 'UNIQUE(account_sid, job_sid)'


class BulkExport(models.Model):
    _name = EXPORT
    _description = 'Twilio bulk export'
    _order = 'id desc'

    name = fields.Char('Local title', required=True, default='Activity log')
    account_sid = fields.Char('Account SID', required=True, readonly=True, copy=False)
    reference = fields.Char('Twilio job reference', required=True, readonly=True, copy=False)
    resource = fields.Selection([(key, key) for key in files.FORMATS], required=True, default='Calls')
    start = fields.Date('From (UTC)', default=lambda self: jobs.last_day())
    end = fields.Date('Through (UTC)', default=lambda self: jobs.last_day())
    operation = fields.Selection(ACTIONS, required=True, default='submit')
    state = fields.Selection(STATES, required=True, readonly=True, copy=False, default='draft')
    job_sid = fields.Char('Job SID', readonly=True, copy=False)
    summary = fields.Char('Job progress', readonly=True, copy=False)
    position = fields.Char('Queue position', readonly=True, copy=False)
    estimate = fields.Char('Estimated completion', readonly=True, copy=False)
    reservation = fields.Char(readonly=True, copy=False)
    checked = fields.Datetime('Last job check', readonly=True, copy=False)
    daily = fields.Selection([('on', 'Enabled'), ('off', 'Disabled')], 'Daily exports', readonly=True, copy=False)
    external = fields.Boolean('External callback', readonly=True, copy=False)
    uncertain = fields.Datetime('Unconfirmed since', readonly=True, copy=False)
    changes = fields.Boolean(compute='_compute_permissions')
    downloads = fields.Boolean(compute='_compute_permissions')
    result = fields.Char('Last action', readonly=True, copy=False)
    review_preview = fields.Text('Review', readonly=True, copy=False)
    review_revision = fields.Char(readonly=True, copy=False)
    review_checked = fields.Datetime(readonly=True, copy=False)
    review_reviewer = fields.Many2one('res.users', readonly=True, copy=False)
    file_day = fields.Date('File date (UTC)', copy=False)
    inventory = compat.Json(readonly=True, copy=False)
    available = fields.Text('Available days', readonly=True, copy=False)
    files_checked = fields.Datetime('Files checked', readonly=True, copy=False)
    comparison = fields.Text('Ledger comparison', readonly=True, copy=False)
    compared = fields.Datetime('Compared', readonly=True, copy=False)

    if release.version_info[0] >= 19:
        _range_key = models.Constraint(UNIQUE, DUPLICATE)
        _job_key = models.Constraint(UNIQUE_JOB, DUPLICATE_JOB)
    else:
        _sql_constraints = [('range_key', UNIQUE, DUPLICATE), ('job_key', UNIQUE_JOB, DUPLICATE_JOB)]

    def _compute_permissions(self):
        settings = self.env['connect.settings']
        self.changes = bool(settings.get_param('twilio_manage_bulk_exports'))
        self.downloads = bool(settings.get_param('twilio_read_bulk_files'))

    def _account(self):
        self.ensure_one()
        require_admin(self)
        require_us1(self.env, 'Bulk Export')
        if not valid_sid(self.account_sid, 'AC') or account_sid(self.env) != self.account_sid:
            raise ValidationError('Select the original account for this log export.')

    def _api(self):
        self._account()
        client = self.env['connect.settings'].get_client()
        client.region = client.edge = None
        return client.bulkexports.v1

    def _save(self, values):
        return super().write(values)

    @api.model_create_multi
    def create(self, vals_list):
        require_admin(self, 'create')
        require_us1(self.env, 'Bulk Export')
        if any(set(values) - INPUTS for values in vals_list):
            raise AccessError('Create an export using filters only.')
        account = account_sid(self.env)
        if not valid_sid(account, 'AC'):
            raise ValidationError('Configure a valid Twilio account.')
        create_env = self.with_context({key: value for key, value in self.env.context.items()
                                        if not key.startswith('default_') or key[8:] in INPUTS})
        return super(BulkExport, create_env).create([
            dict(values, account_sid=account, reference='Odoo-' + uuid4().hex)
            for values in vals_list
        ]).with_env(self.env)

    def write(self, vals):
        require_admin(self)
        keys = set(vals)
        if keys - INPUTS:
            raise AccessError('Only the export actions can update provider data.')
        for record in self:
            if record.uncertain and keys - {'name', 'file_day'}:
                raise UserError('Check the outcome in Twilio before editing this export.')
            if (record.job_sid or record.state != 'draft') and keys & {'resource', 'start', 'end'}:
                raise UserError('Keep the resource and range of a submitted job.')
        changes = dict(vals, **review_values(self, 'review', False, False))
        if keys & {'resource', 'file_day'}:
            changes.update(comparison=False, compared=False)
        if 'resource' in keys:
            changes.update(inventory=False, available=False, file_day=False, files_checked=False,
                           daily=False, external=False, result=False)
        return super().write(changes)

    @api.ondelete(at_uninstall=False)
    def _protect_export(self):
        if any(row.uncertain or row.reservation or row.job_sid and row.state not in FINAL for row in self):
            raise UserError('Reconcile active export jobs before removing the local record.')

    def _range_key_value(self):
        return '%s:%s:%s' % (self.resource, self.start, self.end)

    def _check_overlap(self):
        if compat.search_count(self, [('account_sid', '=', self.account_sid), ('id', '!=', self.id),
                              ('reservation', '=', self._range_key_value())], limit=1):
            raise UserError(DUPLICATE)

    def action_status(self):
        api = self._api()
        data = review_values(self, 'review', False, False)
        now = fields.Datetime.now()
        if self.operation in ('enable', 'disable'):
            data.update(jobs.read_config(self, api), uncertain=False, result='Read daily configuration')
        else:
            found = None if self.job_sid else jobs.discover(self, api)
            sid = self.job_sid or found and found['job_sid']
            if sid:
                job = jobs.fetch(self, api, sid, missing=bool(self.job_sid))
                if job:
                    data.update(job, uncertain=False, result='Read custom job')
                else:
                    data.update(state='expired', uncertain=False, summary=False, position=False, estimate=False,
                                result='No longer listed. Completion is unknown.')
                if data['state'] in FINAL:
                    data['reservation'] = False
            elif self.uncertain:
                if self.uncertain < now - timedelta(days=8):
                    data.update(uncertain=False, reservation=False, state='expired',
                                result='No matching job after eight days. Check account usage.')
                else:
                    data['result'] = 'No matching job yet. Do not retry an unconfirmed request.'
            else:
                data['result'] = 'No job with this reference'
            data['checked'] = now
        self._save(data)
        return reload_form()

    def action_review(self):
        api = self._api()
        if self.uncertain:
            raise UserError('Read the previous result before another change.')
        proposal = jobs.plan(self, api)
        self._save(review_values(self, 'review', proposal['digest'], proposal['preview']))
        return reload_form()

    def action_apply(self):
        check_review(self, 'review')
        if self.uncertain or not self.env['connect.settings'].get_param('twilio_manage_bulk_exports'):
            raise UserError('Resolve outstanding requests and enable bulk export changes first.')
        api = self._api()
        proposal = jobs.plan(self, api)
        if self.review_revision != proposal['digest']:
            raise UserError('Twilio changed since review. Check the latest job or configuration.')
        if self.operation == 'submit':
            # A second record for the same exact range must fail before its POST.
            self._save({'reservation': self._range_key_value()})
            self.flush(['reservation'])
        result = review_values(self, 'review', False, False)
        now = fields.Datetime.now()
        try:
            receipt = paid_request(self.env, 'Bulk Export', self.id, proposal['digest'], lambda: jobs.apply(self, api))
        except (UserError, KeyError, TypeError, ValueError, AttributeError) as exc:
            if rejection(exc):
                raise UserError('Twilio rejected the change (%s). Nothing was changed. Correct it and review it again.'
                                % rejection(exc)) from None
            result.update(uncertain=now, result='Unconfirmed. Check Twilio before retrying.')
            if self.operation == 'submit':
                result['state'] = 'uncertain'
        else:
            if receipt.get('rejected'):
                self._save(dict(result, reservation=False, result='Twilio rejected the export (%s). Nothing was created.'
                                                                  % receipt['rejected']))
                return reload_form()
            result.update(receipt, result='Accepted by Twilio')
            if self.operation in ('submit', 'cancel'):
                result['checked'] = now
            if receipt.get('state') in FINAL:
                result['reservation'] = False
        self._save(result)
        return reload_form()

    def action_files(self):
        days = files.inventory(self._api(), self.resource)
        selected = str(self.file_day) if self.file_day else ''
        items = ['%s · %s bytes · %s' % (day, format(row['size'], ','), row['created'])
                 for day, row in sorted(days.items(), reverse=True)]
        values = dict(files_checked=fields.Datetime.now(), inventory=days,
                      available='\n'.join(items) or 'No generated files available')
        if selected not in days:
            values['file_day'] = max(days, default=False)
        if selected not in days or days[selected] != (self.inventory or {}).get(selected):
            values.update(compared=False, comparison=False)
        self._save(values)
        return reload_form()

    def _selected(self):
        self._account()
        if not self.env['connect.settings'].get_param('twilio_read_bulk_files'):
            raise AccessError('Account-wide file access is disabled.')
        day = str(self.file_day)
        entry = (self.inventory or {}).get(day)
        if not entry:
            raise UserError('Refresh available days and choose a file from the list.')
        return day, entry, revision(self.id, self.env.uid, self.account_sid, self.resource, day, entry)

    def action_download(self):
        day, _, digest = self._selected()
        return {'type': 'ir.actions.act_url', 'target': 'download',
                'url': '/twilio/export/%d/%s/%s' % (self.id, day, digest)}

    def _download(self, day, digest):
        selected, info, current = self._selected()
        if selected != day or current != digest:
            raise AccessError('This export selection has changed.')
        data = files.read_day(self._api(), self.resource, selected, info)
        for _row in files.records(data, self.resource, self.account_sid):
            pass
        return data, '%s-%s.json.gz' % (self.resource, selected)

    def action_compare(self):
        day, info, _digest = self._selected()
        if self.resource not in ('Calls', 'Messages'):
            raise UserError('Select a call or message log for comparison.')
        data = files.read_day(self._api(), self.resource, day, info)
        self._save(dict(comparison=files.compare(self, data), compared=fields.Datetime.now()))
        return reload_form()


class Settings(models.Model):
    _inherit = 'connect.settings'

    twilio_manage_bulk_exports = fields.Boolean('Allow bulk export changes', groups=ADMIN, copy=False)
    twilio_read_bulk_files = fields.Boolean('Read account-wide export files', groups=ADMIN, copy=False)

    def write(self, vals):
        if any(key in vals and any(row[key] != vals[key] for row in self) for key in ('account_sid', 'twilio_region')):
            vals = dict(vals, twilio_manage_bulk_exports=False, twilio_read_bulk_files=False)
        return super().write(vals)
