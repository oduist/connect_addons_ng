from odoo.addons.connect import compat
from odoo import api, fields, models


class Task(models.Model):
    _inherit = 'project.task'

    # Project users without Connect access must still be able to read whole tasks.
    connect_calls = fields.One2many('connect.call', 'task', groups='connect.group_user')
    connect_calls_count = fields.Integer(
        compute='_get_connect_calls_count', string='Calls',
        groups='connect.group_user',
    )
    # Odoo 15 only hides a page with groups and still reads its fields.
    recorded_calls = fields.One2many(
        'connect.recording', 'task', groups='connect.group_user')
    partner_mobile = fields.Char(related='partner_id.mobile')

    @api.depends('connect_calls')
    @api.depends_context('uid')
    def _get_connect_calls_count(self):
        counts = dict(compat.read_group(self.env['connect.call'],
            [('task', 'in', self.ids)], ['task'], ['__count']))
        for rec in self:
            rec.connect_calls_count = counts.get(rec._origin, 0)

    @api.model_create_multi
    def create(self, vals_list):
        # connect_call_id is not enough: a quotation started from a call carries it
        # too, and confirming that quotation can generate service tasks.
        call_id = self.env.context.get('connect_task_call_id')
        if not call_id:
            return super().create(vals_list)
        # Subtasks are created inside this call. Without the keys in their
        # context they cannot take the link that belongs to the main task.
        recs = super(Task, self.with_context(
            connect_task_call_id=False, connect_call_id=False)).create(vals_list)
        recs = recs.with_env(self.env)
        if recs:
            # The context comes from the client. A deleted or hidden call must
            # not block the new task.
            call = self.env['connect.call'].browse(call_id).exists()
            if call and compat.has_access(call, 'read') and not call.task:
                call.task = recs[0]
        return recs
