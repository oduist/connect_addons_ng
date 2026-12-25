from odoo import _ as translate
from odoo import models


class Partner(models.Model):
    _inherit = 'res.partner'

    def _connect_document_types(self):
        types = super()._connect_document_types()
        types['employees'] = {
            'model': 'hr.employee', 'sequence': 70,
            'label': translate('Employees'),
            'link': 'work_contact_id',
        }
        return types
