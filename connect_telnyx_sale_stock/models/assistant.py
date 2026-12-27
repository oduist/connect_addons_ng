"""Optional warehouse and delivery facts inside the existing Sales tools."""
from odoo.addons.connect import compat
import math

from odoo import api, fields, models, release
from odoo.exceptions import ValidationError
from odoo.tools import float_compare

from odoo.addons.connect_telnyx_sale.models.assistant import ADMIN, LOOKUP


OPTIONS = {'sales_warehouse_id', 'share_delivery_status'}
DELIVERY = {
    'pending': 'not_delivered',
    'started': 'in_progress',
    'partial': 'partially_delivered',
    'full': 'delivered',
    'cancel': 'cancelled',
}


class Assistant(models.Model):
    _inherit = 'connect.telnyx.ai_assistant'

    sales_warehouse_id = fields.Many2one(
        'stock.warehouse', 'Public availability warehouse', groups=ADMIN, copy=False, ondelete='restrict',
        help='Leave blank to answer only the price. A tracked product needs one unreserved sales unit.')
    share_delivery_status = fields.Boolean(
        'Include delivery progress', groups=ADMIN, copy=False,
        help='The portal will explicitly ask the buyer to approve both order and delivery status.')

    @api.model
    def _telnyx_remote_fields(self):
        return super()._telnyx_remote_fields() | OPTIONS

    @api.onchange('sales_company_id')
    def _onchange_sales_company_id(self):
        super()._onchange_sales_company_id()
        if self.sales_company_id != self._origin.sales_company_id:
            self.sales_warehouse_id = False
            self.share_delivery_status = False

    def _warehouse_eligible(self):
        warehouse = self.sales_warehouse_id
        return bool(warehouse and warehouse.active and warehouse.company_id == self.sales_company_id
                    and warehouse.view_location_id.active)

    @api.constrains('sales_warehouse_id', 'sales_company_id', 'catalog_enabled')
    def _check_sales_warehouse(self):
        for rec in self.sudo():
            if rec.sales_warehouse_id and rec.catalog_enabled and not rec._warehouse_eligible():
                raise ValidationError('Select an active warehouse in the assistant’s sales company.')

    def _before_assistant_sync(self):
        self._check_sales_warehouse()
        return super()._before_assistant_sync()

    def _effective_instructions(self):
        text = super()._effective_instructions()
        assistant = self.sudo()
        if assistant._redaction():
            return text
        if assistant.catalog_enabled and assistant.sales_warehouse_id:
            text += (
                '\nFor a stock question, use lookup_catalog_product again. Only say one unit is available '
                'if availability is available. If unavailable, offer a stock check by a salesperson. '
                'A missing value means unknown. Never state a quantity on hand, promise delivery or '
                'claim that a product has been reserved.')
        if assistant._order_delivery_enabled():
            text += ('\nRead delivery progress only if check_order_status returns delivery_status. '
                     'Describe transfers as recorded by the seller. Never infer receipt or a delivery date.')
        return text

    def _tool_payload(self):
        tools = super()._tool_payload()
        if self.sudo().sales_warehouse_id:
            for tool in tools:
                hook = tool.get('webhook') or {}
                if hook.get('name') == LOOKUP:
                    hook['description'] += ' Check current one-unit availability in the approved warehouse.'
        return tools

    def _catalog_stock(self, product):
        result = super()._catalog_stock(product)
        if not self._warehouse_eligible() or product.type != 'product':
            return result
        # The Sales bridge already dropped all caller context, including location,
        # dates, owners and lots. Keep the approved company and this warehouse only.
        # A direct quant adjustment can leave the computed quantity in this
        # transaction's cache without a corresponding stock move.
        # Before Odoo 18 stock reads the 'warehouse' context key, not 'warehouse_id'.
        product = product.with_context(warehouse=self.sales_warehouse_id.id)
        compat.invalidate_recordset(product, ['free_qty'])
        available = product.free_qty
        if math.isfinite(available):
            result['availability'] = 'available' if available >= 1 else 'unavailable'
        return result

    def _order_delivery_enabled(self):
        return bool(self.order_status_enabled and self.share_delivery_status)

    def _order_delivery_state(self, order):
        """Odoo 15 has no sale.order.delivery_status. Follow the rules of the field in newer series."""
        # The portal grant covers this order's delivery state only, not its transfers.
        order = order.sudo()
        states = order.picking_ids.mapped('state')
        if not states:
            return False
        if all(state == 'cancel' for state in states):
            return 'cancel'
        if all(state in ('done', 'cancel') for state in states):
            return 'full'
        if 'done' in states:
            return 'partial' if any(line.qty_delivered for line in order.order_line) else 'started'
        return 'pending'

    def _order_status(self, order):
        result = super()._order_status(order)
        if self._order_delivery_enabled():
            state = self._order_delivery_state(order)
            status = DELIVERY.get(state)
            if state == 'full':
                # Closing a backorder can finish every transfer with only part shipped.
                # Compare stored quantities in each line's own sales unit as the buyer.
                shipped = short = False
                for line in order.order_line:
                    if line.qty_delivered_method != 'stock_move':
                        continue
                    # Portal buyers may read the order lines without access to the unit catalog.
                    unit = line.product_uom_id if release.version_info[0] >= 19 else line.product_uom
                    rounding = unit.sudo().rounding
                    if float_compare(line.product_uom_qty, 0, precision_rounding=rounding) <= 0:
                        continue
                    shipped |= float_compare(line.qty_delivered, 0, precision_rounding=rounding) > 0
                    short |= float_compare(line.qty_delivered, line.product_uom_qty, precision_rounding=rounding) < 0
                if short:
                    # A completed internal pick followed by a cancelled shipment
                    # and a full return can both leave zero net units delivered.
                    status = 'partially_delivered' if shipped else None
            if status:
                result['delivery_status'] = status
        return result
