from odoo import models, release
from odoo.exceptions import AccessError

if release.version_info[0] >= 19:
    from odoo.fields import Domain
else:
    from odoo.osv import expression


def _intersect(base, restriction):
    """Keep record-rule subqueries in SQL on both ORM versions."""
    if release.version_info[0] >= 19:
        return Domain.AND([base, restriction])
    return expression.AND([base, restriction])


class IrRule(models.Model):
    _inherit = 'ir.rule'

    def _compute_domain(self, model_name, mode='read'):
        domain = super()._compute_domain(model_name, mode)
        if self.env.su:
            return domain
        if model_name == 'connect.call':
            # Odoo 19 evaluates record-rule predicates in sudo. Build the
            # contact query as the current user before evaluating the rule.
            try:
                partners = self.env['res.partner'].with_context(active_test=False)._search([])
            except AccessError:
                partners = []
            return _intersect(domain, [
                '|', ('telnyx_ai_fallback_company', '=', False),
                '&', ('telnyx_ai_fallback_company', 'in', self.env.companies.ids),
                '|', ('partner', '=', False), ('partner', 'in', partners),
            ])
        if model_name == 'connect.recording':
            try:
                calls = self.env['connect.call'].with_context(active_test=False)._search([
                    ('telnyx_ai_fallback_company', '!=', False),
                ])
            except AccessError:
                calls = []
            # A dotted domain requires a linked call. Keep ordinary standalone
            # recordings under the core rules, but never lose AI call protection
            # when its call is deleted (the relation uses ondelete='set null').
            return _intersect(domain, [
                '|', '&', ('call', '=', False), ('source', '!=', 'telnyx-ai'),
                '&', ('call', '!=', False),
                '|', ('call.telnyx_ai_fallback_company', '=', False), ('call', 'in', calls),
            ])
        return domain
