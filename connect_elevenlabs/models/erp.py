"""Entry points for reviewed business actions. Opening a form never calls ElevenLabs."""
from odoo.addons.connect import compat
from odoo import api, models
from odoo.exceptions import AccessError, ValidationError
from odoo.tools import email_normalize

from ..api.client import operations


class Settings(models.Model):
    _inherit = 'connect.settings'

    @api.model
    def _catalog_action(self, operation, *, source=None, **defaults):
        self._check_elevenlabs_admin()
        if source is not None:
            source.ensure_one()
            compat.check_access(source, 'read')
            if source.company_id and source.company_id != self.env.company:
                raise AccessError('Switch to the company that owns this record.')
        spec = operations()[operation]
        return {
            'type': 'ir.actions.client', 'tag': 'connect_elevenlabs.api_catalog', 'name': spec['title'],
            'params': {'operation': operation, 'area': spec['area'], **defaults},
        }

    @api.model
    def _support_draft(self, partner, *, source=None, **values):
        # Do not silently substitute the commercial partner's address.
        self._check_elevenlabs_admin()
        partner.ensure_one()
        compat.check_access(partner, 'read')
        if partner.company_id and partner.company_id != self.env.company:
            raise AccessError('Select a customer of the current company.')
        email = email_normalize(partner.email or '')
        if not email:
            raise ValidationError('Set a valid contact email before preparing a support ticket.')
        return self._catalog_action('create_ticket', source=source, body={
            'requester': {'type': 'email', 'value': email, 'full_name': partner.name or email},
            'author': {'type': 'human_agent'}, **values,
        })


class Partner(models.Model):
    _inherit = 'res.partner'

    def action_elevenlabs_support(self):
        return self.env['connect.settings']._support_draft(self)


class Agent(models.Model):
    _inherit = 'connect.elevenlabs_agent'

    def action_elevenlabs_hold(self):
        action = self.env['connect.settings']._catalog_action('generate', source=self)
        if not self.agent_uid:
            raise ValidationError('Link this agent before selecting hold music.')
        action['params']['agent'] = self.agent_uid
        return action
