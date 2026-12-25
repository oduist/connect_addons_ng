from odoo import _ as translate
from odoo.addons.connect.compat import has_access
from odoo import models


class Partner(models.Model):
    _inherit = 'res.partner'

    def _connect_document_types(self):
        types = super()._connect_document_types()
        types['projects'] = {
            'model': 'project.project', 'sequence': 50,
            'label': translate('Projects'), 'create': translate('New project'),
        }
        types['tasks'] = {
            'model': 'project.task', 'sequence': 60,
            'label': translate('Tasks'), 'create': translate('New task'),
        }
        # The standard task form writes role_ids even when the field is hidden.
        if 'project.role' in self.env and not has_access(self.env['project.role'], 'read'):
            types['tasks']['create'] = False
        return types
