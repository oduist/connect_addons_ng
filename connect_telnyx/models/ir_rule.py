from odoo import models
from odoo.exceptions import AccessError
from odoo.fields import Domain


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
            permitted_contact = Domain('partner', '=', False) | Domain('partner', 'in', partners)
            permitted_company = Domain('telnyx_ai_fallback_company', 'in', self.env.companies.ids)
            return domain & (Domain('telnyx_ai_fallback_company', '=', False)
                             | (permitted_company & permitted_contact))
        if model_name == 'connect.recording':
            try:
                calls = self.env['connect.call'].with_context(active_test=False)._search([
                    ('telnyx_ai_fallback_company', '!=', False),
                ])
            except AccessError:
                calls = []
            # A dotted domain requires a related call. Unlinked recordings
            # still follow the core recording rules, including ownership.
            return domain & (Domain('call', '=', False)
                             | Domain('call.telnyx_ai_fallback_company', '=', False)
                             | Domain('call', 'in', calls))
        return domain
