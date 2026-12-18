from odoo import models


class Partner(models.Model):
    _inherit = 'res.partner'

    def _connect_document_types(self):
        types = super()._connect_document_types()
        types['projects'] = {
            'bridge': 'connect_project', 'model': 'project.project', 'sequence': 50,
            'label': self.env._('Projects'), 'create': self.env._('New project'),
        }
        types['tasks'] = {
            'bridge': 'connect_project', 'model': 'project.task', 'sequence': 60,
            'label': self.env._('Tasks'), 'create': self.env._('New task'),
        }
        # The standard task form writes role_ids even when the field is hidden.
        if 'project.role' in self.env and not self.env['project.role'].has_access('read'):
            types['tasks']['create'] = False
        return types
