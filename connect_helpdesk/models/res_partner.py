from odoo import _ as translate
from odoo import models


class Partner(models.Model):
    _inherit = 'res.partner'

    def _connect_document_types(self):
        types = super()._connect_document_types()
        types['tickets'] = {
            'model': 'helpdesk.ticket', 'sequence': 20,
            'label': translate('Tickets'), 'create': translate('New ticket'),
        }
        return types
