from odoo import models, release
from odoo.exceptions import AccessError

if release.version_info[0] >= 19:
    from odoo.fields import Domain
else:
    from odoo.osv import expression


class IrRule(models.Model):
    _inherit = 'ir.rule'

    def _compute_domain(self, model_name, mode='read'):
        domain = super()._compute_domain(model_name, mode)
        if self.env.su or model_name != 'connect.elevenlabs_conversation':
            return domain
        company = [('company_id', 'in', self.env.companies.ids)]
        if not self.env.user.has_group('connect.group_admin'):
            # A dotted domain can be evaluated under sudo. Construct each
            # subquery as the reader so custom rules on the ledger apply too.
            def visible(model):
                try:
                    return self.env[model].with_context(active_test=False)._search([])
                except AccessError:
                    return []

            company += ['|', ('call', 'in', visible('connect.call')), ('message', 'in', visible('connect.message'))]
        if release.version_info[0] >= 19:
            return domain & Domain(company)
        return expression.AND([domain, company])
