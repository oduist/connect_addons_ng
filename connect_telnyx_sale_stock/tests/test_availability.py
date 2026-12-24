from odoo.exceptions import AccessError, ValidationError
from odoo.tests import tagged
from odoo.tests.common import new_test_user

from odoo.addons.connect_telnyx_sale.tests.common import OrderCase


@tagged('post_install', '-at_install')
class TestTelnyxStock(OrderCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # Exercise real inventory moves without calling the host application's
        # delivery notification services, including when run from a QA shell.
        company = cls.env.company
        company.write({name: False for name in ('stock_move_email_validation', 'stock_text_confirmation',
                                                'stock_move_sms_validation') if name in company._fields})
        cls.warehouse = cls.env['stock.warehouse'].search([('company_id', '=', cls.env.company.id)], limit=1)
        cls.assistant.sales_warehouse_id = cls.warehouse
        cls.product.is_storable = True
        cls.quant = cls.env['stock.quant']

    def _stock(self, quantity, warehouse=None):
        self.quant._update_available_quantity(self.product, (warehouse or self.warehouse).lot_stock_id, quantity)

    def _confirm(self):
        order = self.order.copy({'warehouse_id': self.warehouse.id})
        order.with_context(mail_notify_force_send=False).action_confirm()
        self.assertEqual(order.state, 'sale')
        return order

    def _consent(self, order):
        self.assistant.share_delivery_status = True
        code = self.check()['pairing_code']
        buyer = order.with_user(self.portal)
        self.assertTrue(buyer._voice_panel()['delivery'])
        self.assertEqual(buyer._voice_decide('approve', code), 'approved')

    def test_only_one_warehouse_and_one_unit_no_quantities(self):
        other = self.env['stock.warehouse'].create({'name': 'Annex', 'code': 'TNXA'})
        self._stock(35, other)
        self.assertEqual(self.lookup()['availability'], 'unavailable')
        override = self.assistant.with_context(warehouse_id=other.id, location=other.lot_stock_id.id)
        self.assertEqual(override._execute_tool(
            'lookup_catalog_product', {'reference': 'CH-42'}, self.leg.sid)['availability'], 'unavailable')
        self._stock(1)
        result = self.lookup()
        self.assertEqual(result['availability'], 'available')
        self.assertEqual(set(result), {'ok', 'language', 'product', 'unit', 'price', 'currency', 'availability'})
        self._stock(-1)
        self.assertEqual(self.lookup()['availability'], 'unavailable')

    def test_reserved_stock_and_cancel_release(self):
        self._stock(3)
        self.assertEqual(self.lookup()['availability'], 'available')
        order = self._confirm()
        order.picking_ids.action_assign()
        self.assertEqual(self.product.with_context(warehouse_id=self.warehouse.id).qty_available, 3)
        self.assertEqual(self.lookup()['availability'], 'unavailable')
        self._consent(order)
        order.picking_ids.action_cancel()
        self.assertEqual(self.lookup()['availability'], 'available')
        self.assertEqual(self.check(), {'ok': True, 'order_status': 'confirmed', 'delivery_status': 'cancelled'})

    def test_cancelled_transfers_with_empty_standard_status(self):
        order = self._confirm()
        self._consent(order)
        order.picking_ids.action_cancel()
        self.assertTrue(order.picking_ids)
        self.assertEqual(set(order.picking_ids.mapped('state')), {'cancel'})
        # Odoo 18 and earlier 19.0 builds expose False after the last cancellation.
        order.flush_recordset(['delivery_status'])
        order.delivery_status = False
        self.assertFalse(order.delivery_status)
        self.assertEqual(self.check(), {
            'ok': True, 'order_status': 'confirmed', 'delivery_status': 'cancelled'})
        self.assertFalse(self.check()['ok'])

    def test_no_warehouse_or_untracked_item_keeps_price_without_stock(self):
        self.assistant.sales_warehouse_id = False
        self.assertNotIn('availability', self.lookup())
        self.product.is_storable = False
        self.assistant.sales_warehouse_id = self.warehouse
        result = self.lookup()
        self.assertEqual(result['price'], 88.75)
        self.assertNotIn('availability', result)

    def test_company_boundary_and_configuration_rights(self):
        company = self.env['res.company'].create({'name': 'Foreign warehouse'})
        other = self.env['stock.warehouse'].search([('company_id', '=', company.id)], limit=1)
        self.assertTrue(other)
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            self.assistant.sales_warehouse_id = other
        staff = new_test_user(self.env, login='tnx-stock-employee', groups='base.group_user,connect.group_user')
        with self.assertRaises(AccessError):
            self.assistant.with_user(staff).read(['sales_warehouse_id', 'share_delivery_status'])

    def test_switching_company_clears_catalog_warehouse_and_delivery_permission(self):
        self.assistant.share_delivery_status = True
        editor = self.assistant.new({}, origin=self.assistant)
        self.assertTrue(editor.catalog_product_ids and editor.sales_warehouse_id and editor.share_delivery_status)
        editor.sales_company_id = self.env['res.company'].create({'name': 'Another sales company'})
        editor._onchange_sales_company_id()
        self.assertFalse(editor.catalog_product_ids or editor.sales_warehouse_id or editor.share_delivery_status)
        self.assertEqual(self.assistant.sales_warehouse_id, self.warehouse)

    def test_stock_tool_description_and_instructions_follow_disclosure_settings(self):
        def lookup_description():
            return next(hook['description'] for tool in self.assistant._tool_payload()
                        if (hook := tool.get('webhook', {})).get('name') == 'lookup_catalog_product')

        self.assertIn('availability', lookup_description())
        self.assertNotIn('delivery_status', self.assistant._effective_instructions())
        self.assistant.write({'sales_warehouse_id': False, 'share_delivery_status': True})
        self.assertNotIn('availability', lookup_description())
        self.assertIn('delivery_status', self.assistant._effective_instructions())
        self.assertNotIn('availability', self.lookup())

    def test_change_in_disclosure_scope_requires_new_consent(self):
        self.assertEqual(self.approve(), 'approved')
        self.assistant.share_delivery_status = True
        self.assertEqual(self.check(), {'ok': False, 'error': 'order_unavailable'})
        self.assistant.share_delivery_status = False
        self.assertFalse(self.check()['ok'])

    def test_no_picking_does_not_invent_delivery(self):
        self._consent(self.order)
        self.assertFalse(self.order.delivery_status)
        self.assertEqual(self.check(), {'ok': True, 'order_status': 'confirmed'})

    def test_pending_delivery_is_hidden_without_consent(self):
        order = self._confirm()
        self.assertEqual(order.delivery_status, 'pending')
        buyer = order.with_user(self.portal)
        code = self.check()['pairing_code']
        self.assertFalse(buyer._voice_panel()['delivery'])
        self.assertEqual(buyer._voice_decide('approve', code), 'approved')
        self.assertEqual(self.check(), {'ok': True, 'order_status': 'confirmed'})

    def test_completed_pick_with_cancelled_shipment_is_not_delivered(self):
        self.warehouse.delivery_steps = 'pick_ship'
        self._stock(3)
        order = self._confirm()
        self._consent(order)
        pick = order.picking_ids.filtered(lambda p: p.picking_type_code == 'internal').ensure_one()
        pick.action_assign()
        pick.move_ids.picked = True
        pick.with_context(skip_sms=True)._action_done()
        shipment = order.picking_ids.filtered(lambda p: p.picking_type_code == 'outgoing').ensure_one()
        shipment.action_cancel()
        self.assertEqual(pick.state, 'done')
        self.assertEqual(order.order_line.qty_delivered, 0)
        self.assertEqual(self.check(), {'ok': True, 'order_status': 'confirmed'})
        self.assertFalse(self.check()['ok'])

    def test_cancel_remaining_backorder_keeps_partial_delivery(self):
        self._stock(3)
        order = self._confirm()
        self._consent(order)
        picking = order.picking_ids.ensure_one()
        picking.action_assign()
        picking.move_ids.quantity = 1
        picking.move_ids.picked = True
        picking.with_context(skip_sms=True)._action_done()
        remaining = order.picking_ids.filtered(lambda p: p.state not in ('done', 'cancel')).ensure_one()
        remaining.action_cancel()
        self.assertEqual(order.order_line.qty_delivered, 1)
        self.assertEqual(order.order_line.product_uom_qty, 3)
        self.assertEqual(self.check(), {
            'ok': True, 'order_status': 'confirmed', 'delivery_status': 'partially_delivered'})
        self.assertFalse(self.check()['ok'])

    def test_partial_delivery_then_done_reads_current_status(self):
        self._stock(3)
        order = self._confirm()
        self._consent(order)
        picking = order.picking_ids.ensure_one()
        picking.action_assign()
        picking.move_ids.quantity = 1
        picking.move_ids.picked = True
        picking.with_context(skip_sms=True)._action_done()
        self.assertEqual(order.delivery_status, 'partial')
        self.assertEqual(self.assistant._order_status(order.with_user(self.portal))['delivery_status'],
                         'partially_delivered')
        remaining = order.picking_ids.filtered(lambda p: p.state not in ('done', 'cancel')).ensure_one()
        remaining.action_assign()
        remaining.move_ids.picked = True
        remaining.with_context(skip_sms=True)._action_done()
        self.assertEqual(order.delivery_status, 'full')
        self.assertEqual(self.check(), {'ok': True, 'order_status': 'confirmed', 'delivery_status': 'delivered'})
        self.assertFalse(self.check()['ok'])
