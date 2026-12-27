from odoo import _ as translate
from odoo import models


class Partner(models.Model):
    _inherit = 'res.partner'

    def _connect_document_types(self):
        types = super()._connect_document_types()
        types['applicants'] = {
            'model': 'hr.applicant', 'sequence': 80,
            'label': translate('Applications'), 'create': translate('New application'),
            'context': {'default_partner_name': self.name},
        }
        return types
