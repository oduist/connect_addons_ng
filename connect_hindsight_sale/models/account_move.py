from odoo import models


class AccountMove(models.Model):
    _inherit = "account.move"

    def _post(self, soft=True):
        res = super()._post(soft=soft)
        if self.env["connect.hindsight.mixin"]._memory_enabled():
            mixin = self.env["connect.hindsight.sale.mixin"]
            with mixin._memory_sale_guard("invoice post"):
                # Sudo: the author may not read everything an event describes.
                res.sudo().filtered(
                    lambda move: move.state == "posted")._memory_sale_capture_posted()
            with mixin._memory_sale_guard("payment of posted entry"):
                # Odoo can match entries while they are drafts. Their payments
                # count from now on. Sudo: as above.
                res.sudo()._memory_sale_partials()._memory_sale_emit_payment_events()
        return res

    def _memory_sale_capture_posted(self):
        mixin = self.env["connect.hindsight.sale.mixin"]
        for move in self:
            label = mixin._memory_sale_document_label(move)
            if not label:
                continue
            partner = move.partner_id
            if not mixin._memory_sale_should_capture(partner):
                continue
            role = "vendor" if move.move_type.startswith("in_") else "customer"
            due = move.invoice_date_due.isoformat() if move.invoice_date_due else None
            # The label tells the direction. The signed amount is negative for
            # vendor bills and customer credit notes.
            text = "%s %s posted for %s: %s due %s." % (
                label, move.name or "", partner.display_name,
                mixin._memory_sale_format_both(
                    abs(move.amount_total_signed), move.company_id.currency_id,
                    move.amount_total, move.currency_id),
                due or "-")
            tags = mixin._memory_sale_base_tags("account", role, partner.commercial_partner_id.id) \
                + ["move_type:%s" % move.move_type,
                   "via:account.move", "res:account.move-%s" % move.id]
            dedup_key = "account.move-%s@posted" % move.id
            envelope = mixin._memory_sale_build(
                domain="account", kind="lifecycle",
                scope=mixin._memory_sale_scope(move, partner),
                source=mixin._memory_sale_source(move),
                text=text, tags=tags, sensitivity="financial",
                dedup_key=dedup_key,
                data={"move_type": move.move_type,
                      "amount_total": move.amount_total,
                      "currency": move.currency_id.name,
                      "amount_total_signed": move.amount_total_signed,
                      "company_currency": move.company_id.currency_id.name,
                      "invoice_date_due": due,
                      "payment_state": move.payment_state})
            envelope["content_hash"] = mixin._memory_sale_repost_hash(
                dedup_key, text, partner.commercial_partner_id)
            self.env["connect.hindsight.mixin"]._memory_emit(envelope)

    def _memory_sale_partials(self):
        lines = self.line_ids
        return lines.matched_debit_ids | lines.matched_credit_ids

    def _memory_sale_digest_invoices(self):
        """Invoices the customer paid. Refunds and reversed invoices say
        nothing about payment behavior, nor do invoices that were settled
        without a payment: written off, credited in part or zero."""
        return self.filtered(
            lambda move: move.move_type == "out_invoice"
            and move.payment_state != "reversed"
            and move._memory_sale_paid_dates())

    def _memory_sale_paid_dates(self):
        self.ensure_one()
        payments = self.browse()
        for partial in self._memory_sale_partials():
            pair = partial._memory_sale_payment_lines()
            if pair:
                payments |= pair[1].move_id
        dates = payments.mapped("date")
        # Payment methods without an outstanding account post no entry, so
        # there is nothing reconciled before the bank statement. A reconciled
        # one usually has its statement line among the dates above.
        states = ("paid",) if dates else ("paid", "reconciled")
        return dates + self.matched_payment_ids.filtered(
            lambda payment: not payment.move_id
            and payment.state in states).mapped("date")
