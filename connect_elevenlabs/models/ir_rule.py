from odoo import models
from odoo.exceptions import AccessError
from odoo.fields import Domain


class RestrictedConversation(models.Model):
    _inherit = 'connect.elevenlabs_conversation'

    def _access_domain(self, operation):
        domain = super()._access_domain(operation)
        if self.env.su:
            return domain
        company = Domain('company_id', 'in', self.env.companies.ids)
        if not self.env.user.has_group('connect.group_admin'):
            # A dotted domain can be evaluated under sudo. Construct each
            # subquery as the reader so custom rules on the ledger apply too.
            def visible(model):
                try:
                    return self.env[model].with_context(active_test=False)._search([])
                except AccessError:
                    return []

            company &= (Domain('call', 'in', visible('connect.call'))
                        | Domain('message', 'in', visible('connect.message')))
        return domain & company
