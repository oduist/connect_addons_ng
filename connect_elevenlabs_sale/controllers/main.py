# -*- coding: utf-8 -*-

import json
import math

from werkzeug.exceptions import BadRequest, Unauthorized

from odoo import http
from odoo.addons.connect_elevenlabs.controllers.main import ConnectElevenlabsController


class ConnectElevenlabsSaleController(ConnectElevenlabsController):

    def _sale_request(self, customer=True):
        if not self.check_tool_token():
            raise Unauthorized()
        try:
            data = json.loads(http.request.httprequest.get_data() or b'{}')
        except ValueError as exc:
            raise BadRequest('Expected a JSON object') from exc
        if not isinstance(data, dict):
            raise BadRequest('Expected a JSON object')
        supplied_partner = 'partner_id' in data and data['partner_id'] != ''
        for field in ('partner_id', 'product_id'):
            value = str(data.get(field))
            if value.isascii() and value.isdigit() and len(value) <= 10 and 0 < int(value) <= 2147483647:
                data[field] = int(value)
            else:
                data[field] = False
        if customer:
            call = http.request.env['connect.call'].sudo()._elevenlabs_tool_call(data)
            if (not call or call.elevenlabs_agent.company_id != http.request.env.company or
                    not call.partner or (supplied_partner and call.partner.id != data.get('partner_id'))):
                data['partner_id'] = False
            else:
                data['partner_id'] = call.partner.id
        return data

    @http.route('/connect_elevenlabs_sale/get_products', methods=['POST'], type='http',
                auth='public', csrf=False)
    def get_products(self):
        self._sale_request(customer=False)
        products = http.request.env['product.product'].sudo().search([
            ('sale_ok', '=', True), ('product_tmpl_id.is_published', '=', True),
            ('company_id', 'in', [False, http.request.env.company.id]),
        ])
        res = []
        for product in products:
            template = product.product_tmpl_id
            res.append({
                'product_id': product.id,
                'product_template_id': template.id,
                'product_name': product.with_context(display_default_code=False).display_name,
                'product_categories': [
                    {'category_name': c.name, 'category_id': c.id}
                    for c in template.public_categ_ids],
                'product_price': product.lst_price,
                'items_in_stock': product.free_qty if 'free_qty' in product._fields else None,
                'product_description': template.description_sale,
            })
        return http.request.make_json_response(res)

    @http.route('/connect_elevenlabs_sale/create_order', methods=['POST'], type='http',
                auth='public', csrf=False)
    def create_order(self):
        data = self._sale_request()
        # Create the sale order
        product = http.request.env['product.product'].sudo().browse(
            data['product_id']).exists()
        if (not product or not product.active or not product.sale_ok
                or not product.product_tmpl_id.is_published
                or (product.company_id and product.company_id != http.request.env.company)):
            return http.request.make_json_response(
                {'error': 'Product not found! Please contact technical support!'})
        try:
            quantity = float(data.get('product_quantity', 1))
        except (ValueError, TypeError, OverflowError):
            quantity = 0
        partner = http.request.env['res.partner'].sudo().browse(data['partner_id']).exists()
        if (not math.isfinite(quantity) or quantity <= 0 or isinstance(data.get('product_quantity'), bool)
                or not partner or not partner.active
                or (partner.company_id and partner.company_id != http.request.env.company)):
            return http.request.make_json_response({'error': 'A customer and positive quantity are required.'})
        order_data = {
            'partner_id': partner.id,
            'order_line': [
                (0, 0, {
                    'product_id': product.id,
                    'name': product.get_product_multiline_description_sale(),
                    'product_uom_qty': quantity,
                }),
            ]
        }
        # Check for installed sale modules
        if 'partner_invoice_id' in http.request.env['sale.order']._fields.keys():
            order_data.update({
                'partner_invoice_id': order_data['partner_id'],
                'partner_shipping_id': order_data['partner_id']
            })
        order = http.request.env['sale.order'].sudo().create(order_data)
        return http.request.make_json_response({'order_name': order.name})

    @http.route('/connect_elevenlabs_sale/get_order', methods=['POST'], type='http',
                auth='public', csrf=False)
    def get_order(self):
        data = self._sale_request()
        if not data.get('partner_id'):
            return http.request.make_json_response(
                {'error': 'You must provide your partner ID to get your orders!'})
        if not data.get('order_name'):
            return http.request.make_json_response(
                {'error': 'You must provide order name to search for your order!'})
        search_domain = [
            ('company_id', '=', http.request.env.company.id),
            ('partner_id', '=', data.get('partner_id')),
            ('name', '=', data.get('order_name')),
        ]
        sale_orders = http.request.env['sale.order'].sudo().search(search_domain)
        if not sale_orders:
            return http.request.make_json_response({'error': 'Sale Order is not found!'})
        orders = []
        for order in sale_orders:
            items = []
            for item in order.order_line:
                items.append({
                    'product_name': item.product_id.name,
                    'quantity': item.product_uom_qty,
                })
            orders.append({
                'order_id': order.id,
                'order_number': order.name,
                'delivery_date': str(order.commitment_date),
                'shipping_weight': getattr(order, 'shipping_weight', None),
                'manager_name': order.user_id.name or 'Manager not set',
                'manager_extension': http.request.env['connect.elevenlabs_agent'].sudo()._manager_extension(
                    order.user_id) or 'No extension',
                'items': items,
            })
        return http.request.make_json_response({'orders': orders})

    @http.route('/connect_elevenlabs_sale/get_orders', methods=['POST'], type='http',
                auth='public', csrf=False)
    def get_orders(self):
        data = self._sale_request()
        if not data.get('partner_id'):
            return http.request.make_json_response(
                {'error': 'You must provide your partner ID to get your orders!'})
        search_domain = [
            ('company_id', '=', http.request.env.company.id),
            ('partner_id', '=', data.get('partner_id'))
        ]
        sale_orders = http.request.env['sale.order'].sudo().search(search_domain)
        if not sale_orders:
            return http.request.make_json_response({'error': 'Sale Orders not found!'})
        order_names = sale_orders.mapped('name')
        return http.request.make_json_response({'orders': order_names})
