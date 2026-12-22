from odoo import api, fields, models


class Recording(models.Model):
    _inherit = 'connect.recording'

    task = fields.Many2one('project.task', compute='_compute_project_links', store=True)
    project = fields.Many2one('project.project', compute='_compute_project_links', store=True)

    @api.depends('call.task', 'call.project')
    def _compute_project_links(self):
        for rec in self:
            rec.task = rec.call.task
            rec.project = rec.call.project if not rec.task else False
