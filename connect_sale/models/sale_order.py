from odoo.addons.connect.compat import group_rows
import logging

from odoo import api, fields, models

logger = logging.getLogger(__name__)


class SaleOrder(models.Model):
    _inherit = 'sale.order'

    connect_calls = fields.One2many('connect.call', 'sale_order')
    connect_calls_count = fields.Integer(
        compute='_get_connect_calls_count', string='Calls',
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
        return self.search(
            [('company_id', '=', self.env.company.id),
             ('partner_id', '=', partner.id), ('state', 'in', ('draft', 'sent', 'sale'))],
            order='id desc', limit=1,
        )

    @api.model_create_multi
    def create(self, vals_list):
        recs = super().create(vals_list)
        if self.env.context.get('connect_call_id') and recs:
            call = self.env['connect.call'].browse(self.env.context['connect_call_id'])
            if not call.sale_order:
                call.sale_order = recs[0]
        return recs
