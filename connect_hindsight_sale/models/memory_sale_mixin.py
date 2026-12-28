import hashlib
import logging
import uuid
from contextlib import contextmanager

from odoo import api, fields, models

from odoo.addons.connect.system_parameters import get_system_param

_logger = logging.getLogger(__name__)

# Documents that produce events, with the name used in the event text.
DOCUMENT_LABELS = {
    "out_invoice": "Invoice",
    "out_refund": "Credit note",
    "in_invoice": "Vendor bill",
    "in_refund": "Vendor credit note",
}


class MemorySaleMixin(models.AbstractModel):
    _name = "connect.hindsight.sale.mixin"
    _description = "Shared envelope builders for memory_sale events"

    @contextmanager
    def _memory_sale_guard(self, what):
        """Run a capture that must never break the business operation."""
        # Errors in pending business writes belong to the caller. Flush them
        # before the savepoint, so only capture errors are swallowed below.
        self.env.flush_all()
        try:
            # The savepoint keeps the transaction usable after an SQL error.
            # A flushing one would also run the caller's precommit hooks here.
            with self.env.cr.savepoint(flush=False):
                yield
        except Exception:
            self.env.transaction.clear()  # drop cached records that were rolled back
            _logger.exception("memory_sale: %s capture failed", what)

    @api.model
    def _memory_sale_document_label(self, move):
        """Event name of an invoice or refund, None for other entries."""
        return DOCUMENT_LABELS.get(move.move_type)

    @api.model
    def _memory_sale_format_amount(self, amount, currency):
        # Not %g: it keeps six digits, 12345.67 would become 12345.7.
        return "%.*f %s" % (currency.decimal_places, amount, currency.name)

    @api.model
    def _memory_sale_format_both(self, amount, company_currency, document_amount, currency):
        """Company currency amount, with the document's own when it differs. The
        rate moves between invoice and payment, so company amounts alone make
        a fully paid foreign currency invoice look paid in part."""
        text = self._memory_sale_format_amount(amount, company_currency)
        if currency != company_currency:
            text += " (%s)" % self._memory_sale_format_amount(document_amount, currency)
        return text

    @api.model
    def _memory_sale_format_qty(self, qty):
        return ("%.6f" % qty).rstrip("0").rstrip(".")

    @api.model
    def _memory_sale_content_hash(self, text):
        digest = hashlib.sha256((text or "").encode("utf-8")).hexdigest()
        return "sha256:" + digest

    @api.model
    def _memory_sale_repost_hash(self, dedup_key, text, commercial):
        """Content hash for an event that replaces the earlier ones of its key.
        A text that returns after a different one (amount 100, 200, then 100
        again) needs a new hash, or the outbox would drop it as a duplicate.
        So does the same text for another customer with the same name."""
        plain = self._memory_sale_content_hash(text)
        # Sudo: the outbox is not readable by every accounting user.
        events = self.env["connect.hindsight.outbox"].sudo().search(
            [("dedup_key", "=", dedup_key)], order="id")
        hashes = events.mapped("content_hash")
        if plain not in hashes:
            return plain
        previous, current = (
            self._memory_sale_content_hash("%s#%d" % (text, count))
            for count in (len(hashes) - 1, len(hashes)))
        if events[-1].commercial_partner_id == commercial and hashes[-1] in (plain, previous):
            return hashes[-1]
        return current

    @api.model
    def _memory_sale_should_capture(self, partner):
        """Single capture gate shared by every memory_sale path: the master
        switch must be on and `partner` must be a real external party (not an
        internal employee, not one of our own companies). Keeps the sale,
        invoice, payment and digest paths consistent."""
        if not partner:
            return False
        if not self.env["connect.hindsight.mixin"]._memory_enabled():
            return False
        return self.env["mail.thread"]._memory_is_external(partner)

    @api.model
    def _memory_sale_base_tags(self, domain, role, commercial_id):
        return [
            "domain:%s" % domain,
            "role:%s" % role,
            "commercial:%s" % commercial_id,
        ]

    @api.model
    def _memory_sale_build(self, *, domain, kind, scope, source, text,
                           tags, sensitivity, dedup_key,
                           facts=None, data=None):
        """Build a memory event envelope dict (schema: 05-event-model.md)."""
        text = text or ""
        return {
            "event_id": str(uuid.uuid4()),
            "event_version": 1,
            "occurred_at": fields.Datetime.now().isoformat() + "Z",
            "source": source,
            "domain": domain,
            "kind": kind,
            "scope": scope,
            "actor": {"type": "system", "ref": "odoo"},
            "text": text,
            "facts": facts or [],
            "data": data or {},
            "tags": tags,
            "sensitivity": sensitivity,
            "dedup_key": dedup_key,
            "content_hash": self._memory_sale_content_hash(text),
        }

    @api.model
    def _memory_sale_scope(self, record, partner):
        """scope dict from a partner (commercial + optional contact)."""
        commercial = partner.commercial_partner_id or partner
        scope = {
            "commercial_partner_id": commercial.id,
            "commercial_partner_name": commercial.display_name,
        }
        if partner != commercial:
            scope["partner_id"] = partner.id
            scope["partner_name"] = partner.display_name
        return scope

    @api.model
    def _memory_sale_source(self, record):
        base_url = get_system_param(self.env, "web.base.url") or ""
        record_name = ""
        if "name" in record._fields and record.name:
            record_name = record.name
        elif hasattr(record, "display_name"):
            record_name = record.display_name or ""
        company_id = record.company_id.id if "company_id" in record._fields and record.company_id \
            else self.env.company.id
        return {
            "system": "odoo",
            "db": self.env.cr.dbname,
            "company_id": company_id,
            "model": record._name,
            "res_id": record.id,
            "record_name": record_name,
            "url": "%s/web#id=%s&model=%s" % (base_url, record.id, record._name),
        }
