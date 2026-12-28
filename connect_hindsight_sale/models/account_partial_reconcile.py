from odoo import api, models


class AccountPartialReconcile(models.Model):
    _inherit = "account.partial.reconcile"

    @api.model_create_multi
    def create(self, vals_list):
        records = super().create(vals_list)
        if self.env["connect.hindsight.mixin"]._memory_enabled():
            with self.env["connect.hindsight.sale.mixin"]._memory_sale_guard("payment"):
                # Sudo: the author may not read everything an event describes.
                records.sudo()._memory_sale_emit_payment_events()
        return records

    def _memory_sale_payment_lines(self):
        """Return the (invoice line, payment line) pair of this reconcile, or
        False when it does not settle an invoice with a payment."""
        self.ensure_one()
        mixin = self.env["connect.hindsight.sale.mixin"]
        lines = self.debit_move_id | self.credit_move_id
        # Drafts can be matched too. Posting them emits the event.
        if any(line.parent_state != "posted" for line in lines):
            return False
        invoice_line = lines.filtered(
            lambda line: mixin._memory_sale_document_label(line.move_id))
        # A credit note offset is not a payment.
        if len(invoice_line) != 1:
            return False
        payment_line = lines - invoice_line
        # Money moves through a bank, cash or credit card journal. Exchange
        # differences, cash basis taxes and write-offs use other journals.
        if payment_line.journal_id.type not in ("bank", "cash", "credit"):
            # Before Odoo 20 the Point of Sale booked payments of invoiced orders in
            # its own journal. Upgraded databases still have those entries.
            move = payment_line.move_id
            if "pos_payment_ids" not in move._fields or not move.pos_payment_ids:
                return False
        return invoice_line, payment_line

    def _memory_sale_paid_amount(self, payment_line, amount, currency):
        """The part of the matched `amount` that is money paid. The matched line
        of a payment also carries its early payment discount or write-off."""
        self.ensure_one()
        payment = payment_line.payment_id
        settled = abs(payment_line.amount_currency)
        if not payment or payment.currency_id.compare_amounts(payment.amount, settled) >= 0:
            return amount
        # A payment of several invoices shares the deduction between them.
        return currency.round(amount * payment.amount / settled)

    def _memory_sale_emit_payment_events(self):
        mixin = self.env["connect.hindsight.sale.mixin"]
        for partial in self:
            pair = partial._memory_sale_payment_lines()
            if not pair:
                continue
            invoice = pair[0].move_id
            partner = invoice.partner_id
            if not mixin._memory_sale_should_capture(partner):
                continue
            role = "vendor" if invoice.move_type.startswith("in_") else "customer"
            is_refund = "refund" in invoice.move_type
            # Not max_date: that is the invoice's accounting date when it is later.
            pay_date = pair[1].date
            days_late = 0
            # A refund paid out late says nothing about how the partner pays.
            if not is_refund and invoice.invoice_date_due and pay_date \
                    and pay_date > invoice.invoice_date_due:
                days_late = (pay_date - invoice.invoice_date_due).days
            if is_refund:
                verb = "was refunded"
            else:
                verb = "was paid" if role == "vendor" else "received payment"
            late_str = " (%d days late)" % days_late if days_late else ""
            currency = partial.company_currency_id
            amount = partial._memory_sale_paid_amount(pair[1], partial.amount, currency)
            deducted = currency.round(partial.amount - amount)
            # The same in the currency of the invoice.
            invoice_currency = pair[0].currency_id
            matched = partial.debit_amount_currency if pair[0] == partial.debit_move_id \
                else partial.credit_amount_currency
            invoice_amount = partial._memory_sale_paid_amount(pair[1], matched, invoice_currency)
            # Without this the invoice would seem to be paid only in part.
            deducted_str = "; another %s was a discount or write-off" % (
                mixin._memory_sale_format_both(
                    deducted, currency, matched - invoice_amount, invoice_currency)
            ) if deducted else ""
            text = "%s %s (%s) %s %s on %s%s%s." % (
                mixin._memory_sale_document_label(invoice), invoice.name or "",
                partner.display_name, verb,
                mixin._memory_sale_format_both(
                    amount, currency, invoice_amount, invoice_currency),
                pay_date, late_str, deducted_str)
            tags = mixin._memory_sale_base_tags(
                "account", role, partner.commercial_partner_id.id) \
                + ["kind:payment", "via:account.partial.reconcile",
                   "res:account.partial.reconcile-%s" % partial.id]
            if days_late:
                tags.append("signal:late_payment")
            dedup_key = "account.partial.reconcile-%s" % partial.id
            envelope = mixin._memory_sale_build(
                domain="account", kind="lifecycle",
                scope=mixin._memory_sale_scope(invoice, partner),
                source=mixin._memory_sale_source(partial),
                text=text, tags=tags, sensitivity="financial",
                dedup_key=dedup_key,
                data={"amount": amount,
                      "company_currency": currency.name,
                      "invoice_amount": invoice_amount,
                      "invoice_currency": invoice_currency.name,
                      "payment_date": pay_date.isoformat() if pay_date else None,
                      "days_late": days_late,
                      "invoice_ref": invoice.name,
                      "invoice_id": invoice.id})
            # A corrected invoice is posted again with the same payment.
            envelope["content_hash"] = mixin._memory_sale_repost_hash(
                dedup_key, text, partner.commercial_partner_id)
            self.env["connect.hindsight.mixin"]._memory_emit(envelope)
