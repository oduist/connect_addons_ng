from odoo import models, release
from odoo.exceptions import AccessError

if release.version_info[0] >= 19:
    from odoo.fields import Domain
else:
    from odoo.osv import expression


def _intersect(base, restriction):
    if release.version_info[0] >= 19:
        return Domain.AND([base, restriction])
    return expression.AND([base, restriction])


def _readable(records, relation, domain=None):
    """Apply the related model's read access before Odoo evaluates in sudo."""
    records = records.with_context(active_test=False)
    try:
        # 16.0 has no "any" domain. Resolve the permitted IDs as the reader.
        return (relation, 'in', records.search(domain or []).ids)
    except AccessError:
        return (relation, 'in', [])


class IrRule(models.Model):
    _inherit = 'ir.rule'

    def _compute_domain(self, model_name, mode='read'):
        domain = super()._compute_domain(model_name, mode)
        if self.env.su:
            return domain
        if model_name == 'connect.call':
            return _intersect(domain, [
                '|', ('telnyx_ai_fallback_company', '=', False),
                '&', ('telnyx_ai_fallback_company', 'in', self.env.companies.ids),
                '|', ('partner', '=', False), _readable(self.env['res.partner'], 'partner'),
            ])
        if model_name == 'connect.recording':
            # A dotted domain requires a linked call. Keep ordinary standalone
            # recordings under the core rules, but never lose AI call protection
            # when its call is deleted (the relation uses ondelete='set null').
            return _intersect(domain, [
                '|', '&', ('call', '=', False), ('source', '!=', 'telnyx-ai'),
                '&', ('call', '!=', False),
                '|', ('call.telnyx_ai_fallback_company', '=', False),
                _readable(self.env['connect.call'], 'call', [('telnyx_ai_fallback_company', '!=', False)]),
            ])
        return domain
