import logging

from psycopg2.extensions import TransactionRollbackError

from odoo import api, fields, models
from odoo.exceptions import ValidationError

from odoo.addons.connect.models.settings import debug

logger = logging.getLogger(__name__)


class ProjectCall(models.Model):
    _inherit = 'connect.call'

    task = fields.Many2one('project.task', ondelete='set null', tracking=True)
    project = fields.Many2one('project.project', ondelete='set null', tracking=True)
    # Later call events must not restore a link that somebody removed.
    project_unlinked = fields.Boolean(copy=False, readonly=True)
    ref = fields.Reference(selection_add=[
        ('project.task', 'Task'), ('project.project', 'Project')])

    @api.depends('task', 'project')
    def _get_ref(self):
        for rec in self:
            if rec.task:
                rec.ref = 'project.task,{}'.format(rec.task.id)
            elif rec.project:
                rec.ref = 'project.project,{}'.format(rec.project.id)
            else:
                super(ProjectCall, rec)._get_ref()

    @api.constrains('task', 'project', 'routing_company_id')
    def _check_project_company(self):
        for call in self:
            if not all(map(call._is_project_record_allowed, (call.task, call.project))):
                raise ValidationError('Select a record in the company that owns this call.')

    def _is_project_record_allowed(self, record):
        """Check a task or project against the company that owns this call."""
        self.ensure_one()
        # The user may edit the call without access to its routing company
        # or to the linked record. Only company ids are compared here.
        company = self.sudo().routing_company_id
        record = record.sudo()
        # Projects and tasks without a company are shared.
        return not company or not (record.company_id | record.partner_id.company_id) - company

    def _match_call_records(self):
        super()._match_call_records()
        try:
            # A failed query must not abort the transaction that logs the call.
            with self.env.cr.savepoint():
                self._match_project_records()
        except TransactionRollbackError:
            # Odoo retries the whole event in a fresh transaction.
            raise
        except Exception:
            logger.exception('Project call matching error:')

    def _match_project_records(self):
        self.ensure_one()
        if self.project_unlinked or self.task or self.project:
            return
        origin = self._get_origin_project_record()
        if origin:
            debug(self, 'Call {} assign origin {}'.format(self.id, origin))
            self['task' if origin._name == 'project.task' else 'project'] = origin
            return
        if not self.partner:
            return
        # Matching runs for webhook events, whose user has no project access.
        tasks = self._routed_business_model('project.task').sudo()
        company = tasks.env.company
        domain = [
            ('company_id', 'in', [False, company.id]),
            ('partner_id', '=', self.partner.id),
        ]
        if self.sudo().routing_company_id:
            domain.append(('partner_id.company_id', 'in', [False, company.id]))
        task = tasks.search(domain + [
            # A project without stages has open tasks too. A private task has no
            # stage either, but only its assignees may know about it.
            '|', ('stage_id.fold', '=', False),
            '&', ('stage_id', '=', False), ('project_id', '!=', False),
            ('is_closed', '=', False),
            ('has_template_ancestor', '=', False),
            ('has_project_template', '=', False),
        ], order='id desc', limit=1)
        if task:
            debug(self, 'Call {} assign task <{}> "{}"'.format(self.id, task.id, task.name))
            self.task = task
            return
        project = tasks.env['project.project'].search(
            domain + [('is_template', '=', False)], order='id desc', limit=1)
        if project:
            debug(self, 'Call {} assign project <{}> "{}"'.format(self.id, project.id, project.name))
            self.project = project

    def _get_origin_project_record(self):
        """Return the task or project a click-to-call started from, if this call may use it."""
        self.ensure_one()
        origin = self._get_origin_record()
        if not origin or origin._name not in ('project.task', 'project.project'):
            return None
        # Only its assignees may know about a private task.
        if origin._name == 'project.task' and not origin.project_id:
            return None
        return origin if self._is_project_record_allowed(origin) else None

    @api.model_create_multi
    def create(self, vals_list):
        calls = super().create(vals_list)
        # The link can also come from a context default.
        calls._check_project_access(calls.sudo().task)
        calls._check_project_access(calls.sudo().project)
        return calls

    def write(self, vals):
        for name in ('task', 'project'):
            if vals.get(name):
                record = self.env[self._fields[name].comodel_name].browse(vals[name])
                if any(call[name] != record for call in self.sudo()):
                    self._check_project_access(record)
        if vals.get('task'):
            vals = dict(vals, project=False, project_unlinked=False)
        elif vals.get('project'):
            vals = dict(vals, task=False, project_unlinked=False)
        elif 'task' in vals or 'project' in vals:
            vals = dict(vals, project_unlinked=True)
        return super().write(vals)

    def _check_project_access(self, records):
        # Not a constraint: Odoo 19 runs constraints as superuser. Call events
        # also run as superuser, and their lookup already scopes the record.
        if records and not self.env.su:
            records.with_env(self.env).check_access('read')

    def _mail_track(self, tracked_fields, initial_values):
        # Odoo names the old record with the rights of the user who removed it.
        # A Connect user may unlink a task or project they cannot read.
        names = [name for name in ('task', 'project') if initial_values.get(name)]
        initial_values = dict(initial_values, **{name: initial_values[name].sudo() for name in names})
        return super()._mail_track(tracked_fields, initial_values)

    def create_task_button(self):
        self.ensure_one()
        outgoing = self.direction == 'outgoing'
        party = self.partner.name or (self.called if outgoing else self.caller) or self.env._('Unknown number')
        context = {}
        if not self.task:
            # Only a new task links back. On an existing task the call ID would
            # make a contact created from the form replace the caller.
            context.update({
                'connect_call_id': self.id,
                'connect_task_call_id': self.id,
                'default_partner_id': self.partner.id,
                'default_name': 'Call {} {}'.format('to' if outgoing else 'from', party),
            })
            if self.sudo().routing_company_id:
                tasks = self._routed_business_model('project.task')
                context['allowed_company_ids'] = tasks.env.companies.ids
        return {
            'type': 'ir.actions.act_window',
            'res_model': 'project.task',
            'res_id': self.task.id if self.task else False,
            'name': self.task.name if self.task else 'New Task',
            'view_mode': 'form',
            'target': 'current',
            'context': context,
        }

    def unlink_task(self):
        self.ensure_one()
        self.write({'task': False, 'project': False})

    def get_widget_fields(self):
        fields = super().get_widget_fields()
        fields.append('task')
        fields.append('project')
        return fields

    def _get_registration_targets(self):
        targets = super()._get_registration_targets()
        record = self.task or self.project
        if record:
            # Posting runs as superuser. Resolving the contact must not fail
            # for a user who cannot read a task in a restricted project.
            targets.append(record.sudo())
        return targets
