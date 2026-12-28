from odoo.addons.connect import compat
import hashlib
import uuid
from datetime import timedelta
from urllib.parse import urljoin, urlsplit

from elevenlabs import ElevenLabs

from odoo import api, fields, models
from odoo.addons.connect.models.settings import PROTECTED_FIELDS
from odoo.exceptions import AccessError, ValidationError

from ..api.client import Client, ProviderError

if 'display_elevenlabs_api_key' not in PROTECTED_FIELDS:
    PROTECTED_FIELDS.append('display_elevenlabs_api_key')

ADMIN = 'connect.group_admin'
SECRET = 'base.group_erp_manager'


def notice(message, level='success'):
    return {'type': 'ir.actions.client', 'tag': 'display_notification', 'params': {
        'title': 'ElevenLabs', 'message': message, 'type': level, 'sticky': level == 'warning',
        'next': {'type': 'ir.actions.client', 'tag': 'reload'},
    }}


def in_cron(env):
    """Whether a scheduled job owns the transaction. Odoo 15 marks it with ``lastcall`` only."""
    return bool(env.context.get('cron_id')) or 'lastcall' in env.context


class ElevenLabsSettings(models.Model):
    _inherit = 'connect.settings'

    elevenlabs_api_key = fields.Char(groups=SECRET, copy=False)
    display_elevenlabs_api_key = fields.Char(groups=ADMIN, copy=False)
    elevenlabs_enabled = fields.Boolean(string='Enable ElevenLabs')
    elevenlabs_voice = fields.Many2one('connect.elevenlabs_voice', ondelete='set null', string='Default voice')
    elevenlabs_workspace = fields.Char(readonly=True, groups=ADMIN, copy=False)
    elevenlabs_reception_workspace = fields.Char(
        string='Reception customer workspace', company_dependent=True, copy=False, groups='base.group_system',
        help='Customer workspace for the current company. Requires an ElevenLabs reseller key.')
    elevenlabs_reseller_enabled = fields.Boolean(
        string='Manage reseller accounts', company_dependent=True, copy=False, groups='base.group_system',
        help='Allow system administrators to manage reseller customers, subscriptions and billing.')
    elevenlabs_checked_key = fields.Char(readonly=True, groups=SECRET, copy=False)
    elevenlabs_subscription = fields.Char(readonly=True, groups=ADMIN)
    elevenlabs_environments = fields.Char(readonly=True, groups=ADMIN)
    elevenlabs_permissions = fields.Text(readonly=True, groups=ADMIN)
    elevenlabs_import_ids = fields.Char(string='Agent IDs', groups=ADMIN,
                                        help='Comma-separated IDs. Leave empty to read all active agents.')
    elevenlabs_agent_token = fields.Char(required=True, groups=SECRET, copy=False,
                                         default=lambda self: str(uuid.uuid4()))
    elevenlabs_previous_token = fields.Char(groups=SECRET, copy=False)
    elevenlabs_previous_until = fields.Datetime(groups=ADMIN, copy=False, readonly=True)
    elevenlabs_conversation_initiation_webhook_url = fields.Char(compute='_compute_elevenlabs_urls')
    elevenlabs_post_call_url = fields.Char(compute='_compute_elevenlabs_urls')
    elevenlabs_post_call_webhook_id = fields.Char(groups=ADMIN, readonly=True, copy=False)
    elevenlabs_post_call_webhook_secret = fields.Char(groups=SECRET, readonly=True, copy=False)
    elevenlabs_store_audio = fields.Boolean(string='Save conversation audio', groups=ADMIN)
    elevenlabs_owned_resources = compat.Json(groups=SECRET, copy=False, readonly=True)
    transcript_provider = fields.Selection(
        selection_add=[('elevenlabs', 'ElevenLabs')], ondelete={'elevenlabs': 'set default'})

    def _check_elevenlabs_admin(self):
        if not self.env.su and not self.env.user.has_group(ADMIN):
            raise AccessError('Only Connect administrators can manage ElevenLabs.')

    def _elevenlabs_settings(self):
        self._check_elevenlabs_admin()
        rec = self.sudo().search([], limit=1)
        if not rec:
            rec = self.sudo().with_context(no_constrains=True).create({})
        return rec

    def open_elevenlabs_form(self):
        return {
            'type': 'ir.actions.act_window', 'res_model': 'connect.settings',
            'res_id': self._elevenlabs_settings().id, 'name': 'ElevenLabs', 'view_mode': 'form',
            'view_id': self.env.ref('connect_elevenlabs.connect_elevenlabs_settings_form').id,
            'target': 'current',
        }

    @api.depends('api_url')
    def _compute_elevenlabs_urls(self):
        for rec in self:
            base = (rec.api_url or '').rstrip('/') + '/connect_elevenlabs/'
            rec.elevenlabs_conversation_initiation_webhook_url = urljoin(base, 'conversation_initiation')
            rec.elevenlabs_post_call_url = urljoin(base, 'post_call')

    def _elevenlabs_key(self, checking=False):
        rec = self._elevenlabs_settings()
        if not rec.elevenlabs_enabled:
            raise ValidationError('Enable ElevenLabs first.')
        key = (rec.elevenlabs_api_key or '').strip()
        if not key:
            raise ValidationError('Set an ElevenLabs API key first.')
        if (not checking and rec.elevenlabs_workspace and
                rec.elevenlabs_checked_key != hashlib.sha256(key.encode()).hexdigest()):
            raise ValidationError('Test the new key before using it with this workspace.')
        return key

    def _elevenlabs_api(self):
        return Client(self._elevenlabs_key())

    def get_elevenlabs_client(self):
        return ElevenLabs(api_key=self._elevenlabs_key(), timeout=90)

    def elevenlabs_check(self):
        key = self._elevenlabs_key(checking=True)
        client = Client(key)
        info = client.request('get_user_info')
        workspace = info.get('workspace_id')
        rec = self._elevenlabs_settings()
        if not workspace or (rec.elevenlabs_workspace and workspace != rec.elevenlabs_workspace):
            raise ValidationError('This key does not identify the linked workspace. Check the key.')
        sub = info.get('subscription') or {}
        values = {
            'elevenlabs_workspace': workspace,
            'elevenlabs_checked_key': hashlib.sha256(key.encode()).hexdigest(),
            'elevenlabs_subscription': '%s · %s / %s credits' % (
                sub.get('tier', '—'), sub.get('character_count', '—'), sub.get('character_limit', '—')),
        }
        status = []
        for operation, query in [('list_environments', {}), ('get_settings_route', {}),
                                 ('get_agents_route', {'page_size': 1}), ('get_tools_route', {'page_size': 1}),
                                 ('get_user_voices_v2', {'page_size': 1})]:
            try:
                result = client.request(operation, query=query)
            except ProviderError as error:
                status.append(str(error))
                continue
            status.append('%s · read allowed' % operation)
            if operation == 'list_environments':
                values['elevenlabs_environments'] = ', '.join(x['name'] for x in result['environments'])
            if operation == 'get_settings_route':
                status.append('MCP · %s' % ('enabled' if result.get('can_use_mcp_servers') else 'disabled'))
                if (result.get('webhooks') or {}).get('post_call_webhook_id'):
                    status.append('Workspace post-call delivery already configured')
        rec.write(dict(values, elevenlabs_permissions='\n'.join(status)))
        return notice('Connection verified. Review the read permissions below.')

    def _elevenlabs_check_conflict(self, record=None):
        """Call this before a request that adds or removes an owned resource.

        Odoo replays an action after a database conflict, which must happen before ElevenLabs
        accepts the request. The record that stores the remote ID stays locked. The settings
        row is only checked: caller lookups and heartbeats of other providers write to it
        and must never wait for ElevenLabs.
        """
        if record:
            record.ensure_one()
            self.env.cr.execute('SELECT id FROM %s WHERE id = %%s FOR NO KEY UPDATE' % record._table, (record.id,))
        settings = self._elevenlabs_settings()
        self.env.cr.execute('SAVEPOINT elevenlabs_conflict')
        self.env.cr.execute('SELECT id FROM connect_settings WHERE id = %s FOR NO KEY UPDATE', (settings.id,))
        # Releases the row lock.
        self.env.cr.execute('ROLLBACK TO SAVEPOINT elevenlabs_conflict')
        self.env.cr.execute('RELEASE SAVEPOINT elevenlabs_conflict')

    def _elevenlabs_owned(self, kind, uid, add=False, remove=False):
        """Only server-created IDs in this database may be deleted remotely."""
        rec = self._elevenlabs_settings()
        origin = rec.env['ir.config_parameter'].get_param('database.uuid')
        resources = dict(rec.elevenlabs_owned_resources or {})
        key = '%s/%s/%s' % (origin, kind, uid)
        if add or remove:
            if add:
                resources[key] = True
            else:
                resources.pop(key, None)
            rec.elevenlabs_owned_resources = resources
        return bool(uid and resources.get(key))

    def elevenlabs_get_voices(self):
        count = self.env['connect.elevenlabs_voice'].get_voices()
        return notice('%s voices refreshed.' % count)

    def elevenlabs_get_models(self):
        count = self.env['connect.elevenlabs_model']._load_models(self._elevenlabs_api())
        return notice('%s models refreshed.' % count)

    def elevenlabs_get_dictionaries(self):
        count = self.env['connect.elevenlabs_model']._load_dictionaries(self._elevenlabs_api())
        return notice('%s dictionaries refreshed.' % count)

    def elevenlabs_sync_ai_agents(self):
        ids = self._elevenlabs_settings().elevenlabs_import_ids or ''
        result = self.env['connect.elevenlabs_agent']._import_agents(
            self._elevenlabs_api(), [uid.strip() for uid in ids.split(',') if uid.strip()])
        return notice('%d agents imported. %d local drafts or linked agents left for review.' % result)

    def elevenlabs_sync_tools(self):
        count = self.env['connect.elevenlabs_agent_tool']._import_tools(self._elevenlabs_api())
        return notice('%s remote tools linked.' % count)

    def elevenlabs_sync(self):
        """Compatibility entry point. Never change remote resources on refresh."""
        self.elevenlabs_check()
        messages = []
        for method in (self.elevenlabs_get_models, self.elevenlabs_get_voices,
                       self.elevenlabs_get_dictionaries, self.elevenlabs_sync_tools,
                       self.action_sync_from_elevenlabs, self.elevenlabs_sync_ai_agents):
            try:
                with self.env.cr.savepoint():
                    method()
            except ValidationError as error:
                # One unreadable catalog must not discard the others.
                messages.append(str(error))
        return notice('\n'.join(messages) or 'Import complete.', 'warning' if messages else 'success')

    def elevenlabs_reset_token(self):
        rec = self._elevenlabs_settings()
        if rec.elevenlabs_previous_until and rec.elevenlabs_previous_until > fields.Datetime.now():
            raise ValidationError('Finish the current token rotation first.')
        rec.write({
            'elevenlabs_previous_token': rec.elevenlabs_agent_token,
            'elevenlabs_previous_until': fields.Datetime.now() + timedelta(hours=24),
            'elevenlabs_agent_token': str(uuid.uuid4()),
        })
        return notice('Publish internal tools and refresh each selected webhook within 24 hours.', 'warning')

    def elevenlabs_finish_rotation(self):
        self._elevenlabs_settings().write({'elevenlabs_previous_token': False, 'elevenlabs_previous_until': False})
        return notice('The previous token is no longer accepted.')

    def _check_elevenlabs_url(self):
        url = urlsplit(self.elevenlabs_post_call_url)
        if url.scheme != 'https' or not url.hostname or url.username or url.query or url.fragment:
            raise ValidationError('Set the public Connect API URL to an HTTPS address first.')

    def elevenlabs_prepare_webhook(self):
        rec = self._elevenlabs_settings()
        rec._check_elevenlabs_url()
        client = self._elevenlabs_api()
        url = rec.elevenlabs_post_call_url
        existing = client.request('get_workspace_webhooks_route')['webhooks']
        # Earlier versions could leave several endpoints for this URL. Check the one in use first.
        existing.sort(key=lambda hook: hook['webhook_id'] != rec.elevenlabs_post_call_webhook_id)
        for hook in existing:
            if hook['webhook_url'] != url:
                continue
            if (hook['webhook_id'] != rec.elevenlabs_post_call_webhook_id or
                    not rec.elevenlabs_post_call_webhook_secret or hook.get('is_disabled') or
                    hook.get('is_auto_disabled') or hook.get('auth_type') != 'hmac'):
                raise ValidationError('A webhook for this URL already exists. Verify its status and secret first.')
            return notice('The existing signed endpoint is ready.')
        # The signing secret is returned only once. Check for conflicts after the listing request.
        self._elevenlabs_check_conflict()
        data = client.request('create_workspace_webhook_route', body={'settings': {
            'auth_type': 'hmac', 'name': 'Connect post-call', 'webhook_url': url,
        }})
        if not data.get('webhook_secret') or not data.get('webhook_id'):
            raise ValidationError('No signing secret received. Check the workspace before retrying.')
        rec.write({'elevenlabs_post_call_webhook_id': data['webhook_id'],
                   'elevenlabs_post_call_webhook_secret': data['webhook_secret']})
        rec._elevenlabs_owned('webhook', data['webhook_id'], add=True)
        return notice('Endpoint registered. Select delivery on the intended agents.')

    def _elevenlabs_hooks(self):
        rec = self._elevenlabs_settings()
        rec._check_elevenlabs_url()
        if not rec.elevenlabs_post_call_webhook_id or not rec.elevenlabs_post_call_webhook_secret:
            raise ValidationError('Register a signed endpoint first.')
        events = ['transcript', 'call_initiation_failure', 'answering_machine_detection']
        if rec.elevenlabs_store_audio:
            events.append('audio')
        return {
            'conversation_initiation_client_data_webhook': {
                'url': rec.elevenlabs_conversation_initiation_webhook_url,
                'request_headers': {'x-elevenlabs-agent-token': rec.elevenlabs_agent_token},
            },
            'webhooks': {'post_call_webhook_id': rec.elevenlabs_post_call_webhook_id,
                         'events': events, 'transcript_format': 'json', 'include_envelope': True},
        }

    def elevenlabs_set_workspace_hooks(self):
        self._elevenlabs_api().request('update_settings_route', body=self._elevenlabs_hooks())
        return notice('Workspace delivery updated.')
