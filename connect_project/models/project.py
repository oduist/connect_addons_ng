from odoo.addons.connect.compat import group_rows
from odoo import api, fields, models


class Project(models.Model):
    _inherit = 'project.project'

    connect_calls = fields.One2many('connect.call', 'project')
    connect_calls_count = fields.Integer(
        compute='_get_connect_calls_count', string='Calls',
    )
    recorded_calls = fields.One2many('connect.recording', 'project')
    partner_phone = fields.Char(related='partner_id.phone')
    partner_mobile = fields.Char(related='partner_id.mobile')

    @api.depends('connect_calls')
    @api.depends_context('uid')
    def _get_connect_calls_count(self):
        counts = dict(group_rows(self.env['connect.call'],
            [('project', 'in', self.ids)], ['project'], ['__count']))
        for rec in self:
            rec.connect_calls_count = counts.get(rec._origin, 0)
