# -*- coding: utf-8 -*-

import math

from werkzeug.exceptions import BadRequest

from odoo import fields, http
from odoo.addons.connect_elevenlabs.controllers.main import ConnectElevenlabsController


class ConnectElevenlabsSaleController(ConnectElevenlabsController):

    def _call_partner(self, data, call):
        """Return the customer on the call unless the request names an unrelated contact."""
        partner = call.partner
        if not partner or 'partner_id' not in data or data['partner_id'] == '':
            return partner
        partner_id = self._tool_id(data['partner_id'])
        if not partner_id:
            return partner.browse()
        if partner_id in (partner | call.caller_user.partner_id).ids:
            return partner
        # Initiation can suggest a contact that is not on the call, such as the
        # owner of the calling number. It must not grant or block access when
        # the customer of an outgoing call is added later.
        if call.direction in ('outgoing', 'internal'):
            suggested = call._elevenlabs_partner(call.caller, call.elevenlabs_agent.company_id)
            if partner_id == suggested.id:
                return partner
        # An incoming caller is the customer, so another contact is a mismatch.
        return partner.browse()

    def _sale_request(self, customer=True):
        data = self._tool_payload()
        call = http.request.env['connect.call'].sudo()._elevenlabs_tool_call(data)
        company = call.elevenlabs_agent.company_id if call else http.request.env.company
        if not customer and not call and (data.get('call_id') or data.get('channel_sid')):
            raise BadRequest('Invalid call context.')
        if customer:
            data['partner_id'] = self._call_partner(data, call).id
            data['product_id'] = self._tool_id(data.get('product_id'))
        return data, company

    @http.route('/connect_elevenlabs_sale/get_products', methods=['POST'], type='http',
                auth='public', csrf=False)
    def get_products(self):
        data, company = self._sale_request(customer=False)
        domain = [
            ('sale_ok', '=', True), ('product_tmpl_id.is_published', '=', True),
            ('company_id', 'in', [False, company.id]),
            # A quotation line cannot carry the choices a combo requires.
            ('type', '!=', 'combo'),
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
            # Inventory reports zero for services and untracked goods.
            tracked = 'free_qty' in product._fields and product.is_storable
            res.append({
                'product_id': product.id,
                'product_template_id': template.id,
                'product_name': product.with_context(display_default_code=False).display_name,
                'product_categories': [
                    {'category_name': c.name, 'category_id': c.id}
                    for c in template.public_categ_ids],
                'product_price': product.lst_price,
                'currency': product.currency_id.name,
                'items_in_stock': product.free_qty if tracked else None,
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
        if (not product or not product.active or not product.sale_ok or product.type == 'combo'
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
        # Odoo fills in the customer's addresses and the description in their language.
        # connect_sale, when installed, links the order to this verified call.
        orders = http.request.env['sale.order'].sudo().with_company(company).with_context(
            connect_sale_order_call_id=self._tool_id(data['call_id']))
        order = orders.create({
            'partner_id': partner.id,
            'order_line': [(0, 0, {'product_id': product.id, 'product_uom_qty': quantity})],
        })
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
            ('name', '=', data['order_name'].strip()),
        ]
        sale_orders = http.request.env['sale.order'].sudo().with_company(company).search(search_domain)
        if not sale_orders:
            return http.request.make_json_response({'error': 'Sale Order is not found!'})
        statuses = dict(sale_orders._fields['state']._description_selection(sale_orders.env))
        orders = []
        for order in sale_orders:
            tz = order.partner_id.tz or company.partner_id.tz or 'UTC'
            delivery = order.commitment_date and fields.Datetime.context_timestamp(
                order.with_context(tz=tz), order.commitment_date)
            # Odoo estimates zero when the products have no weight.
            weight = getattr(order, 'shipping_weight', None) or None
            items = []
            # Sections, notes, down payments, shipping charges, discounts and
            # optional products the customer has not chosen are not ordered items.
            for item in order.order_line.filtered(
                    lambda line: not line.display_type and line.product_uom_qty and not line.is_downpayment
                    and not line._is_delivery() and not line._is_discount_line()):
                items.append({
                    'product_name': item.product_id.with_context(display_default_code=False).display_name or item.name,
                    'quantity': item.product_uom_qty,
                })
            orders.append({
                'order_id': order.id,
                'order_number': order.name,
                'status': statuses.get(order.state),
                'delivery_date': str(delivery) if delivery else None,
                'shipping_weight': weight,
                'shipping_weight_unit': order.env['product.template']._get_weight_uom_name_from_ir_config_parameter()
                if weight else None,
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
