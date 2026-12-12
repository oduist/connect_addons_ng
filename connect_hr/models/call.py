import logging

from odoo import api, fields, models
from odoo.exceptions import AccessError

from odoo.addons.connect.models.settings import debug

logger = logging.getLogger(__name__)


class HrCall(models.Model):
    _inherit = 'connect.call'

    employee = fields.Many2one('hr.employee', ondelete='set null', tracking=True)
    employee_unlinked = fields.Boolean(copy=False)
    ref = fields.Reference(selection_add=[('hr.employee', 'Employee')])

    @api.depends('employee')
    def _get_ref(self):
        for rec in self:
            if rec.employee:
                rec.ref = 'hr.employee,{}'.format(rec.employee.id)
            else:
                super(HrCall, rec)._get_ref()

    def _match_call_records(self):
        super()._match_call_records()
        if not self.env['oduist.license'].check_license('connect_hr', silent=True):
            return
        call = self
        try:
            if not call.employee_unlinked and not call.employee:
                number = call.caller if call.direction == 'incoming' else call.called
                employee = self.env['hr.employee'].get_employee_by_number(number)
                if employee:
                    debug(self, 'Call {} assign employee <{}> "{}"'.format(
                        call.id, employee.id, employee.name))
                    call.employee = employee
        except Exception:
            logger.exception('HR call matching error:')

    @api.constrains('employee', 'employee_unlinked')
    def _check_employee_assignment(self):
        if not self.env.su and not self.env.user.has_group('connect.group_admin'):
            raise AccessError('Only Connect administrators can change the employee link.')

    def unlink_employee(self):
        self.ensure_one()
        self.write({'employee': False, 'employee_unlinked': True})

    def get_widget_fields(self):
        fields = super().get_widget_fields()
        fields.append('employee')
        return fields

    def _get_registration_targets(self):
        targets = super()._get_registration_targets()
        if not self.env['oduist.license'].check_license('connect_hr', silent=True):
            return targets
        record = self.employee
        if record:
            targets.append(record)
        return targets
