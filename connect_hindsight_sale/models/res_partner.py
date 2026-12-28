from datetime import timedelta

from dateutil.relativedelta import relativedelta

from odoo import api, fields, models
from odoo.addons.connect.models.settings import get_system_param


class ResPartner(models.Model):
    _inherit = "res.partner"

    memory_payment_digest_date = fields.Datetime(
        string="Last Payment Digest", copy=False, index=True,
        help="Cursor: last time the payment-behavior digest was computed for this partner.")

    @api.model
    def _memory_sale_payment_digest(self):
        """Cron-driven: compute payment-behavior observation for a batch of
        commercial partners whose digest is stale (> 7 days old or never run).
        Emits a memory event kind=observation per partner into connect.hindsight.outbox."""
        if not self.env["connect.hindsight.mixin"]._memory_enabled():  # master switch
            return
        months = int(get_system_param(self.env, "connect_hindsight_sale.digest_period_months", "6") or 6)
        min_inv = int(get_system_param(self.env, "connect_hindsight_sale.digest_min_invoices", "3") or 3)
        batch = int(get_system_param(self.env, "connect_hindsight_sale.digest_batch_size", "50") or 50)
        week_ago = fields.Datetime.now() - timedelta(days=7)
        date_from = fields.Date.context_today(self) - relativedelta(months=months)
        # find commercial partners that HAVE paid invoices in the period,
        # then keep only those whose digest cursor is stale
        Move = self.env["account.move"]
        # Reversed invoices offset their credit notes in the total.
        paid_moves = Move.search([
            ("move_type", "in", ("out_invoice", "out_refund")),
            ("state", "=", "posted"),
            ("payment_state", "in", ("paid", "in_payment", "partial", "reversed")),
            ("date", ">=", date_from),
        ])
        partner_ids = set(paid_moves.mapped("commercial_partner_id").ids)
        if not partner_ids:
            return
        thread = self.env["mail.thread"]
        partners = self.browse(list(partner_ids)).filtered(
            lambda p: (not p.memory_payment_digest_date
                       or p.memory_payment_digest_date < week_ago)
            and thread._memory_is_external(p)
        ).sorted(key=lambda p: (p.memory_payment_digest_date or fields.Datetime.from_string("1970-01-01 00:00:00"), p.id))[:batch]
        if not partners:
            return
        mixin = self.env["connect.hindsight.sale.mixin"]
        for partner in partners:
            # One broken partner must not stop the digest for all the others.
            with mixin._memory_sale_guard("payment digest"):
                moves = paid_moves.filtered(lambda move: move.commercial_partner_id == partner)
                for company in moves.company_id:
                    company_moves = moves.filtered(lambda move: move.company_id == company)
                    invoices = company_moves._memory_sale_digest_invoices()
                    if len(invoices) >= max(min_inv, 1):
                        partner._memory_emit_company_digest(company_moves, company, months)
            partner.memory_payment_digest_date = fields.Datetime.now()

    def _memory_emit_company_digest(self, moves, company, months):
        partner = self
        mixin = self.env["connect.hindsight.sale.mixin"]
        company_currency = company.currency_id
        invoices = moves._memory_sale_digest_invoices()
        total = sum(moves.mapped("amount_total_signed"))
        days_late = []          # late payments only, feeds avg/max
        late_invoices = 0       # invoices with at least one late payment
        for inv in invoices:
            inv_late = False
            paid_dates = inv._memory_sale_paid_dates()
            for paid_date in paid_dates:
                if inv.invoice_date_due and paid_date and paid_date > inv.invoice_date_due:
                    days_late.append((paid_date - inv.invoice_date_due).days)
                    inv_late = True
            if inv_late:
                late_invoices += 1
        avg_late = round(sum(days_late) / len(days_late)) if days_late else 0
        max_late = max(days_late) if days_late else 0
        ratio = late_invoices / len(invoices)
        late_pct = round(ratio * 100)
        late_str = ", by %d days on average, max %d" % (avg_late, max_late) if days_late else ""
        text = "%s: %d invoices in %d months (%s). %d%% paid late%s." % (
            partner.display_name, len(invoices), months,
            mixin._memory_sale_format_amount(total, company_currency),
            late_pct, late_str)
        tags = mixin._memory_sale_base_tags("account", "customer", partner.id) \
            + ["kind:digest"]
        if late_invoices:
            tags.append("signal:late_payment")
        envelope = mixin._memory_sale_build(
            domain="account", kind="observation",
            scope={"commercial_partner_id": partner.id,
                   "commercial_partner_name": partner.display_name},
            source={"system": "odoo", "db": self.env.cr.dbname,
                    "model": "connect.hindsight.sale.payment.digest", "company_id": company.id},
            text=text, tags=tags, sensitivity="financial",
            dedup_key="payment-digest-%s-%s-%sW%s" % (
                company.id, partner.id, *fields.Date.context_today(self).isocalendar()[:2]),
            data={"period_months": months,
                  "invoices_count": len(invoices),
                  "total_amount_company_currency": total,
                  "currency": company_currency.name,
                  "avg_days_late": avg_late,
                  "max_days_late": max_late,
                  "late_count": late_invoices,
                  "late_ratio": ratio})
        self.env["connect.hindsight.mixin"]._memory_emit(envelope)
