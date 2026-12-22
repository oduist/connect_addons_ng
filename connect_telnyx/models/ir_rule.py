from odoo import models
from odoo.exceptions import AccessError
from odoo.fields import Domain


class RestrictedCall(models.Model):
    _inherit = 'connect.call'

    def _access_domain(self, operation):
        domain = super()._access_domain(operation)
        if self.env.su:
            return domain
        # Odoo 20 evaluates record-rule predicates in sudo. Build the
        # contact query as the current user before evaluating the rule.
        try:
            partners = self.env['res.partner'].with_context(active_test=False)._search([])
        except AccessError:
            partners = []
        permitted_contact = Domain('partner', '=', False) | Domain('partner', 'in', partners)
        permitted_company = Domain('telnyx_ai_fallback_company', 'in', self.env.companies.ids)
        return domain & (Domain('telnyx_ai_fallback_company', '=', False)
                         | (permitted_company & permitted_contact))


class RestrictedRecording(models.Model):
    _inherit = 'connect.recording'

    def _access_domain(self, operation):
        domain = super()._access_domain(operation)
        if self.env.su:
            return domain
        try:
            calls = self.env['connect.call'].with_context(active_test=False)._search([
                ('telnyx_ai_fallback_company', '!=', False),
            ])
        except AccessError:
            calls = []
        # A dotted domain requires a linked call. Keep ordinary standalone
        # recordings under the core rules, but never lose AI call protection
        # when its call is deleted (the relation uses ondelete='set null').
        standalone = Domain('call', '=', False) & Domain('source', '!=', 'telnyx-ai')
        return domain & (standalone | Domain('call.telnyx_ai_fallback_company', '=', False)
                         | Domain('call', 'in', calls))
