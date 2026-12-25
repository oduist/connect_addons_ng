from odoo.addons.connect.compat import group_rows
from odoo import api, fields, models


class Task(models.Model):
    _inherit = 'project.task'

    connect_calls = fields.One2many('connect.call', 'task')
    connect_calls_count = fields.Integer(
        compute='_get_connect_calls_count', string='Calls',
    )
    recorded_calls = fields.One2many('connect.recording', 'task')
    partner_phone = fields.Char(related='partner_id.phone')
    partner_mobile = fields.Char(related='partner_id.mobile')

    @api.depends('connect_calls')
    @api.depends_context('uid')
    def _get_connect_calls_count(self):
        counts = dict(group_rows(self.env['connect.call'],
            [('task', 'in', self.ids)], ['task'], ['__count']))
        for rec in self:
            rec.connect_calls_count = counts.get(rec._origin, 0)

    @api.model_create_multi
    def create(self, vals_list):
        recs = super().create(vals_list)
        if self.env.context.get('connect_call_id') and recs:
            call = self.env['connect.call'].browse(self.env.context['connect_call_id'])
            if not call.task:
                call.task = recs[0]
        return recs
