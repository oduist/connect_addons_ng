from odoo import _
from odoo import models


class Partner(models.Model):
    _inherit = 'res.partner'

    def _connect_document_types(self):
        types = super()._connect_document_types()
        types['tickets'] = {
            'model': 'helpdesk.ticket', 'sequence': 20,
            'label': _('Tickets'), 'create': _('New ticket'),
        }
        return types
