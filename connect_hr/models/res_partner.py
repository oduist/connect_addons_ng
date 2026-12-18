from odoo import models


class Partner(models.Model):
    _inherit = 'res.partner'

    def _connect_document_types(self):
        types = super()._connect_document_types()
        types['employees'] = {
            'bridge': 'connect_hr', 'model': 'hr.employee', 'sequence': 70,
            'label': self.env._('Employees'),
            'link': 'work_contact_id',
        }
        return types
