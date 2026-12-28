import logging

from odoo import api, fields, models

from odoo.addons.connect.models.settings import debug

logger = logging.getLogger(__name__)


class SaleCall(models.Model):
    _inherit = 'connect.call'

    sale_order = fields.Many2one('sale.order', ondelete='set null', tracking=True)
    # Later call events must not restore a link that somebody removed.
    sale_order_unlinked = fields.Boolean(copy=False, readonly=True)
    ref = fields.Reference(selection_add=[('sale.order', 'Sale Order')])

    @api.constrains('sale_order', 'routing_company_id')
    def _check_sale_order_company(self):
        for call in self:
            call._check_routed_document(call.sale_order)

    @api.depends('sale_order')
    def _get_ref(self):
        for rec in self:
            if rec.sale_order:
                rec.ref = 'sale.order,{}'.format(rec.sale_order.id)
            else:
                super(SaleCall, rec)._get_ref()

    def write(self, vals):
        if 'sale_order' in vals:
            vals = dict(vals, sale_order_unlinked=not vals['sale_order'])
        return super().write(vals)

    def _find_open_sale_order(self):
        """Return the open order this call may be linked to automatically."""
        self.ensure_one()
        orders = self._routed_business_model('sale.order')
        if self.sale_order_unlinked:
            return orders
        return orders.get_order_by_partner(self.partner)

    def _match_call_records(self):
        super()._match_call_records()
        call = self
        try:
            if not call.sale_order and call.partner:
                order = call._find_open_sale_order()
                if order:
                    debug(self, 'Call {} assign order <{}> "{}"'.format(
                        call.id, order.id, order.name))
                    call.sale_order = order
        except Exception:
            logger.exception('Sale call matching error:')

    def create_sale_order_button(self):
        self.ensure_one()
        if not self.sale_order and self.partner:
            order = self._find_open_sale_order()
            if order:
                self.sale_order = order
        context = {}
        if not self.sale_order:
            # Only a new order links back. On an existing order the call ID would
            # make a contact created from the form replace the caller.
            context.update(connect_call_id=self.id, default_partner_id=self.partner.id)
            if self.sudo().routing_company_id:
                orders = self._routed_business_model('sale.order')
                context['allowed_company_ids'] = orders.env.companies.ids
        return {
            'type': 'ir.actions.act_window',
            'res_model': 'sale.order',
            'res_id': self.sale_order.id if self.sale_order else False,
            'name': self.sale_order.name if self.sale_order else 'New Sale Order',
            'view_mode': 'form',
            'target': 'current',
            'context': context,
        }

    def unlink_sale_order(self):
        self.ensure_one()
        self.sale_order = False

    def get_widget_fields(self):
        fields = super().get_widget_fields()
        fields.append('sale_order')
        return fields

    def _get_registration_targets(self):
        targets = super()._get_registration_targets()
        record = self.sale_order
        if record:
            targets.append(record)
        return targets
