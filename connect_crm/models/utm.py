from odoo import api, fields, models, release
if release.version_info[0] >= 19:
    from odoo.models import Constraint

from odoo.addons.connect.models.res_partner import format_number, strip_number
from odoo.addons.connect.models.settings import MAX_EXTEN_LEN


class CallSource(models.Model):
    _inherit = 'utm.source'

    phone = fields.Char(copy=False)

    if release.version_info[0] >= 19:
        _phone_uniq = Constraint(
            'UNIQUE(phone)', 'This phone number is already used!')
    else:
        _sql_constraints = [
            ('phone_uniq', 'UNIQUE(phone)', 'This phone number is already used!')
        ]

    @api.model
    def _get_source_by_number(self, number):
        """Find a source by its phone, whatever format either number uses."""
        if not number:
            return self.browse()
        source = self.search([('phone', '=', number)], limit=1)
        if source or len(strip_number(number)) <= MAX_EXTEN_LEN:
            return source
        country = self.env.company.country_id.code

        def normalize(value):
            return strip_number(format_number(self, value, country=country))

        wanted = normalize(number)
        return self.search([('phone', '!=', False)], order='id').filtered(
            lambda rec: normalize(rec.phone) == wanted)[:1]
