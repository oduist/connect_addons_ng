"""Provider-side user memory. Never cache recalled customer facts on an agent."""
import json

from odoo import api, fields, models
from odoo.exceptions import ValidationError
from odoo.tools.misc import hmac as auth_mac

from .settings import ADMIN, notice


class MemorySettings(models.Model):
    _inherit = 'connect.settings'

    elevenlabs_memory_days = fields.Integer(string='Workspace memory retention (days)', groups=ADMIN,
                                            help='Applies to all agents in the workspace. Enter 1 to 3650 days.')
    elevenlabs_memory_current = fields.Char(string='Current retention', readonly=True, groups=ADMIN)

    def elevenlabs_read_memory_policy(self):
        data = self._elevenlabs_api().request('get_settings_route')
        if 'user_memory' not in data:
            raise ValidationError('The workspace did not return its memory settings.')
        days = (data['user_memory'] or {}).get('retention_days')
        self._elevenlabs_settings().elevenlabs_memory_current = '%d days' % days if days else 'Provider default'
        return notice('Workspace memory policy refreshed.')

    def elevenlabs_apply_memory_policy(self):
        rec = self._elevenlabs_settings()
        days = rec.elevenlabs_memory_days
        if not 1 <= days <= 3650:
            raise ValidationError('Select a retention period of 1 to 3650 days.')
        self._elevenlabs_api().request('update_settings_route', body={'user_memory': {'retention_days': days}})
        rec.elevenlabs_memory_current = '%d days' % days
        return notice('Workspace memory retention updated.')


class AgentMemory(models.Model):
    _inherit = 'connect.elevenlabs_agent'

    memory_mode = fields.Selection([
        ('keep', 'Keep remote policy'), ('enable', 'Enable memory'), ('disable', 'Disable memory'),
    ], default='keep', copy=False, groups=ADMIN, string='User memory')
    memory_scale = fields.Selection([
        ('minimal', 'Minimal'), ('balanced', 'Balanced'), ('maximum', 'Maximum'),
    ], default='minimal', groups=ADMIN, string='Amount of prior context')
    memory_workspace_identity = fields.Boolean(default=True, string='Backend-verified IDs', groups=ADMIN)
    memory_challenge_identity = fields.Boolean(string='Challenge-verified IDs', groups=ADMIN)
    memory_provider_identity = fields.Boolean(string='Provider-asserted IDs', groups=ADMIN)
    memory_status = fields.Char(string='Published memory', compute='_compute_memory_status', groups=ADMIN)

    def _published_memory(self):
        self.ensure_one()
        config = json.loads(self.remote_details or '{}')
        return ((config.get('platform_settings') or {}).get('privacy') or {}).get('user_memory') or {}

    @api.depends('remote_details')
    def _compute_memory_status(self):
        for rec in self:
            memory = rec._published_memory()
            rec.memory_status = ('Enabled · ' + (memory.get('scale') or 'balanced') if memory.get('enabled')
                                 else 'Disabled' if memory else 'No policy returned')

    def _memory_config(self):
        self.ensure_one()
        if self.memory_mode == 'enable':
            if self.zero_retention:
                raise ValidationError('User memory is incompatible with zero retention.')
            rules = [{'verification_method': method} for enabled, method in (
                (self.memory_workspace_identity, 'workspace_asserted'),
                (self.memory_challenge_identity, 'challenge_verified'),
                (self.memory_provider_identity, 'provider_asserted'),
            ) if enabled]
            if not rules:
                raise ValidationError('Select an identity verification method for memory.')
            return {'enabled': True, 'scale': self.memory_scale or 'minimal', 'identity_policy': {'rules': rules}}
        if self.memory_mode == 'disable' or self.zero_retention and self._published_memory().get('enabled'):
            return {'enabled': False}
        return None

    def _chat_user_id(self):
        """Only authenticated Odoo sessions get an opaque workspace-asserted identity."""
        self.ensure_one()
        memory = self._published_memory()
        rules = (memory.get('identity_policy') or {}).get('rules')
        if (self._history_disabled() or not memory.get('enabled') or
                rules and not any(r.get('verification_method') == 'workspace_asserted' for r in rules)):
            return None
        return auth_mac(self.sudo().env, 'connect.elevenlabs.chat', (self.company_id.id, self.env.uid))
