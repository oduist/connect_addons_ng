# -*- coding: utf-8 -*-
import re
import urllib.parse
import hashlib

from odoo.addons.connect import compat
from odoo import models, fields, api, release
from odoo.exceptions import ValidationError
from .settings import notice
from .conversation import display

if release.version_info[0] >= 19:
    from odoo.models import Constraint


class ElevenlabsAgentTool(models.Model):
    _name = 'connect.elevenlabs_agent_tool'
    _description = 'Elevenlabs Agent Tool'
    _order = 'name ASC'

    name = fields.Char(required=True)
    tool_id = fields.Char(copy=False, readonly=True, index=True)
    dependencies = fields.Text(readonly=True, copy=False, groups='connect.group_admin')
    executions = fields.Text(readonly=True, copy=False, groups='connect.group_admin')
    remote_type = fields.Char(readonly=True, copy=False)
    synced = fields.Boolean(default=False, copy=False, string='Synced to ElevenLabs')
    description = fields.Text(required=True)
    tool_type = fields.Selection(
        [('client', 'Client'), ('webhook', 'Webhook'), ('system', 'System'), ('linked', 'External tool')], default='webhook', required=True)
    path = fields.Char()
    url = fields.Char(string='URL')
    method = fields.Selection(
        [('GET', 'GET'), ('POST', 'POST'), ('PATCH', 'PATCH'), ('PUT', 'PUT'), ('DELETE', 'DELETE')],
        default='POST', required=True)
    params = fields.One2many('connect.agent_tool_params', 'tool', string='Parameters', copy=True)
    body_params_description = fields.Text(string='Parameters Description')
    response_timeout_secs = fields.Integer(required=True, default=20, string='Response Timeout')
    param_type = fields.Selection([
        # ('query', 'Query'),
        # ('path', 'Path'),
        ('body', 'Body')  # Only JSON is implemented for now.
    ], default='body', required=True)
    client_expects_response = fields.Boolean(string='Expects Response',
                                             help='If true, calling this tool should block the conversation until the client responds with some response which is passed to the llm. If false then we will continue the conversation without waiting for the client to respond, this is useful to show content to a user but not block the conversation')
    disable_interruptions = fields.Boolean(default=False,
                                           help='If true, user cannot interrupt the agent while this tool is being executed')
    voicemail_message = fields.Text(string='Voicemail Message',
                                    help='Message to play when voicemail is detected. Leave empty for no message.')
    use_out_of_band_dtmf = fields.Boolean(string='Out of Band DTMF', default=False,
                                          help='Use out-of-band DTMF tones instead of in-band audio tones')

    # Use modern constraint syntax for Odoo 19, fallback to legacy for older versions
    if release.version_info[0] >= 19:
        _name_unique = Constraint('UNIQUE(name)', 'This name is already used!')
    else:
        _sql_constraints = [
            ('name_unique', 'UNIQUE(name)', 'This name is already used!')
        ]

    def copy_data(self, default=None):
        vals_list = super().copy_data(default)
        if 'name' not in (default or {}):
            taken = set()
            for vals in vals_list:
                base, number = vals['name'][:55] + '_copy', 1
                name = base
                while name in taken or compat.search_count(self, [('name', '=', name)], limit=1):
                    number += 1
                    name = '%s%d' % (base, number)
                taken.add(name)
                vals['name'] = name
        return vals_list

    def get_tool_url(self):
        api_url = self.env['connect.settings'].sudo().get_param('api_url') or ''
        address = self.path or self.url or ''
        if any(c.isspace() or ord(c) < 32 or c == '\\' for c in address):
            raise ValidationError('Use a tool address without whitespace or backslashes.')
        try:
            target = urllib.parse.urlsplit(address)
            _ = target.port
        except ValueError as exc:
            raise ValidationError('Use a valid tool address.') from exc
        if target.fragment or target.username is not None or target.password is not None or any(
                re.search(r'(?i)secret|token|key|password|credential|signature|authorization', key)
                for key, value in urllib.parse.parse_qsl(target.query, keep_blank_values=True)):
            raise ValidationError('Remove credentials and fragments from the tool address.')
        if self.path:
            if target.scheme or target.netloc or self.path.startswith('//'):
                raise ValidationError('Use a relative Odoo path or the external URL field.')
            return urllib.parse.urljoin(api_url, self.path)
        elif self.url:
            if target.scheme != 'https' or not target.hostname:
                raise ValidationError('Use an HTTPS tool URL without credentials.')
            return self.url
        else:
            # Constraint to set path or URL!
            raise ValidationError('Tool {} path or URL is not set!'.format(self.name))

    @api.constrains('name')
    def _check_name(self):
        for rec in self:
            if not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", rec.name):
                raise ValidationError(
                    'Use up to 64 alphanumerics, underscores and hyphens for the tool name.')

    @api.constrains('response_timeout_secs', 'tool_type')
    def _check_response_timeout_secs(self):
        for rec in self:
            max_response_timeout_secs = 120 if rec.tool_type == 'webhook' else 30
            min_response_timeout_secs = 5 if rec.tool_type == 'webhook' else 1
            if rec.response_timeout_secs and rec.response_timeout_secs > max_response_timeout_secs or rec.response_timeout_secs < min_response_timeout_secs:
                raise ValidationError(
                    f'Please enter a response timeout value between {min_response_timeout_secs} and {max_response_timeout_secs}')


    @api.model
    def _import_tools(self, client):
        known = {tool.tool_id: tool for tool in self.search([]) if tool.tool_id}
        count = 0
        for item in client.pages('get_tools_route', 'tools', query={'page_size': 100}):
            uid = item['id']
            config = item['tool_config']
            if uid in known:
                continue
            # External configurations can contain credentials. Store a reference only.
            name = re.sub(r'[^a-zA-Z0-9_-]', '_', config.get('name') or 'remote')[:64]
            if self.search_count([('name', '=', name)]):
                name = name[:50] + '_' + hashlib.sha256(uid.encode()).hexdigest()[:12]
            known[uid] = self.create({
                'name': name, 'tool_id': uid, 'synced': True, 'tool_type': 'linked',
                'remote_type': config.get('type'), 'description': 'Managed in ElevenLabs',
            })
            count += 1
        return count

    def _compute_agent_tools_config(self):
        self.ensure_one()
        self.env['connect.settings']._check_elevenlabs_admin()
        if self.tool_type not in ('webhook', 'client'):
            raise ValidationError('Publish local webhook or client tools only.')
        properties, required, placeholders = {}, [], {}
        for param in self.params:
            if not param.name or param.name in properties:
                raise ValidationError('Each parameter needs a unique identifier.')
            prop = {'type': param.data_type}
            if param.value_type == 'constant_value':
                prop = param._constant_schema()
            elif param.value_type == 'dynamic_variable':
                name = param.dynamic_variable or param.name
                prop['dynamic_variable'] = name
                if not name.startswith('system__'):
                    placeholders[name] = 'default'
            else:
                prop['description'] = param.description or param.name
            properties[param.name] = prop
            if param.required:
                required.append(param.name)
        schema = {'type': 'object', 'properties': properties, 'required': required}
        if self.body_params_description:
            schema['description'] = self.body_params_description
        config = {
            'name': self.name, 'description': self.description, 'type': self.tool_type,
            'response_timeout_secs': self.response_timeout_secs, 'disable_interruptions': self.disable_interruptions,
            'dynamic_variables': {'dynamic_variable_placeholders': placeholders},
        }
        if self.tool_type == 'client':
            config.update(expects_response=self.client_expects_response, parameters=schema)
        else:
            api_schema = {'method': self.method, 'url': self.get_tool_url(), 'request_headers': {}}
            if self.path:
                api_schema['request_headers']['x-elevenlabs-agent-token'] = (
                    self.env['connect.settings'].sudo().get_param('elevenlabs_agent_token'))
                config['follow_redirects'] = False
            if properties and self.method == 'GET':
                # The API rejects any other key in a query schema.
                api_schema['query_params_schema'] = {'properties': properties, 'required': required}
            elif properties:
                api_schema['request_body_schema'] = schema
            config['api_schema'] = api_schema
        return config

    def _sync_to_elevenlabs(self):
        self.ensure_one()
        settings = self.env['connect.settings']
        client = settings._elevenlabs_api()
        if self.path:
            settings._elevenlabs_settings()._check_elevenlabs_url()
        body = {'tool_config': self._compute_agent_tools_config()}
        if self.tool_id:
            if not settings._elevenlabs_owned('tool', self.tool_id):
                # An upgraded site knows its previous tool IDs. Permit an
                # explicit update only after verifying the same Odoo endpoint.
                # This never grants deletion rights to a legacy link.
                if not self.path or not self.synced or self.tool_type != 'webhook':
                    raise ValidationError('External tools are read-only. Publish a local copy to make changes.')
                live = client.request('get_tool_route', {'tool_id': self.tool_id})['tool_config']
                if live.get('name') != self.name or (live.get('api_schema') or {}).get('url') != self.get_tool_url():
                    raise ValidationError('The linked tool no longer matches this Odoo endpoint.')
            client.request('update_tool_route', {'tool_id': self.tool_id}, body=body)
        else:
            settings._elevenlabs_check_conflict(self)
            response = client.request('add_tool_route', body=body)
            self.tool_id = response['id']
            settings._elevenlabs_owned('tool', self.tool_id, add=True)
        self.synced = True

    def update_elevenlabs_tool(self):
        self._sync_to_elevenlabs()
        return notice('Tool published.')

    def action_executions(self):
        self.ensure_one()
        client = self.env['connect.settings']._elevenlabs_api()
        data = client.request('get_tool_executions_route', {'tool_id': self.tool_id}, query={'page_size': 25})
        # Never persist tool arguments, customer data or request headers here.
        self.executions = display([{key: row.get(key) for key in (
            'conversation_id', 'agent_id', 'timestamp', 'latency_secs', 'is_error', 'error_type',
        )} for row in data['executions']])
        return True

    def _tool_dependencies(self):
        client = self.env['connect.settings']._elevenlabs_api()
        return list(client.pages('get_tool_dependent_agents_route', 'agents',
                                 path={'tool_id': self.tool_id}, query={'include_branches': True}))

    def action_dependencies(self):
        self.ensure_one()
        deps = self._tool_dependencies()
        self.dependencies = '\n'.join(item.get('name') or item.get('id') or 'Restricted agent' for item in deps) or 'No dependent agents'
        return True

    def action_unlink_remote(self):
        self.env['connect.settings']._check_elevenlabs_admin()
        self.write({'synced': False, 'tool_id': False, 'dependencies': False})
        return True

    def delete_elevenlabs_tool(self):
        self.ensure_one()
        settings = self.env['connect.settings']
        if not settings._elevenlabs_owned('tool', self.tool_id):
            raise ValidationError('This tool was not created by this database.')
        if self._tool_dependencies() or self.env['connect.elevenlabs_agent'].search_count([('tools', 'in', self.ids)]):
            raise ValidationError('Remove agent references before deleting the tool.')
        settings._elevenlabs_check_conflict(self)
        settings._elevenlabs_api().request('delete_tool_route', {'tool_id': self.tool_id})
        settings._elevenlabs_owned('tool', self.tool_id, remove=True)
        return self.action_unlink_remote()

    def remove_all_from_elevenlabs(self):
        self.env['connect.settings']._check_elevenlabs_admin()
        raise ValidationError('Select a managed tool and check its dependencies before deleting it.')


