from odoo import models


class Partner(models.Model):
    _inherit = 'res.partner'

    def _connect_document_types(self):
        types = super()._connect_document_types()
        types['applicants'] = {
            'bridge': 'connect_hr', 'model': 'hr.applicant', 'sequence': 80,
            'label': self.env._('Applications'), 'create': self.env._('New application'),
            'context': {'default_partner_name': self.name},
        }
        return types
