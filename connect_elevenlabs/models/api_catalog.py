"""Connect administrator API catalog. Never take a URL or HTTP method from RPC."""
import base64
import hmac
import json
import secrets
import time
from datetime import timedelta
from urllib.parse import urlsplit

from odoo import api, fields, models
from odoo.exceptions import AccessError, ValidationError
from odoo.tools.misc import hmac as auth_mac

from ..api.changes import digest, redact
from ..api.client import MAX_BYTES, ProviderError, operations, prepare
from ..api.erp import check_inputs, followups, receipt_id
from ..api.policy import CREATES, MANAGED, REMOVES, policy

LIFETIME = 300
MEDIA = {
    'audio/mpeg': ('audio/mpeg', 'mp3'), 'image/png': ('image/png', 'png'),
    'application/zip': ('application/zip', 'zip'), 'text/plain': ('text/plain', 'txt'),
    'application/x-zip': ('application/zip', 'zip'),
    'text/html': ('text/plain', 'txt'), 'text/csv': ('text/plain', 'csv'),
    'audio/*': ('application/octet-stream', 'bin'),
    'application/octet-stream': ('application/octet-stream', 'bin'),
}
EXTRA_PRIVATE = {'value', 'values', 'auth', 'authorization', 'request_headers', 'response_headers',
                 'api_key', 'access_token', 'signed_url', 'sensitive_data', 'request_body', 'response_body',
                 'reference_audio_base64', 'audio_base_64', 'audio_base64', 'auth_connection', 'api_token'}


def safe_display(value):
    """Keep resource identifiers usable, never expose credentials or file contents in previews."""
    if isinstance(value, dict):
        if 'filename' in value and isinstance(value.get('data'), str):
            return {'filename': value['filename'], 'encoded_bytes': len(value['data'])}
        return {
            key: ('[redacted]' if key.lower() in EXTRA_PRIVATE else safe_display(child))
            for key, child in value.items()
        }
    if isinstance(value, list):
        return [safe_display(item) for item in value]
    return value


def has_price(body):
    """Services keep prices on their options, add-ons and promotions."""
    rows = [body] + [row for key in ('variants', 'add_ons', 'promotions')
                     for row in body.get(key) or [] if isinstance(row, dict)]
    return any(row.get(key) is not None for row in rows for key in ('price', 'add_price', 'promotional_price'))


def preview(value):
    return redact(safe_display(value))


def download(data, media, extension):
    return {'data': base64.b64encode(data).decode('ascii'), 'type': media, 'extension': extension}


def audio_type(data):
    if data[:4] == b'RIFF' and data[8:12] == b'WAVE':
        return 'audio/wav', 'wav'
    if data[:3] == b'ID3' or data[:2] in (b'\xff\xfb', b'\xff\xf3', b'\xff\xf2'):
        return 'audio/mpeg', 'mp3'
    return MEDIA['application/octet-stream']


def next_page(result, spec, query):
    params = spec.get('query_params', {})
    if result.get('has_more') is False:
        return
    for name, response_field in (
        ('cursor', 'next_cursor'), ('next_page_token', 'next_page_token'), ('last_doc', 'next_doc'),
        ('start_after_history_item_id', 'last_history_item_id'),
    ):
        value = result.get(response_field)
        if name in params and value and value != query.get(name):
            return {'name': name, 'value': value}
    if spec['path'] == '/v1/audio-isolation/history' and not query.get('search'):
        # The provider ignores the page here and would repeat the first one.
        return
    if 'page' in params:
        meta = result.get('meta') or {}
        default = 0 if spec['path'] == '/v1/shared-voices' else 1
        page = meta.get('page', query.get('page', default))
        if result.get('has_more') or page * meta.get('page_size', 0) < meta.get('total', 0):
            return {'name': 'page', 'value': page + 1}


