from odoo import api, models, tools


class MemoryMixin(models.AbstractModel):
    """Reusable helpers for building and emitting memory events. Domain modules
    (memory_crm, memory_sale, ...) use these to keep capture logic DRY."""

    _name = "connect.hindsight.mixin"
    _description = "Memory event helpers"

    @api.model
    def _memory_scope_for_partner(self, partner):
        """Return (scope dict, commercial partner) for a partner.

        Memory is aggregated by commercial_partner_id (the company); a specific
        contact is carried as partner_id."""
        empty = self.env["res.partner"]
        if not partner:
            return {}, empty
        commercial = partner.commercial_partner_id or partner
        scope = {
            "commercial_partner_id": commercial.id,
            "commercial_partner_name": commercial.display_name,
        }
        if partner != commercial:
            scope["partner_id"] = partner.id
            scope["partner_name"] = partner.display_name
        return scope, commercial

    @api.model
    def _memory_clean_body(self, html_body):
        if not html_body:
            return ""
        return tools.html2plaintext(html_body).strip()

    @api.model
    def _memory_enabled(self):
        """Master capture switch. Single source of truth for the base module
        and every domain module (memory_sale, memory_crm, ...)."""
        return bool(self.env["connect.settings"].sudo().get_param(
            "memory_enabled"))

    @api.model
    def _memory_emit(self, envelope):
        """Enqueue an event when capture is enabled."""
        if not self._memory_enabled():
            return self.env["connect.hindsight.outbox"]
        return self.env["connect.hindsight.outbox"]._enqueue(envelope)
