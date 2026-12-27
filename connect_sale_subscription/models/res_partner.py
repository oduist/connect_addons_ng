from odoo import _ as translate
from odoo import models


class Partner(models.Model):
    _inherit = 'res.partner'

    def _connect_document_types(self):
        types = super()._connect_document_types()
        types['subscriptions'] = {
            'model': 'sale.subscription', 'sequence': 40,
            'label': translate('Subscriptions'), 'create': translate('New subscription'),
            'domain': [],
        }
        return types
