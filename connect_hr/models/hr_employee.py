from odoo.addons.connect.compat import group_rows
import logging
import re

from odoo import api, fields, models

from odoo.addons.connect.models.settings import debug, MAX_EXTEN_LEN
from odoo.addons.connect.models.res_partner import format_number, strip_number

logger = logging.getLogger(__name__)

CALL_FIELDS = ('connect_calls', 'connect_calls_count')
NUMBER_SEPARATORS = re.compile(r'[\s().\-]')
NATIONAL_NUMBER = re.compile(r'0(?!0)')


class HrEmployee(models.Model):
    _inherit = 'hr.employee'

    # Users without HR access read employees through hr.employee.public. A field
    # that is missing there needs groups, or prefetching any employee fails.
    connect_calls = fields.One2many(
        'connect.call', 'employee', groups='hr.group_hr_user')
    connect_calls_count = fields.Integer(
        compute='_get_connect_calls_count', string='Calls',
        groups='hr.group_hr_user',
    )
    phone_normalized = fields.Char(
        compute='_get_phone_normalized', index=True, store=True,
        groups='hr.group_hr_user,connect.group_webhook',
    )
    mobile_normalized = fields.Char(
        compute='_get_phone_normalized', index=True, store=True,
        groups='hr.group_hr_user,connect.group_webhook',
    )

    @api.model
    def check_field_access_rights(self, operation, field_names):
        # Field groups are alternatives, but calls need HR and Connect access.
        # HR users without a Connect role must still be able to read whole employees.
        result = super().check_field_access_rights(operation, field_names)
        if self.env.su or self.env.user.has_group('connect.group_user'):
            return result
        return [name for name in result if name not in CALL_FIELDS]

    @api.depends('connect_calls')
    @api.depends_context('uid')
    def _get_connect_calls_count(self):
        counts = dict(group_rows(self.env['connect.call'],
            [('employee', 'in', self.ids)], ['employee'], ['__count']))
        for rec in self:
            rec.connect_calls_count = counts.get(rec._origin, 0)

    @api.depends('work_phone', 'mobile_phone', 'company_id.country_id')
    def _get_phone_normalized(self):
        for rec in self:
            country = (rec.company_id or self.env.company).country_id.code
            rec.phone_normalized = self._connect_normalize_phone(rec.work_phone, country)
            rec.mobile_normalized = self._connect_normalize_phone(rec.mobile_phone, country)

    @api.model
    def _connect_normalize_phone(self, number, country):
        """Return one comparable form of a number, even if phone formatting is off."""
        if not number:
            return False
        if not self.env['connect.settings'].sudo().get_param('disable_phone_format'):
            number = format_number(self, number, country)
        number = NUMBER_SEPARATORS.sub('', number)
        # A national number that was not converted keeps its leading zero.
        # Without it, it would look like a number of another country.
        return number if NATIONAL_NUMBER.match(number) else '+{}'.format(strip_number(number))

    def _search_employee_by_number(self, number):
        found = self.search(
            [('company_id', '=', self.env.company.id),
             '|', ('phone_normalized', '=', number), ('mobile_normalized', '=', number)],
            order='id desc',
        )
        debug(self, 'Number {} belongs to employees: {}'.format(number, found.mapped('id')))
        return found[:1]

    def get_employee_by_number(self, number, country=None):
        compact = NUMBER_SEPARATORS.sub('', number or '')
        digits = strip_number(compact)
        # Skip extensions and names such as "anonymous".
        if not digits.isdigit() or len(digits) <= MAX_EXTEN_LEN:
            return self.env['hr.employee']
        candidates = [self._connect_normalize_phone(
            number, country or self.env.company.country_id.code)]
        if not NATIONAL_NUMBER.match(compact):
            # Providers can send an international number without the plus sign.
            candidates.append('+{}'.format(digits))
        for candidate in dict.fromkeys(candidates):
            employee = self._search_employee_by_number(candidate)
            if employee:
                return employee
        return self.env['hr.employee']
