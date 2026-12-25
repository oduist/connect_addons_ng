from odoo.addons.connect.compat import group_rows
import logging

from odoo import api, fields, models

logger = logging.getLogger(__name__)


class AccountMove(models.Model):
    _inherit = 'account.move'

    connect_calls = fields.One2many('connect.call', 'invoice')
    connect_calls_count = fields.Integer(
        compute='_get_connect_calls_count', string='Calls',
    )
    partner_phone = fields.Char(related='partner_id.phone')
    partner_mobile = fields.Char(related='partner_id.mobile')

    @api.depends('connect_calls')
    @api.depends_context('uid')
    def _get_connect_calls_count(self):
        counts = dict(group_rows(self.env['connect.call'],
            [('invoice', 'in', self.ids)], ['invoice'], ['__count']))
        for rec in self:
            rec.connect_calls_count = counts.get(rec._origin, 0)

    @api.model
    def get_invoice_by_partner(self, partner):
        if not partner:
            return self.env['account.move']
        return self.search(
            [
                ('company_id', '=', self.env.company.id),
                ('partner_id', '=', partner.id),
                ('state', '=', 'posted'),
                ('move_type', '=', 'out_invoice'),
                ('payment_state', 'not in', ('paid', 'reversed')),
            ],
            order='invoice_date desc, id desc', limit=1,
        )
