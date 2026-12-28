import logging

from odoo import api, models, tools

_logger = logging.getLogger(__name__)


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

    @api.model
    def _memory_history_envelopes(self, message):
        """Envelopes for one historical message, or [] when it is not customer
        correspondence. A message that cannot be read is logged and skipped,
        so it never blocks the rest of a backfill.

        Sudo: the callers decide which messages may be replayed."""
        message = message.sudo()
        try:
            with self.env.cr.savepoint():
                if message.model not in self.env:
                    return []
                record = self.env[message.model].sudo().browse(message.res_id)
                if not record or not record.exists() \
                        or not hasattr(record, "_memory_targets") \
                        or not record._memory_should_capture(message):
                    return []
                envelopes = [record._memory_build_envelope(message, target)
                             for target in record._memory_targets(message)]
                return [envelope for envelope in envelopes if envelope]
        except Exception:
            _logger.exception("memory: cannot replay message %s", message.id)
            return []