def format_result(result, spec, query):
    media = spec.get('response')
    if media in MEDIA:
        mime, extension = MEDIA[media]
        if mime == 'audio/mpeg':
            fmt = (query.get('output_format') or '').split('_')[0]
            if fmt in ('pcm', 'ulaw', 'alaw', 'wav', 'opus'):
                mime, extension = ('audio/wav' if fmt == 'wav' else 'application/octet-stream'), fmt
        elif media == 'audio/*':
            # Voice samples keep the format they were uploaded in.
            mime, extension = audio_type(result)
        elif media == 'application/zip' and result[:2] != b'PK':
            # A history download of a single item is the audio file itself.
            mime, extension = audio_type(result)
        return {'download': download(result, mime, extension)}
    output = {}
    if isinstance(result, dict):
        if isinstance(result.get('previews'), list):
            result = dict(result, previews=[dict(item) for item in result['previews']])
            for item in result['previews']:
                encoded = item.pop('audio_base_64', None)
                if encoded:
                    track = format_result(base64.b64decode(encoded, validate=True), {'response': 'audio/mpeg'}, query)
                    output.setdefault('previews', []).append({
                        'id': item.get('generated_voice_id'), 'track': track['download'],
                    })
        for key in ('audio_base64', 'audio_base_64'):
            if result.get(key):
                result = dict(result)
                data = base64.b64decode(result.pop(key), validate=True)
                output.update(format_result(data, {'response': 'audio/mpeg'}, query))
        if page := next_page(result, spec, query):
            output['next'] = page
    if media == 'application/x-ndjson' and isinstance(result, list):
        rows = [dict(item) for item in result]
        data = b''.join(base64.b64decode(item.pop('audio_base64', ''), validate=True) for item in rows)
        if data:
            output.update(format_result(data, {'response': 'audio/mpeg'}, query))
        result = rows
    output['result'] = preview(result)
    return output


