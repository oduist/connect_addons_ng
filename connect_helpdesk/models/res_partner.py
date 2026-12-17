from odoo import models


class Partner(models.Model):
    _inherit = 'res.partner'

    def _connect_document_types(self):
        types = super()._connect_document_types()
        types['tickets'] = {
            'bridge': 'connect_helpdesk', 'model': 'helpdesk.ticket', 'sequence': 20,
            'label': self.env._('Tickets'), 'create': self.env._('New ticket'),
        }
        return types
