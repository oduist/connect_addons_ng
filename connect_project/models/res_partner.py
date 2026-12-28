from odoo import models


class Partner(models.Model):
    _inherit = 'res.partner'

    def _connect_document_types(self):
        types = super()._connect_document_types()
        types['projects'] = {
            'model': 'project.project', 'sequence': 50,
            'domain': [('is_template', '=', False)],
            'label': self.env._('Projects'), 'create': self.env._('New project'),
        }
        types['tasks'] = {
            'model': 'project.task', 'sequence': 60,
            'domain': [('has_template_ancestor', '=', False), ('has_project_template', '=', False)],
            'label': self.env._('Tasks'), 'create': self.env._('New task'),
        }
        # The standard task form writes role_ids even when the field is hidden.
        if 'project.role' in self.env and not self.env['project.role'].has_access('read'):
            types['tasks']['create'] = False
        return types
