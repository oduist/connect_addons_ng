from odoo import _
from odoo import models


class Partner(models.Model):
    _inherit = 'res.partner'

    def _connect_document_types(self):
        types = super()._connect_document_types()
        types['crm'] = {
            'model': 'crm.lead', 'sequence': 10,
            'label': _('CRM'), 'create': _('New opportunity'),
            'context': {'default_type': 'opportunity'},
        }
        return types
