from odoo.addons.connect import compat
from odoo import api, fields, models


class Project(models.Model):
    _inherit = 'project.project'

    # Project users without Connect access must still be able to read whole projects.
    connect_calls = fields.One2many('connect.call', 'project', groups='connect.group_user')
    connect_calls_count = fields.Integer(
        compute='_get_connect_calls_count', string='Calls',
        groups='connect.group_user',
    )
    # Odoo 15 only hides a page with groups and still reads its fields.
    recorded_calls = fields.One2many(
        'connect.recording', 'project', groups='connect.group_user')
    partner_phone = fields.Char(related='partner_id.phone')
    partner_mobile = fields.Char(related='partner_id.mobile')

    @api.depends('connect_calls')
    @api.depends_context('uid')
    def _get_connect_calls_count(self):
        counts = dict(compat.read_group(self.env['connect.call'],
            [('project', 'in', self.ids)], ['project'], ['__count']))
        for rec in self:
            rec.connect_calls_count = counts.get(rec._origin, 0)
