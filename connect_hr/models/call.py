import logging

from psycopg2.extensions import TransactionRollbackError

from odoo import api, fields, models
from odoo.exceptions import AccessError, ValidationError

from odoo.addons.connect.models.settings import debug

logger = logging.getLogger(__name__)

LINK_FIELDS = {'employee', 'employee_unlinked'}


class HrCall(models.Model):
    _inherit = 'connect.call'

    employee = fields.Many2one('hr.employee', ondelete='set null', tracking=True)
    # Later call events must not restore a link that somebody removed.
    employee_unlinked = fields.Boolean(copy=False, readonly=True)
    ref = fields.Reference(selection_add=[('hr.employee', 'Employee')])

    @api.depends('employee')
    def _get_ref(self):
        for rec in self:
            if rec.employee:
                rec.ref = 'hr.employee,{}'.format(rec.employee.id)
            else:
                super(HrCall, rec)._get_ref()

    def _can_set_employee(self):
        # Not a constraint: Odoo 19 runs constraints as superuser.
        return self.env.su or self.env.user.has_group('connect.group_admin')

    @api.model_create_multi
    def create(self, vals_list):
        if not self._can_set_employee():
            # Set the values: a missing one would be taken from default_employee in the context.
            vals_list = [dict(vals, **dict.fromkeys(LINK_FIELDS, False)) for vals in vals_list]
        return super().create(vals_list)

    def write(self, vals):
        if LINK_FIELDS & vals.keys() and not self._can_set_employee():
            raise AccessError('Only Connect administrators can change the employee link.')
        if 'employee' in vals:
            vals = dict(vals, employee_unlinked=not vals['employee'])
        return super().write(vals)

    def _mail_track(self, tracked_fields, initial_values):
        # Odoo names the old employee with the rights of the user who removed it.
        # An administrator may unlink an employee of a company they cannot access.
        if initial_values.get('employee'):
            initial_values = dict(initial_values, employee=initial_values['employee'].sudo())
        return super()._mail_track(tracked_fields, initial_values)

    def _match_call_records(self):
        super()._match_call_records()
        try:
            # A failed query must not abort the transaction that logs the call.
            with self.env.cr.savepoint():
                self._match_employee()
        except TransactionRollbackError:
            # Odoo retries the whole event in a fresh transaction.
            raise
        except Exception:
            logger.exception('HR call matching error:')

    def _match_employee(self):
        self.ensure_one()
        if self.employee or self.employee_unlinked:
            return
        employee = self._get_origin_employee()
        number = self._get_contact_number()
        if number and not employee:
            employee = self._routed_business_model('hr.employee').get_employee_by_number(number)
        if employee:
            debug(self, 'Call {} assign employee <{}> "{}"'.format(
                self.id, employee.id, employee.name))
            self.employee = employee

    def _get_origin_employee(self):
        """Return the employee a click-to-call started from, if this call may use it."""
        self.ensure_one()
        employees = self.env['hr.employee']
        origin = self._get_origin_record()
        if not origin or origin._name != 'hr.employee':
            return employees
        return origin if self._is_employee_allowed(origin) else employees

    def _is_employee_allowed(self, employee):
        """Check an employee against the company that owns this call."""
        self.ensure_one()
        company = self.sudo().routing_company_id
        return not company or not employee or employee.sudo().company_id == company

    @api.constrains('employee', 'routing_company_id')
    def _check_employee_company(self):
        for call in self:
            if not call._is_employee_allowed(call.employee):
                raise ValidationError('Select an employee of the company that owns this call.')

    def unlink_employee(self):
        self.ensure_one()
        self.employee = False

    def get_widget_fields(self):
        fields = super().get_widget_fields()
        fields.append('employee')
        return fields

    def _get_registration_targets(self):
        targets = super()._get_registration_targets()
        record = self.employee
        if record:
            targets.append(record)
        return targets