class Catalog(models.Model):
    _inherit = 'connect.settings'

    @api.model
    def elevenlabs_api_catalog(self):
        self._check_elevenlabs_admin()
        settings = self._elevenlabs_settings()
        result = []
        for name, spec in operations().items():
            options = policy(name)
            if options:
                item = dict(spec, name=name, **options)
                if spec['area'] == 'reception':
                    item['target'] = settings.elevenlabs_reception_workspace or ''
                if options.get('system') and not self._catalog_system():
                    item['blocked'] = 'This operation also requires Odoo Settings access.'
                elif spec['area'] == 'reseller' and not settings.elevenlabs_reseller_enabled:
                    item['blocked'] = 'Enable reseller administration in ElevenLabs settings for this company.'
                if 'token' in spec.get('query_params', {}):
                    item['query_params'] = {k: v for k, v in spec['query_params'].items() if k != 'token'}
                result.append(item)
        return result

    def _catalog_system(self):
        return self.env.su or self.env.user.has_group('base.group_system')

    def _catalog_headers(self, operation):
        area = operations()[operation]['area']
        if area == 'reception':
            target = self._elevenlabs_settings().elevenlabs_reception_workspace
            if not target:
                raise ValidationError('Set the Reception customer workspace for the current company first.')
            return {'xi-workspace-id': target}
        if area == 'reseller' and not self._elevenlabs_settings().elevenlabs_reseller_enabled:
            raise AccessError('Reseller administration is disabled for this company.')
        return {}

    def _catalog_owned(self, operation, kind, uid, path, **changes):
        # Child identifiers can recur across projects, agents or customer tenants.
        area = operations()[operation]['area']
        if area in ('reception', 'reseller', 'training', 'dubbing'):
            settings = self._elevenlabs_settings()
            key = digest(settings._elevenlabs_key())
            parent = path.get('agent_id') if area == 'reception' else (
                path.get('project_id') if kind in ('language', 'chapter') else None)
            scope = [self.env.company.id, self._catalog_headers(operation), parent]
            current, early = (f'{kind}:{digest([workspace, *scope])}'
                              for workspace in (settings.elevenlabs_workspace or key, key))
            # Receipts issued before the first connection test are bound to the key.
            kind = early if not changes.get('add') and self._elevenlabs_owned(early, uid) else current
        return self._elevenlabs_owned(kind, uid, **changes)

    def _catalog_local_action(self, operation, result):
        """Extensions can offer a local form after a successful provider read."""
        return None

    @api.model
    def _catalog_check(self, operation, params, consent):
        self._check_elevenlabs_admin()
        if not isinstance(operation, str) or operation not in operations():
            raise ValidationError('Unknown ElevenLabs operation.')
        options = policy(operation)
        if not options or options['mode'] != 'catalog':
            raise AccessError('Use the dedicated workflow for this operation.')
        if not isinstance(params, dict) or params.keys() - {'path', 'query', 'body'}:
            raise ValidationError('Provide only path, query and body parameters.')
        if options['system'] and not self._catalog_system():
            raise AccessError('This operation also requires Odoo Settings access.')
        prompts = {
            'voice': 'Confirm that you have permission to use these voice samples.',
            'memory': 'Confirm the data subject and your authority to access this memory.',
            'contact': 'Verify the intended recipients and your permission to contact them.',
            'media_rights': 'Confirm your rights to use and share this material.',
            'impact': 'Confirm the effect on access, service or charges.',
        }
        allowed = {key for key in prompts if options[key]}
        if not isinstance(consent, dict) or consent.keys() - allowed:
            raise ValidationError('Unexpected consent fields.')
        for key in allowed:
            if consent.get(key) is not True:
                raise ValidationError(prompts[key])
        try:
            size = len(json.dumps(params, allow_nan=False, ensure_ascii=False).encode())
        except (ValueError, RecursionError, TypeError):
            raise ValidationError('Invalid request parameters.') from None
        if size > MAX_BYTES * 4 // 3 + 65536:
            raise ValidationError('Reduce the request to 32 MiB or less.')
        prepare(operation, **params, headers=self._catalog_headers(operation))
        path, query, body = (params.get(k) or {} for k in ('path', 'query', 'body'))
        check_inputs(operation, body)
        if 'token' in query:
            raise ValidationError('The API catalog uses the configured server credentials.')
        if query.get('force') or body.get('force'):
            raise ValidationError('Resolve resource dependencies first.')
        if operation in MANAGED:
            kind, field = MANAGED[operation]
            if not self._catalog_owned(operation, kind, path.get(field), path):
                raise AccessError('This database does not manage that resource.')
        if operation == 'update_branch_route' and body.keys() - {'name', 'description'}:
            raise AccessError('Only branch labels and descriptions can be changed here.')
        if operation == 'update_agent_response_test_route' and body.get('type') == 'simulation':
            mocks = body.get('tool_mock_config') or {}
            if mocks.get('mocking_strategy') != 'all' or mocks.get('fallback_strategy') != 'raise_error':
                raise ValidationError('Use complete mocking with no live fallback.')
        if operation == 'create_phone_number_route' and body.get('agent_id'):
            raise ValidationError('Create the number first. Assign it from the agent Channels tab.')
        if operation == 'post_knowledge_base_bulk_move_route':
            for uid in body.get('document_ids', []):
                if not self._elevenlabs_owned('document', uid):
                    raise AccessError('Select only documents managed by this database.')
        if operation == 'create_mcp_server_route':
            config = body['config']
            endpoint = config.get('url')
            if isinstance(endpoint, str):
                try:
                    url = urlsplit(endpoint)
                except ValueError:
                    raise ValidationError('Enter an HTTPS MCP endpoint.') from None
                if url.scheme != 'https' or not url.hostname or url.username is not None or url.query or url.fragment:
                    raise ValidationError('Use an HTTPS MCP endpoint without inline credentials.')
            elif not isinstance(endpoint, dict) or not endpoint.get('secret_id'):
                raise ValidationError('Use an HTTPS URL or a secret reference.')
            if config.get('tool_approval_hashes'):
                raise ValidationError('Approve tools individually after creating the MCP server.')
        if options['mcp'] and (body.get('config') or body).get('approval_policy') == 'auto_approve_all':
            raise ValidationError('Require MCP approval or approve individual tools.')
        if options['memory']:
            uid = path.get('agent_id') or query.get('agent_id')
            if operation == 'get_conversation_users_route' and not uid:
                # Without this filter the provider lists customers of every company.
                raise ValidationError('Select a linked agent to list its users.')
            if uid:
                agent = self.env['connect.elevenlabs_agent'].search([
                    ('agent_uid', '=', uid), ('company_id', 'in', self.env.companies.ids)], limit=1)
                if not agent or agent._history_disabled() and operation in (
                        'export_user_memory_route', 'get_conversation_users_route'):
                    raise AccessError('Check the linked agent, company and privacy policy.')
        return options

    @api.model
    def _catalog_hash(self, operation, params, consent):
        rec = self._elevenlabs_settings()
        try:
            workspace = rec.elevenlabs_workspace or digest(rec._elevenlabs_key())
            query = {key: value for key, value in (params.get('query') or {}).items() if value is not None}
            parts = [workspace, operation, params.get('path') or {}, query, params.get('body') or {}, consent]
            if headers := self._catalog_headers(operation):
                parts.append(headers)
            value = digest(parts)
        except (ValueError, RecursionError, TypeError):
            raise ValidationError('Invalid request parameters.') from None
        return auth_mac(self.sudo().env, 'connect.elevenlabs.api', value)

    @api.model
    def _review_signature(self, fingerprint, prefix):
        return auth_mac(self.sudo().env, 'connect.elevenlabs.review', (
            self.env.uid, self.env.company.id, digest(self._elevenlabs_key()), prefix, fingerprint))

    @api.model
    def elevenlabs_api_review(self, operation, params, consent):
        options = self._catalog_check(operation, params, consent)
        if not options['review']:
            raise ValidationError('This operation can be read directly.')
        fingerprint = self._catalog_hash(operation, params, consent)
        prefix = '%s.%s' % (int(time.time()), secrets.token_hex(16))
        shown = preview(params)
        if target := self._catalog_headers(operation).get('xi-workspace-id'):
            shown = {'company': self.env.company.display_name, 'customer_workspace': target, **shown}
        if operation == 'create_ticket':
            requester = params['body'].get('requester')
            if requester and requester.get('type') in ('user_id', 'email'):
                shown['body']['requester']['value'] = requester.get('value')
        return {
            'ticket': prefix + '.' + self._review_signature(fingerprint, prefix),
            'preview': shown,
        }

    @api.model
    def _catalog_claim(self, operation, fingerprint, ticket):
        try:
            stamp, nonce, signature = ticket.split('.')
            valid = 0 <= time.time() - int(stamp) < LIFETIME and hmac.compare_digest(
                signature, self._review_signature(fingerprint, stamp + '.' + nonce))
        except (AttributeError, ValueError, TypeError, OverflowError):
            valid = False
        if not valid:
            raise ValidationError('The request changed or the confirmation expired. Review it again.')
        # Commit a one-use receipt independently. The caller can still roll
        # back on an Odoo serialization conflict after the provider accepted.
        now = fields.Datetime.now()
        with self.env.registry.cursor() as cr:
            cr.execute("""
                SELECT id FROM connect_elevenlabs_event
                WHERE request_hash = %s AND state IN ('sending','unknown') LIMIT 1
            """, (fingerprint,))
            if cr.fetchone():
                raise ValidationError('Check the unresolved request in the delivery log first.')
            cr.execute("""
                INSERT INTO connect_elevenlabs_event
                    (fingerprint, operation, request_hash, event_type, state, attempts, due,
                     create_uid, write_uid, create_date, write_date)
                VALUES (%s, %s, %s, 'api', 'sending', 1, %s, %s, %s, %s, %s)
                ON CONFLICT DO NOTHING RETURNING id
            """, (digest(ticket), operation, fingerprint, now + timedelta(minutes=10),
                  self.env.uid, self.env.uid, now, now))
            row = cr.fetchone()
            if not row:
                raise ValidationError('Already submitted. Check the delivery log before continuing.')
            return row[0]

    @api.model
    def _catalog_finish(self, receipt, state, error=None):
        with self.env.registry.cursor() as cr:
            cr.execute("""
                UPDATE connect_elevenlabs_event SET state=%s, error=%s, write_date=%s
                WHERE id=%s AND event_type='api' AND state='sending'
            """, (state, error, fields.Datetime.now(), receipt))

    @api.model
    def _catalog_guard_remote(self, client, operation, params):
        if operation in ('smb_create_product', 'smb_update_product', 'smb_create_service', 'smb_update_service',
                         'smb_confirm_service_update') and has_price(params.get('body') or {}):
            info = client.request('smb_get_agent_info', headers=self._catalog_headers(operation))
            if info.get('currency') != self.env.company.currency_id.name:
                raise ValidationError('Check that the Reception and company currencies match before sending prices.')
        if 'mcp_' in operation and not client.request('get_settings_route').get('can_use_mcp_servers'):
            raise ValidationError('MCP is disabled in this workspace.')
        path = params.get('path') or {}
        if operation == 'delete_phone_number_route':
            if client.request('get_phone_number_route', path).get('assigned_agent'):
                raise ValidationError('Detach the phone number before deleting it.')
        if operation == 'delete_mcp_server_route' and client.request('get_mcp_route', path).get('dependent_agents'):
            raise ValidationError('Detach dependent agents before removing this MCP server.')

    @api.model
    def elevenlabs_api_run(self, operation, params, consent, ticket=None):
        options = self._catalog_check(operation, params, consent)
        client = self._elevenlabs_api()
        self._catalog_guard_remote(client, operation, params)
        receipt = None
        if operation in CREATES or operation in REMOVES:
            self._elevenlabs_check_conflict()
        if options['review']:
            receipt = self._catalog_claim(operation, self._catalog_hash(operation, params, consent), ticket)
        spec = operations()[operation]
        try:
            request = dict(params)
            if headers := self._catalog_headers(operation):
                request['headers'] = headers
            result = client.request(operation, **request, binary=spec.get('response') in MEDIA)
            path = params.get('path') or {}
            if operation in CREATES:
                kind, field = CREATES[operation]
                if uid := receipt_id(result, field):
                    self._catalog_owned(operation, kind, uid, path, add=True)
            if operation in REMOVES:
                kind, field = REMOVES[operation]
                self._catalog_owned(operation, kind, path[field], path, remove=True)
            response = format_result(result, spec, params.get('query') or {})
            if actions := list(followups(operation, result)):
                response['followups'] = actions
            if local := self._catalog_local_action(operation, result):
                response['local_action'] = local
        except ProviderError as error:
            if receipt:
                # A failed read changed nothing and can always be repeated.
                uncertain = error.uncertain and spec['method'] != 'GET'
                self._catalog_finish(receipt, 'unknown' if uncertain else 'rejected', str(error))
            raise
        except Exception as error:
            if spec['method'] == 'GET':
                if receipt:
                    self._catalog_finish(receipt, 'rejected', 'The response could not be read.')
                if isinstance(error, ValidationError):
                    raise
                raise ProviderError(operation) from None
            if receipt:
                self._catalog_finish(receipt, 'unknown', 'Check the provider result before another submission.')
            raise ProviderError(operation) from None
        if receipt:
            self._catalog_finish(receipt, 'done')
        return response
