from odoo import api, fields, models


class Recording(models.Model):
    _inherit = 'connect.recording'

    task = fields.Many2one('project.task', compute='_compute_project_links', store=True)
    project = fields.Many2one('project.project', compute='_compute_project_links', store=True)

    @api.depends('call.task', 'call.project')
    def _compute_project_links(self):
        enabled = self.env['oduist.license'].check_license('connect_project', silent=True)
        for rec in self:
            rec.task = rec.call.task if enabled else False
            rec.project = rec.call.project if enabled and not rec.task else False
