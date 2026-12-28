import json
from datetime import date, timedelta
from unittest.mock import patch

from odoo.fields import Command
from odoo.tests import tagged
from odoo.tools import mute_logger

from odoo.addons.sale.tests.common import TestSaleCommon


@tagged("post_install", "-at_install")
class TestPaymentDigest(TestSaleCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env["connect.settings"].sudo().set_param("memory_enabled", True)
        cls.env["ir.config_parameter"].sudo().set_param("connect_hindsight_sale.digest_min_invoices", "1")
        cls.env["ir.config_parameter"].sudo().set_param("connect_hindsight_sale.digest_period_months", "12")
        cls.env["ir.config_parameter"].sudo().set_param("connect_hindsight_sale.digest_batch_size", "5")

    def test_cron_emits_observation_for_paid_invoices(self):
        partner = self.partner
        for _i in range(2):
            move = self.env["account.move"].create({
                "move_type": "out_invoice",
                "partner_id": partner.id,
                "invoice_date": date.today(),
                "invoice_line_ids": [Command.create({
                    "product_id": self.product_a.id,
                    "price_unit": 800.0,
                    "quantity": 1.0,
                })],
            })
            move.action_post()
            self.env["account.payment.register"].with_context(
                active_model="account.move", active_ids=move.ids
            ).create({})._create_payments()
        partner.memory_payment_digest_date = False
        self.env["res.partner"]._memory_sale_payment_digest()
        rows = self.env["connect.hindsight.outbox"].sudo().search([
            ("commercial_partner_id", "=", partner.commercial_partner_id.id),
            ("domain", "=", "account"),
        ]).filtered(lambda r: "kind:digest" in (r.payload or ""))
        self.assertTrue(rows, "cron must emit an observation digest")
        self.assertNotIn("signal:late_payment", rows[-1].payload,
                         "a punctual customer has no late payment signal")

    def _digest_data(self, partner):
        self.env["res.partner"]._memory_sale_payment_digest()
        rows = self.env["connect.hindsight.outbox"].sudo().search([
            ("commercial_partner_id", "=", partner.commercial_partner_id.id),
            ("domain", "=", "account"),
        ]).filtered(lambda r: "kind:digest" in (r.payload or ""))
        self.assertTrue(rows, "cron must emit an observation digest")
        return json.loads(rows[-1].payload)["data"]

    def test_late_ratio_capped_with_multiple_partial_payments(self):
        """A single invoice paid in two late installments must count as ONE
        late invoice, not two: late_ratio stays <= 1.0 (regression for the
        old len(days_late)/len(invoices) that could exceed 100%)."""
        partner = self.partner
        move = self.env["account.move"].create({
            "move_type": "out_invoice",
            "partner_id": partner.id,
            "invoice_date": date.today() - timedelta(days=40),
            "invoice_date_due": date.today() - timedelta(days=30),
            "invoice_line_ids": [Command.create({
                "product_id": self.product_a.id,
                "price_unit": 1000.0,
                "quantity": 1.0,
            })],
        })
        move.action_post()
        # two partial payments, both dated today -> both late
        for _i in range(2):
            self.env["account.payment.register"].with_context(
                active_model="account.move", active_ids=move.ids
            ).create({"amount": 400.0})._create_payments()
        partner.memory_payment_digest_date = False
        data = self._digest_data(partner)
        self.assertEqual(data["invoices_count"], 1)
        self.assertEqual(data["late_count"], 1, "one late invoice, not two payments")
        self.assertLessEqual(data["late_ratio"], 1.0, "ratio must not exceed 100%")
        self.assertEqual(data["late_ratio"], 1.0)

    def _pay_invoice(self, pay=True, **values):
        move = self.env["account.move"].create({
            "move_type": "out_invoice",
            "partner_id": self.partner.id,
            "invoice_date": date.today(),
            "invoice_line_ids": [Command.create({
                "product_id": self.product_a.id,
                "price_unit": 1000.0,
                "quantity": 1.0,
            })],
            **values,
        })
        move.action_post()
        if pay:
            self.env["account.payment.register"].with_context(
                active_model="account.move", active_ids=move.ids
            ).create({})._create_payments()
        return move

    def test_credited_invoice_does_not_distort_digest(self):
        paid = self._pay_invoice()
        reversed_move = self._pay_invoice(pay=False)
        reversed_move._reverse_moves(
            [{"invoice_date": date.today()}], cancel=True)
        self.assertEqual(reversed_move.payment_state, "reversed")
        data = self._digest_data(self.partner)
        self.assertEqual(data["invoices_count"], 1)
        self.assertAlmostEqual(
            data["total_amount_company_currency"], paid.amount_total_signed)

    def test_late_payment_without_journal_entry(self):
        """A payment method without an outstanding account posts no entry."""
        self.company_data["default_journal_bank"] \
            .inbound_payment_method_line_ids.payment_account_id = False
        # Without the Accounting app Odoo sets an outstanding account anyway.
        with patch.object(self.env.registry["account.move"], "_get_invoice_in_payment_state",
                          autospec=True, return_value="in_payment"):
            move = self._pay_invoice(
                invoice_date=date.today() - timedelta(days=40),
                invoice_date_due=date.today() - timedelta(days=30))
        self.assertTrue(move.matched_payment_ids)
        self.assertFalse(move.matched_payment_ids.move_id)
        self.assertFalse(move._get_reconciled_payments())
        data = self._digest_data(self.partner)
        self.assertEqual(data["late_count"], 1)
        self.assertEqual(data["max_days_late"], 30)

    def test_late_payment_without_entry_after_a_punctual_one(self):
        """A reconciled first payment must not hide one still in process."""
        invoice = self._pay_invoice(
            pay=False,
            invoice_date=date.today() - timedelta(days=40),
            invoice_date_due=date.today() - timedelta(days=30))
        self._settle_with_entry(
            invoice, self.company_data["default_journal_bank"],
            amount=400.0, date=date.today() - timedelta(days=35))
        self.company_data["default_journal_bank"] \
            .inbound_payment_method_line_ids.payment_account_id = False
        # Without the Accounting app Odoo sets an outstanding account anyway.
        with patch.object(self.env.registry["account.move"], "_get_invoice_in_payment_state",
                          autospec=True, return_value="in_payment"):
            self.env["account.payment.register"].with_context(
                active_model="account.move", active_ids=invoice.ids
            ).create({})._create_payments()
            # Compute the payment states while the patch is active.
            self.env.flush_all()
        self.assertEqual(invoice.matched_payment_ids.state, "in_process")
        self.assertFalse(invoice.matched_payment_ids.move_id)
        data = self._digest_data(self.partner)
        self.assertEqual(data["late_count"], 1)
        self.assertEqual(data["max_days_late"], 30)

    def _settle_with_entry(self, invoice, journal, amount=None, **values):
        """Settle the invoice, or a part, with a manual entry of the journal."""
        amount = amount or invoice.amount_total
        receivable = invoice.line_ids.filtered(
            lambda line: line.account_id.account_type == "asset_receivable")
        entry = self.env["account.move"].create({
            "move_type": "entry",
            "journal_id": journal.id,
            **values,
            "line_ids": [
                Command.create({"account_id": receivable.account_id.id,
                                "partner_id": self.partner.id,
                                "credit": amount}),
                Command.create({"account_id": self.company_data["default_account_expense"].id,
                                "debit": amount}),
            ],
        })
        entry.action_post()
        (receivable | entry.line_ids.filtered(
            lambda line: line.account_id == receivable.account_id)).reconcile()

    def test_only_invoices_settled_by_a_payment_count(self):
        written_off = self._pay_invoice(pay=False)
        self._settle_with_entry(written_off, self.company_data["default_journal_misc"])
        self.assertEqual(written_off.payment_state, "paid")
        late = self._pay_invoice(
            pay=False,
            invoice_date=date.today() - timedelta(days=40),
            invoice_date_due=date.today() - timedelta(days=30))
        self._settle_with_entry(late, self.company_data["default_journal_bank"])
        data = self._digest_data(self.partner)
        self.assertEqual(data["invoices_count"], 1, "a write-off is not a payment")
        self.assertEqual(data["late_count"], 1)
        self.assertEqual(data["max_days_late"], 30)

    def test_failed_digest_does_not_block_the_queue(self):
        self._pay_invoice()
        with patch.object(type(self.partner), "_memory_emit_company_digest",
                          autospec=True, side_effect=ValueError("broken partner")), \
                mute_logger("odoo.addons.connect_hindsight_sale.models.memory_sale_mixin"):
            self.env["res.partner"]._memory_sale_payment_digest()
        self.assertTrue(self.partner.commercial_partner_id.memory_payment_digest_date)
