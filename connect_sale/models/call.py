import logging

from psycopg2.extensions import TransactionRollbackError

from odoo import api, fields, models
from odoo.exceptions import ValidationError

from odoo.addons.connect.compat import check_access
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

    @api.model_create_multi
    def create(self, vals_list):
        calls = super().create(vals_list)
        # The order can also come from a context default.
        calls._check_sale_order_access(calls.sudo().sale_order)
        return calls

    def write(self, vals):
        if 'sale_order' in vals:
            order = self.env['sale.order'].browse(vals['sale_order'] or [])
            if any(call.sale_order != order for call in self.sudo()):
                self._check_sale_order_access(order)
            vals = dict(vals, sale_order_unlinked=not vals['sale_order'])
        return super().write(vals)

    def _check_sale_order_access(self, orders):
        # Not a constraint: Odoo 19 runs constraints as superuser. Call events
        # also run as superuser, and their lookup already scopes the order.
        if orders and not self.env.su:
            check_access(orders.with_env(self.env), 'read')

    def _mail_track(self, tracked_fields, initial_values):
        # Odoo names the old order with the rights of the user who removed it.
        # A Connect user may unlink an order they cannot read.
        if initial_values.get('sale_order'):
            initial_values = dict(initial_values, sale_order=initial_values['sale_order'].sudo())
        return super()._mail_track(tracked_fields, initial_values)

    def _get_origin_sale_order(self):
        """Return the order a click-to-call started from, if this call may use it."""
        self.ensure_one()
        orders = self.env['sale.order']
        origin = self._get_origin_record()
        if not origin or origin._name != 'sale.order':
            return orders
        try:
            self._check_routed_document(origin)
        except ValidationError:
            return orders
        return origin

    def _find_sale_order(self):
        """Return the order this call may be linked to automatically."""
        self.ensure_one()
        orders = self._routed_business_model('sale.order')
        if self.sale_order_unlinked:
            return orders
        return self._get_origin_sale_order() or orders.get_order_by_partner(self.partner)

    def _match_call_records(self):
        super()._match_call_records()
        call = self
        try:
            # A failed query must not abort the transaction that logs the call.
            with self.env.cr.savepoint():
                if not call.sale_order:
                    order = call._find_sale_order()
                    if order:
                        debug(self, 'Call {} assign order <{}> "{}"'.format(
                            call.id, order.id, order.name))
                        call.sale_order = order
        except TransactionRollbackError:
            # Odoo retries the whole event in a fresh transaction.
            raise
        except Exception:
            logger.exception('Sale call matching error:')

    def create_sale_order_button(self):
        self.ensure_one()
        if not self.sale_order:
            order = self._find_sale_order()
            if order:
                self.sale_order = order
        context = {}
        if not self.sale_order:
            # Only a new order links back. On an existing order the call ID would
            # make a contact created from the form replace the caller.
            context.update(connect_call_id=self.id, connect_sale_order_call_id=self.id,
                           default_partner_id=self.partner.id)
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
            # Posting runs as superuser. Resolving the contact must not fail
            # for a user who cannot read the linked order.
            targets.append(record.sudo())
        return targets
