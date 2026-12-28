import json
from unittest.mock import patch

from odoo.fields import Command
from odoo.tests import tagged
from odoo.tools import mute_logger

from odoo.addons.sale.tests.common import TestSaleCommon


@tagged("post_install", "-at_install")
class TestSaleCapture(TestSaleCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.partner = cls.env["res.partner"].create({"name": "Test Partner"})
        cls.product = cls.product_a
        cls.env["connect.settings"].sudo().set_param("memory_enabled", True)

    def _outbox_for(self, commercial_partner):
        return self.env["connect.hindsight.outbox"].sudo().search([
            ("commercial_partner_id", "=", commercial_partner.id),
        ])

    def _payloads(self, partner, **filters):
        rows = self._outbox_for(partner.commercial_partner_id)
        out = []
        tags = filters.pop("tags", [])
        for row in rows:
            payload = json.loads(row.payload) if row.payload else {}
            if (all(t in payload.get("tags", []) for t in tags)
                    and all(payload.get(key) == value for key, value in filters.items())):
                out.append(payload)
        return out

    def _make_so(self):
        return self.env["sale.order"].create({
            "partner_id": self.partner.id,
            "order_line": [Command.create({
                "product_id": self.product.id,
                "product_uom_qty": 5.0,
                "price_unit": 100.0,
            })],
        })

    def test_create_order_emits_created_event(self):
        order = self.env["sale.order"].create({
            "partner_id": self.partner.id,
            "order_line": [Command.create({
                "product_id": self.product.id,
                "product_uom_qty": 10.0,
                "price_unit": 100.0,
            })],
        })
        events = self._payloads(self.partner, tags=["domain:sale"])
        created = [e for e in events if e.get("kind") == "created"]
        self.assertTrue(created, "create() must emit a sale 'created' event")
        self.assertIn("role:customer", created[0]["tags"])

    def test_confirm_emits_lifecycle_confirmed(self):
        order = self._make_so()
        order.action_confirm()
        events = self._payloads(self.partner, tags=["outcome:confirmed"])
        self.assertTrue(events)

    def test_cancel_emits_lifecycle_cancelled(self):
        order = self._make_so()
        order.action_confirm()
        order.with_context(disable_cancel_warning=True).action_cancel()
        self.assertEqual(order.state, "cancel")
        events = self._payloads(self.partner, tags=["outcome:cancelled"])
        self.assertTrue(events)

    def test_lock_emits_lifecycle_locked(self):
        order = self._make_so()
        order.action_confirm()
        order.action_done()
        events = self._payloads(self.partner, tags=["outcome:locked"])
        self.assertTrue(events)

    def test_state_change_after_confirm_emits_diff(self):
        order = self._make_so()
        order.action_confirm()
        # clear outbox so only the edit shows
        self.env["connect.hindsight.outbox"].sudo().search([("state", "=", "pending")]).unlink()
        line = order.order_line[0]
        order.write({"order_line": [Command.update(line.id, {"product_uom_qty": 99.0})]})
        events = self._payloads(self.partner)
        change = [e for e in events if e.get("kind") == "state_change"]
        self.assertTrue(change, "qty edit on confirmed order must emit state_change")

    def test_state_change_records_real_old_line_value(self):
        order = self._make_so()  # qty 5.0
        order.action_confirm()
        self.env["connect.hindsight.outbox"].sudo().search([("state", "=", "pending")]).unlink()
        line = order.order_line[0]
        order.write({"order_line": [Command.update(line.id, {"product_uom_qty": 99.0})]})
        change = [e for e in self._payloads(self.partner) if e.get("kind") == "state_change"]
        self.assertTrue(change)
        line_changes = change[0]["data"]["changes"]["order_line"][0]["changes"]
        self.assertEqual(
            line_changes["product_uom_qty"], [5.0, 99.0],
            "diff must carry the real old value, not the post-write value")

    def test_disabled_master_switch_emits_nothing(self):
        self.env["connect.settings"].sudo().set_param("memory_enabled", False)
        self.env["sale.order"].create({
            "partner_id": self.partner.id,
            "order_line": [Command.create({
                "product_id": self.product.id,
                "product_uom_qty": 3.0,
                "price_unit": 100.0,
            })],
        })
        created = [e for e in self._payloads(self.partner, tags=["domain:sale"])
                   if e.get("kind") == "created"]
        self.assertFalse(created, "no event must be emitted when memory_enabled=False")

    def test_should_capture_gate(self):
        """The shared gate: capture only for a real external party, and only
        while the master switch is on."""
        Mix = self.env["connect.hindsight.sale.mixin"]
        own = self.env.company.partner_id  # our own company -> not external
        self.assertTrue(Mix._memory_sale_should_capture(self.partner))
        self.assertFalse(Mix._memory_sale_should_capture(own), "own company excluded")
        self.assertFalse(Mix._memory_sale_should_capture(self.env["res.partner"]),
                         "empty partner excluded")
        self.env["connect.settings"].sudo().set_param("memory_enabled", False)
        self.assertFalse(Mix._memory_sale_should_capture(self.partner),
                         "switch off -> never capture")

    def test_own_company_partner_emits_nothing(self):
        """An order to our own company is not an external customer -> no event
        (previously the state_change path also leaked these)."""
        own = self.env.company.partner_id
        order = self.env["sale.order"].create({
            "partner_id": own.id,
            "order_line": [Command.create({
                "product_id": self.product.id,
                "product_uom_qty": 5.0,
                "price_unit": 100.0,
            })],
        })
        order.action_confirm()
        order.write({"order_line": [Command.update(
            order.order_line[0].id, {"product_uom_qty": 9.0})]})
        self.assertFalse(self._outbox_for(own.commercial_partner_id),
                         "own-company partner must never be captured")

    def _changes(self):
        return [e for e in self._payloads(self.partner) if e.get("kind") == "state_change"]

    def test_line_change_only_belongs_to_edited_order(self):
        order = self._make_so()
        other = self._make_so()
        (order | other).action_confirm()
        line = order.order_line[0]
        order.write({"order_line": [Command.update(line.id, {"price_unit": line.price_unit})]})
        self.assertFalse(self._changes(), "an unchanged value is not an edit")
        order.write({"order_line": [Command.update(line.id, {"price_unit": line.price_unit + 1})]})
        changes = self._changes()
        self.assertEqual(len(changes), 1)
        self.assertEqual(changes[0]["source"]["res_id"], order.id)

    def test_line_edit_reports_new_order_total(self):
        order = self._make_so()
        order.action_confirm()
        old_total = order.amount_total
        order.write({"order_line": [Command.update(
            order.order_line.id, {"product_uom_qty": 99.0})]})
        self.assertNotEqual(old_total, order.amount_total)
        self.assertEqual(
            self._changes()[0]["data"]["changes"]["amount_total"],
            [str(old_total), str(order.amount_total)])

    def test_added_line_names_product_and_quantity(self):
        order = self._make_so()
        order.action_confirm()
        order.write({"order_line": [
            Command.create({"product_id": self.product.id, "product_uom_qty": 7.0}),
            Command.create({"display_type": "line_note", "name": "Handle with care"}),
        ]})
        text = self._changes()[0]["text"]
        self.assertIn("line added: 7 x %s" % self.product.display_name, text)
        self.assertEqual(text.count("line added"), 1, "notes are not an order change")

    def test_texts_name_a_unit_other_than_the_product_one(self):
        dozen = self.env.ref("uom.product_uom_dozen")
        self.assertNotEqual(self.product.uom_id, dozen)
        line = {"product_id": self.product.id, "product_uom": dozen.id,
                "product_uom_qty": 2.0, "price_unit": 100.0}
        order = self.env["sale.order"].create({
            "partner_id": self.partner.id, "order_line": [Command.create(line)]})
        label = "%s (%s)" % (self.product.display_name, dozen.name)
        created = [e for e in self._payloads(self.partner) if e["kind"] == "created"][0]
        self.assertTrue(created["text"].endswith(": 2 x %s" % label), created["text"])
        self.assertEqual(created["data"]["lines"][0]["product"], self.product.display_name)
        order.action_confirm()
        order.write({"order_line": [
            Command.update(order.order_line.id, {"product_uom_qty": 3.0}),
            Command.create(dict(line, product_uom_qty=5.0)),
        ]})
        text = self._changes()[0]["text"]
        self.assertIn("%s.product_uom_qty: 2.0 -> 3.0" % label, text)
        self.assertIn("line added: 5 x %s" % label, text)

    def test_clearing_empty_date_is_not_an_edit(self):
        order = self._make_so()
        order.action_confirm()
        order.write({"commitment_date": False})
        self.assertFalse(self._changes())

    def test_changed_delivery_date_names_its_time_zone(self):
        order = self._make_so()
        order.action_confirm()
        order.write({"commitment_date": "2030-01-15 01:00:00"})
        change = self._changes()[0]
        self.assertEqual(change["data"]["changes"]["commitment_date"],
                         [None, "2030-01-15 01:00:00 UTC"])
        self.assertIn("commitment_date: None -> 2030-01-15 01:00:00 UTC", change["text"])

    def test_delivery_address_with_the_same_name_is_an_edit(self):
        first, second = self.env["res.partner"].create([
            {"parent_id": self.partner.id, "type": "delivery", "street": street}
            for street in ("First Street 1", "Second Street 2")])
        self.assertEqual(first.display_name, second.display_name)
        order = self._make_so()
        order.partner_shipping_id = first
        order.action_confirm()
        order.write({"partner_shipping_id": second.id})
        self.assertEqual(
            self._changes()[0]["data"]["changes"]["partner_shipping_id"],
            ["%s (ID %s)" % (address.display_name, address.id) for address in (first, second)])

    def test_created_text_skips_sections_and_keeps_digits(self):
        order = self.env["sale.order"].create({
            "partner_id": self.partner.id,
            "order_line": [
                Command.create({"display_type": "line_section", "name": "Hardware"}),
                Command.create({
                    "product_id": self.product.id,
                    "product_uom_qty": 1234567.0,
                    "price_unit": 1.0,
                }),
            ],
        })
        created = [e for e in self._payloads(self.partner, tags=["res:sale.order-%s" % order.id])
                   if e["kind"] == "created"][0]
        self.assertTrue(created["text"].endswith(
            ": 1234567 x %s" % self.product.display_name), created["text"])
        self.assertEqual(len(created["data"]["lines"]), 1)
        order.action_confirm()
        confirmed = self._payloads(self.partner, tags=["outcome:confirmed"])[0]
        self.assertIn("%.2f %s" % (order.amount_total, order.currency_id.name),
                      confirmed["text"])

    def test_reconfirmed_order_emits_again(self):
        order = self._make_so()
        order.action_confirm()
        order.write({"state": "sale"})
        self.assertEqual(len(self._payloads(self.partner, tags=["outcome:confirmed"])), 1,
                         "writing the same state is not a transition")
        order.with_context(disable_cancel_warning=True).action_cancel()
        order.action_draft()
        order.action_confirm()
        self.assertEqual(
            [e["dedup_key"] for e in self._payloads(self.partner, tags=["outcome:confirmed"])],
            ["sale.order-%s@confirmed" % order.id, "sale.order-%s@confirmed-2" % order.id])

    def test_order_created_confirmed(self):
        self.env["sale.order"].create({"partner_id": self.partner.id, "state": "sale"})
        self.assertTrue(self._payloads(self.partner, tags=["stage:sale"]))
        self.assertTrue(self._payloads(self.partner, tags=["outcome:confirmed"]))

    def test_order_created_locked_is_confirmed(self):
        self.env["sale.order"].create({"partner_id": self.partner.id, "state": "done"})
        self.assertTrue(self._payloads(self.partner, tags=["stage:done"]))
        self.assertEqual(len(self._payloads(self.partner, tags=["outcome:confirmed"])), 1)

    def test_unlock_is_not_a_new_confirmation(self):
        order = self._make_so()
        order.action_confirm()
        order.action_done()
        order.action_unlock()
        self.assertEqual(order.state, "sale")
        self.assertEqual(len(self._payloads(self.partner, tags=["outcome:confirmed"])), 1)
        self.assertEqual(len(self._payloads(self.partner, tags=["outcome:locked"])), 1)
        self.assertFalse(self._changes(), "locking and unlocking edits nothing")
        order.action_done()
        self.assertEqual(
            [e["dedup_key"] for e in self._payloads(self.partner, tags=["outcome:locked"])],
            ["sale.order-%s@locked" % order.id, "sale.order-%s@locked-2" % order.id])

    def test_edit_of_locked_order_emits_diff(self):
        order = self._make_so()
        order.action_confirm()
        order.action_done()
        order.write({"commitment_date": "2030-01-15 10:00:00"})
        changes = self._changes()
        self.assertEqual(len(changes), 1)
        self.assertEqual(
            changes[0]["data"]["changes"], {"commitment_date": [None, "2030-01-15 10:00:00 UTC"]})

    def test_sql_error_in_capture_keeps_the_order(self):
        def broken_enqueue(outbox, envelope):
            outbox.env.cr.execute("SELECT * FROM memory_sale_missing_table")

        with patch.object(type(self.env["connect.hindsight.outbox"]), "_enqueue",
                          autospec=True, side_effect=broken_enqueue), \
                mute_logger("odoo.sql_db",
                            "odoo.addons.connect_hindsight_sale.models.memory_sale_mixin"):
            order = self._make_so()
            order.action_confirm()
        order.invalidate_recordset()
        self.assertEqual(order.state, "sale")
        self.assertEqual(order.order_line.product_uom_qty, 5.0)
