from odoo.addons.connect.compat import check_access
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
        if release.version_info[0] >= 19:
            return (relation, 'in', records._search(domain or []))
        # 18's filtered_domain compares a Query to an ID instead of checking
        # membership. A nested domain works in both filtered_domain and SQL.
        check_access(records, 'read')
        rules = records.env['ir.rule']._compute_domain(records._name, 'read')
        return (relation, 'any', _intersect(rules, domain or []))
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
