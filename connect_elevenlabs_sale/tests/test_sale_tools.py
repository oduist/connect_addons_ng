# -*- coding: utf-8 -*-
import json

from odoo import release
from odoo.tests import HttpCase, tagged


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

    def test_get_orders_does_not_require_call_id(self):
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
