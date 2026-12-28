# -*- coding: utf-8 -*-
import json
from datetime import datetime

from odoo import release
from odoo.tests import HttpCase, new_test_user, tagged


@tagged('post_install', '-at_install')
class TestElevenlabsSaleTools(HttpCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env['connect.settings'].sudo().set_param('elevenlabs_enabled', True)
        cls.token = 'test-elevenlabs-token'
        cls.env['connect.settings'].sudo().set_param(
            'elevenlabs_agent_token', cls.token)
        cls.partner = cls.env['res.partner'].create({
            'name': 'Sale Caller',
            'phone': '+15550101010',
        })
        cls.agent = cls.env['connect.elevenlabs_agent'].sudo().create({
            'name': 'Customer tools', 'agent_uid': 'agent_sale_tools'})
        cls.call = cls.env['connect.call'].sudo().create({
            'partner': cls.partner.id, 'elevenlabs_agent': cls.agent.id})
        cls.channel = cls.env['connect.channel'].sudo().create({'call': cls.call.id, 'sid': 'CAsaletools'})
        cls.manager = cls.env['res.users'].with_context(
            no_reset_password=True).create({
                'name': 'Sales Manager',
                'login': 'elevenlabs_sale_manager',
                'email': 'elevenlabs-sale-manager@example.com',
                ('group_ids' if release.version_info[0] >= 19 else 'groups_id'): [(6, 0, [cls.env.ref('base.group_user').id])],
            })
        cls.exten = False
        if 'connect.twilio.exten' in cls.env:
            cls.connect_user = cls.env['connect.user'].create({
                'user': cls.manager.id, 'client_enabled': False,
            })
            cls.exten = cls.env['connect.twilio.exten'].create({
                'number': '901', 'is_published': True,
                'model': 'connect.user', 'res_id': cls.connect_user.id,
            })
        cls.template = cls.env['product.template'].create({
            'name': 'Agent Product',
            'list_price': 42.0,
            'is_published': True,
        })
        cls.product = cls.template.product_variant_id

    def _post_json(self, path, payload):
        if isinstance(payload, dict):
            payload = {'call_id': self.call.id, 'channel_sid': self.channel.sid, **payload}
        return self.opener.post(
            self.base_url() + path,
            data=json.dumps(payload),
            headers={
                'Content-Type': 'application/json',
                'x-elevenlabs-agent-token': self.token,
            })

    def test_get_products_returns_variant_id(self):
        response = self._post_json('/connect_elevenlabs_sale/get_products', {})
        self.assertEqual(response.status_code, 200)
        products = response.json()
        item = next(
            product for product in products
            if product['product_template_id'] == self.template.id)
        self.assertEqual(item['product_id'], self.product.id)
        self.assertEqual(item['product_name'], self.template.name)
        self.assertEqual(item['product_price'], self.product.lst_price)
        self.assertIsNone(item['items_in_stock'])
        self.assertEqual(item['currency'], self.product.currency_id.name)

    def test_stock_is_reported_for_tracked_products_only(self):
        if 'free_qty' not in self.product._fields:
            self.skipTest('Inventory is not installed')
        self.template.detailed_type = 'product'
        products = self._post_json('/connect_elevenlabs_sale/get_products', {}).json()
        item = next(product for product in products if product['product_id'] == self.product.id)
        self.assertEqual(item['items_in_stock'], 0)

    def test_category_filters_include_subcategories_and_reject_invalid_ids(self):
        path = '/connect_elevenlabs_sale/get_products'
        categories = self.env['product.public.category']
        parent = categories.create({'name': 'Phone catalog'})
        child = categories.create({'name': 'Handsets', 'parent_id': parent.id})
        other = categories.create({'name': 'Cases'})
        self.template.public_categ_ids = [(6, 0, child.ids)]
        for category_id in (0, str(parent.id), child.id, other.id):
            items = self._post_json(path, {'category_id': category_id}).json()
            self.assertEqual(self.product.id in [item['product_id'] for item in items], category_id != other.id)
        for invalid in ('', None, False, -1, 2 ** 32, 'not a number'):
            self.assertEqual(self._post_json(path, {'category_id': invalid}).status_code, 400)

    def test_company_comes_from_active_leg(self):
        company = self.env['res.company'].create({'name': 'Phone sales company'})
        self.agent.company_id = company
        self.call.routing_company_id = company
        order = self.env['sale.order'].sudo().with_company(company).create({'partner_id': self.partner.id})
        other = self.env['sale.order'].create({'partner_id': self.partner.id, 'name': 'OTHER_PHONE_COMPANY'})
        orders = self._post_json('/connect_elevenlabs_sale/get_orders', {'company_id': other.company_id.id}).json()
        self.assertEqual(orders['orders'], [order.name])
        self.assertIn('error', self._post_json('/connect_elevenlabs_sale/get_order',
                                               {'order_name': other.name}).json())

    def test_create_order_uses_product_variant(self):
        response = self._post_json('/connect_elevenlabs_sale/create_order', {
            'partner_id': self.partner.id,
            'product_id': self.product.id,
            'product_quantity': 2,
        })
        self.assertEqual(response.status_code, 200)
        order = self.env['sale.order'].search([
            ('name', '=', response.json()['order_name'])], limit=1)
        self.assertEqual(order.order_line.product_id, self.product)
        self.assertEqual(order.order_line.product_uom_qty, 2)

    def test_create_order_uses_customer_terms(self):
        term = self.env['account.payment.term'].create({'name': 'Voice terms'})
        pricelist = self.env['product.pricelist'].create({
            'name': 'Voice discount', 'discount_policy': 'without_discount', 'item_ids': [(0, 0, {
                'compute_price': 'percentage', 'percent_price': 10, 'applied_on': '3_global'})]})
        self.env.ref('base.group_user').write({
            'implied_ids': [(4, self.env.ref('product.group_discount_per_so_line').id)]})
        self.partner.write({'property_payment_term_id': term.id, 'property_product_pricelist': pricelist.id})
        path = '/connect_elevenlabs_sale/create_order'
        payload = {'product_id': self.product.id, 'product_quantity': 1}
        order = self.env['sale.order'].search([
            ('name', '=', self._post_json(path, payload).json()['order_name'])], limit=1)
        self.assertFalse(order.user_id)
        self.assertEqual(order.payment_term_id, term)
        self.assertEqual(order.order_line.discount, 10)
        self.partner.user_id = self.manager
        order = self.env['sale.order'].search([
            ('name', '=', self._post_json(path, payload).json()['order_name'])], limit=1)
        self.assertEqual(order.user_id, self.manager)

    def test_create_order_uses_customer_addresses(self):
        invoice, delivery = self.env['res.partner'].create([
            {'name': 'Billing', 'type': 'invoice', 'parent_id': self.partner.id},
            {'name': 'Warehouse', 'type': 'delivery', 'parent_id': self.partner.id}])
        response = self._post_json('/connect_elevenlabs_sale/create_order', {
            'product_id': self.product.id, 'product_quantity': 1})
        order = self.env['sale.order'].search([('name', '=', response.json()['order_name'])], limit=1)
        self.assertEqual(order.partner_id, self.partner)
        self.assertEqual(order.partner_invoice_id, invoice)
        self.assertEqual(order.partner_shipping_id, delivery)

    def test_create_order_describes_products_in_customer_language(self):
        self.env['res.lang']._activate_lang('fr_FR')
        self.partner.lang = 'fr_FR'
        self.template.with_context(lang='fr_FR').name = 'Produit vocal'
        response = self._post_json('/connect_elevenlabs_sale/create_order', {
            'product_id': self.product.id, 'product_quantity': 1})
        order = self.env['sale.order'].search([('name', '=', response.json()['order_name'])], limit=1)
        self.assertIn('Produit vocal', order.order_line.name)

    def test_created_order_is_linked_to_the_call(self):
        if 'sale_order' not in self.call._fields:
            self.skipTest('connect_sale is not installed')
        payload = {'product_id': self.product.id, 'product_quantity': 1}
        path = '/connect_elevenlabs_sale/create_order'
        name = self._post_json(path, payload).json()['order_name']
        self.assertEqual(self.call.sale_order.name, name)
        self._post_json(path, payload)
        self.assertEqual(self.call.sale_order.name, name)

    def test_get_order_details(self):
        self.partner.tz = 'Asia/Tokyo'
        color = self.env['product.attribute'].create({
            'name': 'Color', 'value_ids': [(0, 0, {'name': 'Blue'}), (0, 0, {'name': 'Red'})]})
        cable = self.env['product.template'].create({
            'name': 'Cable', 'attribute_line_ids': [(0, 0, {
                'attribute_id': color.id, 'value_ids': [(6, 0, color.value_ids.ids)]})]})
        blue = cable.product_variant_ids.filtered(
            lambda variant: variant.product_template_attribute_value_ids.name == 'Blue')
        deposit = self.env['product.product'].create({'name': 'Deposit', 'type': 'service'})
        order = self.env['sale.order'].create({
            'partner_id': self.partner.id,
            'commitment_date': datetime(2030, 1, 10, 20, 0),
            'order_line': [
                (0, 0, {'display_type': 'line_section', 'name': 'Phones'}),
                (0, 0, {'product_id': blue.id, 'product_uom_qty': 3}),
                (0, 0, {'is_downpayment': True, 'product_id': deposit.id, 'name': 'Deposit', 'product_uom_qty': 0}),
            ],
        })
        path = '/connect_elevenlabs_sale/get_order'
        result = self._post_json(path, {'order_name': ' %s ' % order.name}).json()['orders'][0]
        self.assertEqual(result['items'], [{'product_name': 'Cable (Blue)', 'quantity': 3}])
        self.assertEqual(result['delivery_date'], '2030-01-11 05:00:00+09:00')
        self.assertEqual(result['status'], 'Quotation')
        order.state = 'cancel'
        result = self._post_json(path, {'order_name': order.name}).json()['orders'][0]
        self.assertEqual(result['status'], 'Cancelled')

    def test_order_items_exclude_charges_and_unselected_products(self):
        shipping = self.env['product.product'].create({'name': 'Courier', 'type': 'service'})
        charge = [(0, 0, {'product_id': shipping.id, 'product_uom_qty': 1, 'is_delivery': True})]
        order = self.env['sale.order'].create({'partner_id': self.partner.id, 'order_line': [
            (0, 0, {'product_id': self.product.id, 'product_uom_qty': 2}),
            (0, 0, {'product_id': self.product.id, 'product_uom_qty': 0}),
        ] + (charge if 'is_delivery' in self.env['sale.order.line']._fields else [])})
        result = self._post_json('/connect_elevenlabs_sale/get_order', {'order_name': order.name}).json()['orders'][0]
        self.assertEqual(result['items'], [{'product_name': 'Agent Product', 'quantity': 2}])

    def test_order_weight_has_a_unit_or_is_unknown(self):
        if 'shipping_weight' not in self.env['sale.order']._fields:
            self.skipTest('Orders have no weight')
        path = '/connect_elevenlabs_sale/get_order'
        line = [(0, 0, {'product_id': self.product.id, 'product_uom_qty': 2})]
        order = self.env['sale.order'].create({'partner_id': self.partner.id, 'order_line': line})
        result = self._post_json(path, {'order_name': order.name}).json()['orders'][0]
        self.assertIsNone(result['shipping_weight'])
        self.assertIsNone(result['shipping_weight_unit'])
        self.product.weight = 1.5
        order = self.env['sale.order'].create({'partner_id': self.partner.id, 'order_line': line})
        result = self._post_json(path, {'order_name': order.name}).json()['orders'][0]
        self.assertEqual(result['shipping_weight'], 3)
        self.assertEqual(result['shipping_weight_unit'], self.template.weight_uom_name)

    def test_suggested_contact_does_not_block_the_customer(self):
        path = '/connect_elevenlabs_sale/get_orders'
        employee = new_test_user(self.env, login='el_sale_dialer', groups='base.group_user')
        owner = self.env['res.partner'].create({'name': 'Number owner', 'phone': '+41215121155'})
        stranger = self.env['res.partner'].create({'name': 'Other customer'})
        order = self.env['sale.order'].create({'partner_id': self.partner.id})
        self.env['sale.order'].create([{'partner_id': owner.id}, {'partner_id': employee.partner_id.id}])
        self.call.write({'direction': 'outgoing', 'caller': '+41215121155', 'called': '+41215121140',
                         'caller_user': employee.id})
        for contact in (owner, employee.partner_id, self.partner):
            self.assertEqual(self._post_json(path, {'partner_id': contact.id}).json(), {'orders': [order.name]})
        self.assertIn('error', self._post_json(path, {'partner_id': stranger.id}).json())
        self.call.direction = 'incoming'
        self.assertIn('error', self._post_json(path, {'partner_id': owner.id}).json())

    def test_get_order_returns_available_extension(self):
        order = self.env['sale.order'].create({
            'partner_id': self.partner.id,
            'user_id': self.manager.id,
            'order_line': [(0, 0, {
                'product_id': self.product.id,
                'name': self.product.get_product_multiline_description_sale(),
                'product_uom_qty': 1,
                'price_unit': self.product.lst_price,
            })],
        })
        response = self._post_json('/connect_elevenlabs_sale/get_order', {
            'partner_id': self.partner.id,
            'order_name': order.name,
        })

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['orders'][0]['manager_extension'], '901' if self.exten else 'No extension')

    def test_get_orders_for_confirmed_caller(self):
        order = self.env['sale.order'].create({
            'partner_id': self.partner.id,
            'order_line': [(0, 0, {
                'product_id': self.product.id,
                'name': self.product.get_product_multiline_description_sale(),
                'product_uom_qty': 1,
                'price_unit': self.product.lst_price,
            })],
        })

        response = self._post_json('/connect_elevenlabs_sale/get_orders', {
            'partner_id': self.partner.id,
        })

        self.assertEqual(response.status_code, 200)
        self.assertIn(order.name, response.json()['orders'])

    def test_create_order_rejects_zero_and_unpublished_products(self):
        data = {'partner_id': self.partner.id, 'product_id': self.product.id, 'product_quantity': 0}
        self.assertIn('error', self._post_json('/connect_elevenlabs_sale/create_order', data).json())
        self.template.is_published = False
        data['product_quantity'] = 1
        self.assertIn('error', self._post_json('/connect_elevenlabs_sale/create_order', data).json())

    def test_bad_tool_inputs_cannot_create_orders(self):
        path = '/connect_elevenlabs_sale/create_order'
        for invalid in ({'partner_id': 2147483647}, {'partner_id': True},
                        {'product_id': 'bad'}, {'product_id': 2 ** 32}, {'product_quantity': True}):
            payload = dict({'partner_id': self.partner.id, 'product_id': self.product.id}, **invalid)
            self.assertIn('error', self._post_json(path, payload).json())
        self.assertEqual(self._post_json(path, []).status_code, 400)
        self.assertFalse(self.env['sale.order'].search([('partner_id', '=', self.partner.id)]))

    def test_customer_context_required(self):
        stranger = self.env['res.partner'].create({'name': 'Other customer'})
        order = self.env['sale.order'].create({'partner_id': stranger.id})
        for payload in [
                {'partner_id': stranger.id, 'order_name': order.name},
                {'partner_id': self.partner.id, 'channel_sid': 'different'},
                {'partner_id': self.partner.id, 'call_id': False}]:
            self.assertIn('error', self._post_json('/connect_elevenlabs_sale/get_orders', payload).json())
            self.assertIn('error', self._post_json('/connect_elevenlabs_sale/get_order', payload).json())
        self.call.elevenlabs_conversation_id = 'closed'
        self.assertIn('error', self._post_json('/connect_elevenlabs_sale/get_orders', {}).json())
