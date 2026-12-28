from odoo.addons.connect.compat import group_rows, has_access
import logging

from odoo import api, fields, models

logger = logging.getLogger(__name__)


class SaleOrder(models.Model):
    _inherit = 'sale.order'

    # Sales users without Connect access must still be able to read whole orders.
    connect_calls = fields.One2many('connect.call', 'sale_order', groups='connect.group_user')
    connect_calls_count = fields.Integer(
        compute='_get_connect_calls_count', string='Calls', groups='connect.group_user',
    )
    partner_phone = fields.Char(related='partner_id.phone')
    partner_mobile = fields.Char(related='partner_id.mobile')

    @api.depends('connect_calls')
    @api.depends_context('uid')
    def _get_connect_calls_count(self):
        counts = dict(group_rows(self.env['connect.call'],
            [('sale_order', 'in', self.ids)], ['sale_order'], ['__count']))
        for rec in self:
            rec.connect_calls_count = counts.get(rec._origin, 0)

    @api.model
    def get_order_by_partner(self, partner):
        if not partner:
            return self.env['sale.order']
        domain = [('company_id', '=', self.env.company.id),
                  ('partner_id', '=', partner.id), ('state', 'in', ('draft', 'sent', 'sale'))]
        if self.env.context.get('connect_scoped_call'):
            domain.append(('partner_id.company_id', 'in', [False, self.env.company.id]))
        return self.search(domain, order='id desc', limit=1)

    @api.model_create_multi
    def create(self, vals_list):
        recs = super().create(vals_list)
        # connect_call_id is not enough: contacts opened from a call carry it too,
        # and a quotation created from those is not about the call.
        call_id = self.env.context.get('connect_sale_order_call_id')
        if call_id and recs:
            # The context comes from the client. A deleted or hidden call must
            # not block the new order.
            call = self.env['connect.call'].browse(call_id).exists()
            if call and has_access(call, 'read') and not call.sale_order:
                call.sale_order = recs[0]
        return recs
