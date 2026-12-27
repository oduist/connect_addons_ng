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
        cls.product.detailed_type = 'product'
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
        panel = buyer._voice_panel()
        self.assertTrue(panel['delivery'])
        self.assertEqual(buyer._voice_decide('approve', code, panel['binding']), 'approved')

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
        self.product.detailed_type = 'consu'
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

    def test_withdraw_while_delivery_setting_is_off(self):
        self._consent(self.order)
        self.assistant.share_delivery_status = False
        self.assertEqual(self.own._voice_panel(), {'state': 'approved', 'delivery': True})
        self.assertEqual(self.own._voice_decide('revoke', None), 'revoked')
        self.assistant.share_delivery_status = True
        self.assertFalse(self.check()['ok'])

    def test_change_in_disclosure_scope_requires_new_consent(self):
        self.assertEqual(self.approve(), 'approved')
        self.assistant.share_delivery_status = True
        self.assertEqual(self.check(), {'ok': False, 'error': 'order_unavailable'})
        self.assistant.share_delivery_status = False
        self.assertFalse(self.check()['ok'])

    def test_previous_order_only_form_cannot_grant_delivery_on_a_new_call(self):
        buyer = self._confirm().with_user(self.portal)
        self.assertIn('pairing_code', self.check())
        previous = buyer._voice_panel()
        self.assertFalse(previous['delivery'])
        self.leg.status = 'completed'
        self.call.status = 'completed'
        assistant = self.env['connect.telnyx.ai_assistant'].with_context(skip_telnyx_ai_sync=True).create({
            'name': 'Shipping', 'instructions': 'Check the order.', 'sid': 'shipping-assistant',
            'transfer_enabled': False, 'sales_company_id': self.env.company.id,
            'order_status_enabled': True, 'share_delivery_status': True})
        call = self.env['connect.call'].create({
            'caller': self.call.caller, 'called': self.call.called, 'direction': 'incoming',
            'status': 'in-progress', 'routing_company_id': self.env.company.id,
            'telnyx_ai_assistant': assistant.id, 'telnyx_logged': True, 'partner': self.partner.id})
        leg = self.env['connect.channel'].create({
            'sid': 'shipping-inbound', 'call': call.id, 'technical_direction': 'inbound',
            'caller': call.caller, 'called': call.called, 'status': 'in-progress', 'telnyx_capture_verified': True})

        def check():
            return assistant._execute_tool('check_order_status', {}, leg.sid)

        code = check()['pairing_code']
        self.assertEqual(buyer._voice_decide('approve', code, previous['binding']), 'unavailable')
        self.assertEqual(check()['pairing_code'], code)
        current = buyer._voice_panel()
        self.assertTrue(current['delivery'])
        self.assertEqual(buyer._voice_decide('approve', code, current['binding']), 'approved')
        self.assertEqual(check(), {'ok': True, 'order_status': 'confirmed', 'delivery_status': 'not_delivered'})
        self.assertFalse(check()['ok'])

    def test_no_picking_does_not_invent_delivery(self):
        self._consent(self.order)
        self.assertFalse(self.order.delivery_status)
        self.assertEqual(self.check(), {'ok': True, 'order_status': 'confirmed'})

    def test_pending_delivery_is_hidden_without_consent(self):
        order = self._confirm()
        self.assertEqual(order.delivery_status, 'pending')
        buyer = order.with_user(self.portal)
        code = self.check()['pairing_code']
        panel = buyer._voice_panel()
        self.assertFalse(panel['delivery'])
        self.assertEqual(buyer._voice_decide('approve', code, panel['binding']), 'approved')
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
