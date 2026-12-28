from odoo import models


class Partner(models.Model):
    _inherit = 'res.partner'

    def _connect_document_types(self):
        types = super()._connect_document_types()
        types['applicants'] = {
            'model': 'hr.applicant', 'sequence': 80,
            'label': self.env._('Applications'), 'create': self.env._('New application'),
            # Talents are copies of applications kept in a talent pool.
            'domain': [('talent_pool_ids', '=', False)],
            'context': {'default_partner_name': self.name},
        }
        return types
