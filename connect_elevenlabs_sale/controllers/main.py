# -*- coding: utf-8 -*-

import math

from werkzeug.exceptions import BadRequest

from odoo import http
from odoo.addons.connect_elevenlabs.controllers.main import ConnectElevenlabsController


class ConnectElevenlabsSaleController(ConnectElevenlabsController):

    def _sale_request(self, customer=True):
        data = self._tool_payload()
        call = http.request.env['connect.call'].sudo()._elevenlabs_tool_call(data)
        company = call.elevenlabs_agent.company_id if call else http.request.env.company
        if not customer and not call and (data.get('call_id') or data.get('channel_sid')):
            raise BadRequest('Invalid call context.')
        if customer:
            supplied = 'partner_id' in data and data['partner_id'] != ''
            agrees = not supplied or self._tool_id(data['partner_id']) == call.partner.id
            data['partner_id'] = call.partner.id if agrees else False
            data['product_id'] = self._tool_id(data.get('product_id'))
        return data, company

    @http.route('/connect_elevenlabs_sale/get_products', methods=['POST'], type='http',
                auth='public', csrf=False)
    def get_products(self):
        data, company = self._sale_request(customer=False)
        domain = [
            ('sale_ok', '=', True), ('product_tmpl_id.is_published', '=', True),
            ('company_id', 'in', [False, company.id]),
        ]
        if 'category_id' in data and str(data['category_id']) != '0':
            category_id = self._tool_id(data['category_id'])
            if not category_id:
                raise BadRequest('Invalid product category.')
            domain.append(('product_tmpl_id.public_categ_ids', 'child_of', category_id))
        products = http.request.env['product.product'].sudo().with_company(company).search(domain)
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
        data, company = self._sale_request()
        # Create the sale order
        product = http.request.env['product.product'].sudo().with_company(company).browse(
            data['product_id']).exists()
        if (not product or not product.active or not product.sale_ok
                or not product.product_tmpl_id.is_published
                or (product.company_id and product.company_id != company)):
            return http.request.make_json_response(
                {'error': 'Product not found! Please contact technical support!'})
        try:
            quantity = float(data.get('product_quantity', 1))
        except (ValueError, TypeError, OverflowError):
            quantity = 0
        partner = http.request.env['res.partner'].sudo().browse(data['partner_id']).exists()
        if (not math.isfinite(quantity) or quantity <= 0 or isinstance(data.get('product_quantity'), bool)
                or not partner or not partner.active
                or (partner.company_id and partner.company_id != company)):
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
        order = http.request.env['sale.order'].sudo().with_company(company).create(order_data)
        return http.request.make_json_response({'order_name': order.name})

    @http.route('/connect_elevenlabs_sale/get_order', methods=['POST'], type='http',
                auth='public', csrf=False)
    def get_order(self):
        data, company = self._sale_request()
        if not data.get('partner_id'):
            return http.request.make_json_response(
                {'error': 'A call with a known contact is required.'})
        if not isinstance(data.get('order_name'), str) or not data['order_name'].strip():
            return http.request.make_json_response(
                {'error': 'You must provide order name to search for your order!'})
        search_domain = [
            ('company_id', '=', company.id),
            ('partner_id', '=', data.get('partner_id')),
            ('name', '=', data.get('order_name')),
        ]
        sale_orders = http.request.env['sale.order'].sudo().with_company(company).search(search_domain)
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
                'delivery_date': str(order.commitment_date) if order.commitment_date else None,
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
        data, company = self._sale_request()
        if not data.get('partner_id'):
            return http.request.make_json_response(
                {'error': 'A call with a known contact is required.'})
        search_domain = [
            ('company_id', '=', company.id),
            ('partner_id', '=', data.get('partner_id'))
        ]
        sale_orders = http.request.env['sale.order'].sudo().with_company(company).search(search_domain)
        if not sale_orders:
            return http.request.make_json_response({'error': 'Sale Orders not found!'})
        order_names = sale_orders.mapped('name')
        return http.request.make_json_response({'orders': order_names})
