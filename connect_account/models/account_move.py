from odoo.addons.connect.compat import group_rows
import logging

from odoo import api, fields, models

logger = logging.getLogger(__name__)

# Odoo keeps a fully paid invoice "in payment" until the bank statement is reconciled.
SETTLED_PAYMENT_STATES = ('in_payment', 'paid', 'reversed')


class AccountMove(models.Model):
    _inherit = 'account.move'

    # Accountants without Connect access must still be able to read whole invoices.
    connect_calls = fields.One2many('connect.call', 'invoice', groups='connect.group_user')
    connect_calls_count = fields.Integer(
        compute='_get_connect_calls_count', string='Calls', groups='connect.group_user',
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
        domain = [
            ('company_id', '=', self.env.company.id),
            ('partner_id', '=', partner.id),
            ('state', '=', 'posted'),
            ('move_type', '=', 'out_invoice'),
            ('payment_state', 'not in', SETTLED_PAYMENT_STATES),
        ]
        if self.env.context.get('connect_scoped_call'):
            domain.append(('partner_id.company_id', 'in', [False, self.env.company.id]))
        return self.search(domain, order='invoice_date desc, id desc', limit=1)

    def _is_open_customer_invoice(self):
        self.ensure_one()
        return (self.move_type == 'out_invoice' and self.state == 'posted'
                and self.payment_state not in SETTLED_PAYMENT_STATES)
