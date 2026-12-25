from odoo import _ as translate
from odoo import models


class Partner(models.Model):
    _inherit = 'res.partner'

    def _connect_document_types(self):
        types = super()._connect_document_types()
        types['sales']['domain'] = [('is_subscription', '=', False)]
        types['subscriptions'] = {
            'model': 'sale.order', 'sequence': 40,
            'label': translate('Subscriptions'), 'create': translate('New subscription'),
            'domain': [('is_subscription', '=', True)],
            'context': {'default_subscription_state': '1_draft'},
        }
        return types