class ElevenlabsAgentToolparams(models.Model):
    _name = 'connect.agent_tool_params'
    _description = 'Elevenlabs Agent Tool Parameters'

    name = fields.Char(string='Identifier')
    data_type = fields.Selection(
        [('string', 'String'), ('boolean', 'Boolean'), ('integer', 'Integer')], default='string', required=True)
    required = fields.Boolean()
    value_type = fields.Selection(
        [('dynamic_variable', 'Dynamic Variable'), ('constant_value', 'Constant Value'), ('description', 'LLM Prompt')],
        default='description', required=True)
    constant_value = fields.Char()
    dynamic_variable = fields.Char()
    description = fields.Text()
    tool = fields.Many2one('connect.elevenlabs_agent_tool', ondelete='cascade')

    def _constant_schema(self):
        value = self.constant_value
        if not value:
            raise ValidationError('A constant parameter requires a value.')
        if self.data_type == 'integer':
            try:
                value = int(value)
            except ValueError:
                raise ValidationError('Integer constants must be whole numbers.') from None
        elif self.data_type == 'boolean':
            if value.lower() not in ('true', 'false'):
                raise ValidationError('Boolean constants must be true or false.')
            value = value.lower() == 'true'
        return {'type': self.data_type, 'constant_value': value}

    @api.onchange('name')
    def _set_dynamic_variable(self):
        self.dynamic_variable = self.name
