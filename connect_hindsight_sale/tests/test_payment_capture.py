import json
from datetime import date, timedelta
from unittest.mock import patch

from odoo.fields import Command
from odoo.tests import tagged
from odoo.tools import mute_logger

from odoo.addons.sale.tests.common import TestSaleCommon


@tagged("post_install", "-at_install")
class TestPaymentCapture(TestSaleCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env["connect.settings"].sudo().set_param("memory_enabled", True)

    def _payment_events(self, partner):
        out = []
        for row in self.env["connect.hindsight.outbox"].sudo().search([
            ("commercial_partner_id", "=", partner.commercial_partner_id.id),
            ("domain", "=", "account"),
        ]):
            payload = json.loads(row.payload) if row.payload else {}
            if "kind:payment" in payload.get("tags", []):
                out.append(payload)
        return out

    def test_reconcile_payment_emits_payment_event(self):
        move = self.env["account.move"].create({
            "move_type": "out_invoice",
            "partner_id": self.partner.id,
            "invoice_line_ids": [Command.create({
                "product_id": self.product_a.id,
                "price_unit": 1000.0,
                "quantity": 1.0,
            })],
        })
        move.action_post()
        self.env["account.payment.register"].with_context(
            active_model="account.move", active_ids=move.ids
        ).create({})._create_payments()
        events = self._payment_events(self.partner)
        self.assertTrue(events, "reconciliation must emit a payment event")
        self.assertIn("role:customer", events[0]["tags"])

    def _post_document(self, move_type, **values):
        move = self.env["account.move"].create({
            "move_type": move_type,
            "partner_id": self.partner.id,
            "invoice_line_ids": [Command.create({
                "product_id": self.product_a.id,
                "price_unit": 1000.0,
                "quantity": 1.0,
            })],
            **values,
        })
        move.action_post()
        return move

    def test_prepayment_keeps_its_own_date(self):
        paid_on = date.today() - timedelta(days=10)
        payment = self.env["account.payment"].create({
            "payment_type": "inbound",
            "journal_id": self.company_data["default_journal_bank"].id,
            "partner_type": "customer",
            "partner_id": self.partner.id,
            "amount": 100.0,
            "date": paid_on,
        })
        payment.action_post()
        invoice = self._post_document("out_invoice", invoice_date=date.today())
        (payment.move_id.line_ids | invoice.line_ids).filtered(
            lambda line: line.account_id.account_type == "asset_receivable").reconcile()
        event = self._payment_events(self.partner)[0]
        self.assertEqual(event["data"]["payment_date"], paid_on.isoformat())

    def test_late_refund_is_not_a_late_payment(self):
        refund = self._post_document(
            "out_refund",
            invoice_date=date.today() - timedelta(days=40),
            invoice_date_due=date.today() - timedelta(days=30))
        self.env["account.payment.register"].with_context(
            active_model="account.move", active_ids=refund.ids
        ).create({})._create_payments()
        event = self._payment_events(self.partner)[0]
        self.assertIn("was refunded", event["text"])
        self.assertNotIn("signal:late_payment", event["tags"])

    def _reconcile_with_entry(self, invoice, journal, amount):
        """Settle part of the invoice with a manual entry of the journal."""
        receivable = invoice.line_ids.filtered(
            lambda line: line.account_id.account_type == "asset_receivable")
        entry = self.env["account.move"].create({
            "move_type": "entry",
            "journal_id": journal.id,
            "line_ids": [
                Command.create({"account_id": receivable.account_id.id,
                                "partner_id": self.partner.id, "credit": amount}),
                Command.create({"account_id": self.company_data["default_account_expense"].id,
                                "debit": amount}),
            ],
        })
        entry.action_post()
        (receivable | entry.line_ids.filtered(
            lambda line: line.account_id == receivable.account_id)).reconcile()

    def test_only_money_journals_are_payments(self):
        invoice = self._post_document("out_invoice")
        # An exchange difference and a bad debt write-off move no money.
        self._reconcile_with_entry(
            invoice, self.env.company.currency_exchange_journal_id, 5.0)
        self._reconcile_with_entry(
            invoice, self.company_data["default_journal_misc"], 7.0)
        self.assertFalse(self._payment_events(self.partner))
        self._reconcile_with_entry(
            invoice, self.company_data["default_journal_bank"], 11.0)
        events = self._payment_events(self.partner)
        self.assertEqual([event["data"]["amount"] for event in events], [11.0])

    def _register_payment(self, invoice, **values):
        self.env["account.payment.register"].with_context(
            active_model="account.move", active_ids=invoice.ids
        ).create(values)._create_payments()
        return self._payment_events(self.partner)[-1]

    def test_early_payment_discount_is_not_paid_money(self):
        term = self.env["account.payment.term"].create({
            "name": "2/7 Net 30",
            "early_discount": True,
            "discount_percentage": 2,
            "discount_days": 7,
            "line_ids": [Command.create({"value": "percent", "value_amount": 100, "nb_days": 30})],
        })
        invoice = self._post_document(
            "out_invoice", invoice_date=date.today(), invoice_payment_term_id=term.id,
            invoice_line_ids=[Command.create({
                "name": "Service", "price_unit": 1000.0, "quantity": 1.0, "tax_ids": [Command.clear()]})])
        event = self._register_payment(invoice)
        self.assertTrue(invoice.currency_id.is_zero(invoice.amount_residual))
        currency = invoice.company_id.currency_id.name
        self.assertEqual(event["data"]["amount"], 980.0)
        self.assertIn("received payment 980.00 %s on" % currency, event["text"])
        self.assertIn("another 20.00 %s was a discount or write-off." % currency, event["text"])

    def test_written_off_difference_is_not_paid_money(self):
        invoice = self._post_document("out_invoice", invoice_date=date.today())
        event = self._register_payment(
            invoice, amount=invoice.amount_total - 50.0,
            payment_difference_handling="reconcile",
            writeoff_account_id=self.company_data["default_account_expense"].id)
        self.assertTrue(invoice.currency_id.is_zero(invoice.amount_residual))
        self.assertAlmostEqual(event["data"]["amount"], invoice.amount_total - 50.0)
        self.assertIn("another 50.00 ", event["text"])

    def test_partial_payment_names_no_deduction(self):
        invoice = self._post_document("out_invoice", invoice_date=date.today())
        event = self._register_payment(invoice, amount=300.0)
        self.assertAlmostEqual(event["data"]["amount"], 300.0)
        self.assertNotIn("write-off", event["text"])

    def test_foreign_currency_invoice_names_its_own_amount(self):
        """Paid in full after a rate change, the company amounts differ."""
        foreign = self.setup_other_currency(
            "EUR", rates=[("2016-01-01", 2.0), ("2017-01-01", 3.0)])
        company_currency = self.env.company.currency_id
        self.assertNotEqual(foreign, company_currency)
        invoice = self._post_document(
            "out_invoice", currency_id=foreign.id, invoice_date="2016-06-01",
            invoice_line_ids=[Command.create({
                "name": "Service", "price_unit": 300.0, "quantity": 1.0,
                "tax_ids": [Command.clear()]})])
        posted = self.env["connect.hindsight.outbox"].sudo().search(
            [("dedup_key", "=", "account.move-%s@posted" % invoice.id)])
        self.assertIn("150.00 %s (300.00 EUR) due" % company_currency.name,
                      json.loads(posted.payload)["text"])
        event = self._register_payment(
            invoice, payment_date="2017-06-01", currency_id=foreign.id, amount=294.0,
            payment_difference_handling="reconcile",
            writeoff_account_id=self.company_data["default_account_expense"].id)
        self.assertTrue(foreign.is_zero(invoice.amount_residual))
        self.assertIn("received payment 98.00 %s (294.00 EUR) on" % company_currency.name,
                      event["text"])
        self.assertIn("another 2.00 %s (6.00 EUR) was a discount" % company_currency.name,
                      event["text"])
        self.assertEqual(event["data"]["amount"], 98.0)
        self.assertEqual(event["data"]["invoice_amount"], 294.0)
        self.assertEqual(event["data"]["invoice_currency"], "EUR")

    def test_payment_of_draft_invoice_waits_for_posting(self):
        invoice = self.env["account.move"].create({
            "move_type": "out_invoice",
            "partner_id": self.partner.id,
            "invoice_date": date.today(),
            "invoice_line_ids": [Command.create({
                "product_id": self.product_a.id,
                "price_unit": 1000.0,
                "quantity": 1.0,
            })],
        })
        self._reconcile_with_entry(
            invoice, self.company_data["default_journal_bank"], 11.0)
        self.assertFalse(self._payment_events(self.partner), "the invoice is a draft")
        invoice.action_post()
        events = self._payment_events(self.partner)
        self.assertEqual([event["data"]["amount"] for event in events], [11.0])
        self.assertEqual(events[0]["data"]["invoice_ref"], invoice.name)
        # Reset to Draft keeps the payment matched. It is still one payment.
        invoice.button_draft()
        invoice.action_post()
        self.assertEqual(len(self._payment_events(self.partner)), 1)

    def test_sql_error_in_capture_keeps_the_payment(self):
        def broken_enqueue(outbox, envelope):
            outbox.env.cr.execute("SELECT * FROM memory_sale_missing_table")

        with patch.object(type(self.env["connect.hindsight.outbox"]), "_enqueue",
                          autospec=True, side_effect=broken_enqueue), \
                mute_logger("odoo.sql_db",
                            "odoo.addons.connect_hindsight_sale.models.memory_sale_mixin"):
            invoice = self._post_document("out_invoice")
            self._reconcile_with_entry(
                invoice, self.company_data["default_journal_bank"], invoice.amount_total)
        invoice.invalidate_recordset()
        self.assertEqual(invoice.state, "posted")
        self.assertTrue(invoice.currency_id.is_zero(invoice.amount_residual))
