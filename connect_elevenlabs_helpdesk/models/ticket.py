from odoo.addons.connect.compat import check_access, has_access
from odoo import fields, models, release
from odoo.exceptions import ValidationError
from odoo.tools import html2plaintext, plaintext2html

PRIORITIES = {'0': 'low', '1': 'medium', '2': 'high', '3': 'urgent'}


class Ticket(models.Model):
    _inherit = 'helpdesk.ticket'

    elevenlabs_support_id = fields.Char('ElevenLabs support ticket ID', copy=False, groups='connect.group_admin')

    if release.version_info[0] >= 19:
        _elevenlabs_support_unique = models.Constraint(
            'UNIQUE(elevenlabs_support_id)', 'This ElevenLabs ticket already has a Helpdesk ticket.')
    else:
        _sql_constraints = [('elevenlabs_support_unique', 'UNIQUE(elevenlabs_support_id)',
                             'This ElevenLabs ticket already has a Helpdesk ticket.')]

    def action_elevenlabs_support(self):
        settings = self.env['connect.settings']
        settings._check_elevenlabs_admin()
        self.ensure_one()
        check_access(self, 'read')
        if self.elevenlabs_support_id:
            return settings._catalog_action('get_ticket', source=self, path={'ticket_id': self.elevenlabs_support_id})
        if not self.partner_id:
            raise ValidationError('Choose the customer before preparing a support ticket.')
        return settings._support_draft(
            self.partner_id, source=self, subject=self.name,
            description=html2plaintext(self.description or ''), priority=PRIORITIES.get(self.priority, 'low'),
        )


class Settings(models.Model):
    _inherit = 'connect.settings'

    def _catalog_local_action(self, operation, result):
        if (operation not in ('get_ticket', 'create_ticket') or not isinstance(result, dict)
                or not result.get('id') or not result.get('subject')):
            return super()._catalog_local_action(operation, result)
        tickets = self.env['helpdesk.ticket'].with_context(active_test=False)
        if not has_access(tickets, 'read'):
            return None
        # The user checks the team and customer before saving. Do not copy
        # messages, set followers or identify customers by an unverified email.
        ticket = tickets.search([('elevenlabs_support_id', '=', result['id']),
                                 ('company_id', 'in', [False, *self.env.companies.ids])], limit=1)
        action = {'type': 'ir.actions.act_window', 'res_model': 'helpdesk.ticket', 'views': [[False, 'form']]}
        if ticket:
            return dict(action, name='Open Helpdesk ticket', res_id=ticket.id)
        if operation != 'get_ticket' or not has_access(tickets, 'create'):
            return None
        description = result.get('description')
        priority = next((k for k, v in PRIORITIES.items() if v == result.get('priority')), '0')
        return dict(action, name='Prepare a Helpdesk ticket', context={
            'default_elevenlabs_support_id': result['id'], 'default_name': result['subject'],
            'default_description': str(plaintext2html(str(description))) if description else '',
            'default_priority': priority,
        })
