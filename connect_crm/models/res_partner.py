from odoo import _ as translate
from odoo import models


class Partner(models.Model):
    _inherit = 'res.partner'

    def _connect_document_types(self):
        types = super()._connect_document_types()
        types['crm'] = {
            'model': 'crm.lead', 'sequence': 10,
            'label': translate('CRM'), 'create': translate('New opportunity'),
            'context': {'default_type': 'opportunity'},
        }
        return types
