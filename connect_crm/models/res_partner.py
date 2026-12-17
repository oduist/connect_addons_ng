from odoo import models


class Partner(models.Model):
    _inherit = 'res.partner'

    def _connect_document_types(self):
        types = super()._connect_document_types()
        types['crm'] = {
            'bridge': 'connect_crm', 'model': 'crm.lead', 'sequence': 10,
            'label': self.env._('CRM'), 'create': self.env._('New opportunity'),
            'context': {'default_type': 'opportunity'},
        }
        return types
