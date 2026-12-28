import uuid
from datetime import datetime

from odoo import api, models


class SaleOrder(models.Model):
    _inherit = "sale.order"

    # Locking a confirmed order moves it from "sale" to "done", unlocking
    # moves it back.
    _MEMORY_SALE_CONFIRMED_STATES = ("sale", "done")
    _MEMORY_SALE_TRACKED_SCALARS = (
        "amount_total", "amount_untaxed", "currency_id",
        "date_order", "validity_date", "commitment_date", "partner_shipping_id",
    )
    _MEMORY_SALE_TRACKED_LINE_FIELDS = (
        "product_uom_qty", "price_unit", "discount", "price_subtotal",
    )

    # ------------------------------------------------------------------
    # create -> "created" event
    # ------------------------------------------------------------------
    @api.model_create_multi
    def create(self, vals_list):
        orders = super().create(vals_list)
        if self.env["connect.hindsight.mixin"]._memory_enabled():
            with self.env["connect.hindsight.sale.mixin"]._memory_sale_guard("sale create"):
                # Sudo: the author may not read everything an event describes.
                orders.sudo()._memory_sale_capture_created()
        return orders

    def _memory_sale_capture_created(self):
        mixin = self.env["connect.hindsight.sale.mixin"]
        for order in self:
            partner = order.partner_id
            if not mixin._memory_sale_should_capture(partner):
                continue
            lines = self._memory_sale_line_summary(order)
            products = order.order_line.filtered(lambda line: not line.display_type)
            scope = mixin._memory_sale_scope(order, partner)
            source = mixin._memory_sale_source(order)
            text = "%s created for %s: %s" % (
                order.name or "Draft order", partner.display_name,
                ", ".join(
                    "%s x %s" % (mixin._memory_sale_format_qty(ln.product_uom_qty),
                                 self._memory_sale_product_label(ln))
                    for ln in products) or "no lines")
            tags = mixin._memory_sale_base_tags("sale", "customer", partner.commercial_partner_id.id) \
                + ["stage:%s" % order.state, "via:sale.order", "res:sale.order-%s" % order.id]
            envelope = mixin._memory_sale_build(
                domain="sale", kind="created", scope=scope, source=source,
                text=text, tags=tags, sensitivity="financial",
                dedup_key="sale.order-%s@created" % order.id,
                data={"amount_total": order.amount_total,
                      "currency": order.currency_id.name,
                      "lines": lines})
            self.env["connect.hindsight.mixin"]._memory_emit(envelope)
            if order._memory_sale_is_confirmed():
                # Imported or generated orders can start out confirmed.
                order._memory_sale_lifecycle("confirmed")

    @api.model
    def _memory_sale_line_uom(self, line):
        return line.product_uom_id if "product_uom_id" in line._fields else line.product_uom

    @api.model
    def _memory_sale_product_label(self, line):
        """Product name for event texts. The engine reads only the text, so a
        unit other than the product's own, such as a pack, belongs in it."""
        label = line.product_id.display_name or line.name or ""
        uom = self._memory_sale_line_uom(line)
        if line.product_id and uom and uom != line.product_id.uom_id:
            label = "%s (%s)" % (label, uom.name)
        return label

    @api.model
    def _memory_sale_line_summary(self, order):
        lines = []
        # Sections and notes carry no product.
        for ln in order.order_line.filtered(lambda line: not line.display_type):
            lines.append({
                "product": ln.product_id.display_name or ln.name or "",
                "qty": ln.product_uom_qty,
                "uom": self._memory_sale_line_uom(ln).name or "",
                "price_unit": ln.price_unit,
                "discount": ln.discount,
                "subtotal": ln.price_subtotal,
            })
        return lines

    # ------------------------------------------------------------------
    # write -> lifecycle (confirm/cancel/lock) + state_change
    # ------------------------------------------------------------------
    def _memory_sale_is_confirmed(self):
        self.ensure_one()
        return self.state in self._MEMORY_SALE_CONFIRMED_STATES

    def write(self, vals):
        mixin = self.env["connect.hindsight.sale.mixin"]
        before = {}
        if self._memory_sale_is_watched(vals):
            # The write overwrites the old values, so read them first.
            with mixin._memory_sale_guard("sale write snapshot"):
                # Sudo: the author may not read everything an event describes.
                before = self.sudo()._memory_sale_snapshot()
        result = super().write(vals)
        if before:
            with mixin._memory_sale_guard("sale write"):
                self.sudo()._memory_sale_capture_changes(before)
        return result

    def _memory_sale_is_watched(self, vals):
        """Whether writing `vals` can produce an event."""
        transition = "state" in vals
        edit = "order_line" in vals or any(
            fname in vals for fname in self._MEMORY_SALE_TRACKED_SCALARS)
        if not (transition or edit) \
                or not self.env["connect.hindsight.mixin"]._memory_enabled():
            return False
        # Edits count only once the order is confirmed.
        return transition or any(
            order._memory_sale_is_confirmed() for order in self.sudo())

    def _memory_sale_snapshot(self):
        """Values needed to describe a change, keyed by order ID."""
        snapshot = {}
        for order in self:
            values = {"state": order.state}
            if order._memory_sale_is_confirmed():
                values["scalars"] = order._memory_sale_scalar_values()
                values["record_ids"] = order._memory_sale_record_ids()
                values["lines"] = order._memory_sale_line_values()
            snapshot[order.id] = values
        return snapshot

    def _memory_sale_scalar_values(self):
        self.ensure_one()
        values = {}
        for fname in self._MEMORY_SALE_TRACKED_SCALARS:
            value = self[fname]
            if isinstance(value, models.BaseModel):
                value = value.display_name
            elif isinstance(value, datetime):
                # Odoo shows local time. Name the zone of the stored value.
                value = "%s UTC" % value
            # An empty field reads as False, a zero amount is a real value.
            values[fname] = None if value is None or value is False else str(value)
        return values

    def _memory_sale_record_ids(self):
        """IDs of the tracked records. Different ones can share a name, such
        as two unnamed delivery addresses of a company."""
        self.ensure_one()
        return {fname: self[fname].id for fname in self._MEMORY_SALE_TRACKED_SCALARS
                if isinstance(self[fname], models.BaseModel)}

    def _memory_sale_line_values(self):
        self.ensure_one()
        return {
            line.id: dict(
                {fname: line[fname] for fname in self._MEMORY_SALE_TRACKED_LINE_FIELDS},
                product=self._memory_sale_product_label(line))
            for line in self.order_line if not line.display_type
        }

    def _memory_sale_capture_changes(self, before):
        for order in self:
            old = before.get(order.id)
            if not old:
                continue
            confirmed = order._memory_sale_is_confirmed()
            was_confirmed = old["state"] in self._MEMORY_SALE_CONFIRMED_STATES
            if order.state != old["state"]:
                if confirmed and not was_confirmed:
                    order._memory_sale_lifecycle("confirmed")
                elif order.state == "cancel":
                    order._memory_sale_lifecycle("cancelled")
                if order.state == "done":
                    order._memory_sale_lifecycle("locked")
            if confirmed and was_confirmed:
                order._memory_sale_state_change(old)

    def _memory_sale_lifecycle(self, label):
        mixin = self.env["connect.hindsight.sale.mixin"]
        for order in self:
            partner = order.partner_id
            if not mixin._memory_sale_should_capture(partner):
                continue
            incoterm = ""
            if "incoterm" in order._fields and order.incoterm:
                incoterm = ", %s" % order.incoterm.display_name
            text = "Sale order %s %s for %s: %s%s." % (
                order.name or "", label, partner.display_name,
                mixin._memory_sale_format_amount(order.amount_total, order.currency_id),
                incoterm)
            tags = mixin._memory_sale_base_tags(
                "sale", "customer", partner.commercial_partner_id.id) \
                + ["outcome:%s" % label, "via:sale.order", "res:sale.order-%s" % order.id]
            envelope = mixin._memory_sale_build(
                domain="sale", kind="lifecycle",
                scope=mixin._memory_sale_scope(order, partner),
                source=mixin._memory_sale_source(order),
                text=text, tags=tags, sensitivity="financial",
                dedup_key=order._memory_sale_lifecycle_key(label),
                data={"amount_total": order.amount_total,
                      "currency": order.currency_id.name})
            self.env["connect.hindsight.mixin"]._memory_emit(envelope)

    def _memory_sale_lifecycle_key(self, label):
        """An order can be cancelled, reset and confirmed again. Number the
        repeated transitions, or the outbox would drop them as duplicates."""
        self.ensure_one()
        key = "sale.order-%s@%s" % (self.id, label)
        # Sudo: the outbox is not readable by every sales user.
        count = self.env["connect.hindsight.outbox"].sudo().search_count([
            ("res_model", "=", self._name), ("res_id", "=", self.id),
            "|", ("dedup_key", "=", key), ("dedup_key", "=like", key + "-%")])
        return "%s-%s" % (key, count + 1) if count else key

    def _memory_sale_state_change(self, old):
        self.ensure_one()
        if not self.env["connect.hindsight.sale.mixin"]._memory_sale_should_capture(
                self.partner_id):
            return
        diff = {}
        record_ids = self._memory_sale_record_ids()
        for fname, new in self._memory_sale_scalar_values().items():
            previous = old["scalars"][fname]
            old_id, new_id = old["record_ids"].get(fname), record_ids.get(fname)
            if previous != new:
                diff[fname] = [previous, new]
            elif old_id != new_id:
                diff[fname] = ["%s (ID %s)" % (previous, old_id), "%s (ID %s)" % (new, new_id)]
        line_diff = self._memory_sale_diff_lines(old["lines"], self._memory_sale_line_values())
        if line_diff:
            diff["order_line"] = line_diff
        if diff:
            self._memory_sale_emit_state_change(self, diff)

    @api.model
    def _memory_sale_diff_lines(self, old_lines, new_lines):
        out = []
        for line_id, new in new_lines.items():
            old = old_lines.get(line_id)
            if old is None:
                out.append(dict(new, action="line_added", line_id=line_id))
                continue
            changes = {fname: [old[fname], new[fname]]
                       for fname in new if old[fname] != new[fname]}
            if changes:
                out.append({"line_id": line_id, "product": old["product"],
                            "changes": changes})
        for line_id, old in old_lines.items():
            if line_id not in new_lines:
                out.append(dict(old, action="line_deleted", line_id=line_id))
        return out

    def _memory_sale_emit_state_change(self, order, diff):
        mixin = self.env["connect.hindsight.sale.mixin"]
        partner = order.partner_id
        text_parts = []
        for fname, val in diff.items():
            if fname == "order_line":
                continue
            text_parts.append("%s: %s -> %s" % (fname, val[0], val[1]))
        for ld in diff.get("order_line", []):
            if "changes" in ld:
                for f, (old, new) in ld["changes"].items():
                    text_parts.append("%s.%s: %s -> %s" % (ld["product"], f, old, new))
            else:
                text_parts.append("%s: %s x %s" % (
                    ld["action"].replace("_", " "),
                    mixin._memory_sale_format_qty(ld["product_uom_qty"]), ld["product"]))
        text = "Sale order %s (%s) edited: %s" % (
            order.name or "", partner.display_name, "; ".join(text_parts))
        tags = mixin._memory_sale_base_tags("sale", "customer", partner.commercial_partner_id.id) \
            + ["signal:renegotiation", "via:sale.order", "res:sale.order-%s" % order.id]
        envelope = mixin._memory_sale_build(
            domain="sale", kind="state_change",
            scope=mixin._memory_sale_scope(order, partner),
            source=mixin._memory_sale_source(order),
            text=text, tags=tags, sensitivity="financial",
            dedup_key="sale.order-%s@edit-%s" % (
                order.id, uuid.uuid4().hex),
            data={"changes": diff})
        self.env["connect.hindsight.mixin"]._memory_emit(envelope)
