"""Read-only Telnyx route preview and explicit database binding."""
import hashlib
import json
import os
from pathlib import Path
import secrets
from tempfile import NamedTemporaryFile
import time
from urllib.parse import urlsplit

from odoo import api, fields, models, tools
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tools.sql import column_exists

from .utils import callback_url, has_errors
from .flow_graph import E164

BINDING = 'connect_telnyx.provisioning_binding'
CONFIRMED_SYNC = object()
ADMIN = 'connect.group_admin'


def confirmed_account_id(result):
    profile = result.get('data') if not has_errors(result) else None
    identity = (profile.get('organization_id') or profile.get('user_id')) if isinstance(profile, dict) else None
    if type(identity) not in (str, int) or not identity or str(identity).strip() != str(identity):
        return None
    return str(identity)


def _matching_routes(numbers, inventory):
    """Resolve the same local assignment for preview and sync before any DID update."""
    by_id = {n.sid: n for n in numbers if n.sid}
    by_phone = {}
    active = {}
    for number in numbers:
        if number.released_at:
            continue
        by_phone.setdefault(number.phone_number, number)
        if number.active:
            active.setdefault(number.phone_number, []).append(number)
    matches = {}
    for sid, remote in inventory.items():
        phone = remote['phone_number']
        current = active.get(phone, [])
        linked = by_id.get(sid)
        # Restoring an archived SID alongside a manual route makes every inbound call ambiguous.
        if len(current) > 1 or (linked and current and linked != current[0]):
            raise ValidationError('Review the active and archived routes for %s before syncing.' % phone)
        matches[sid] = linked or (current[0] if current else by_phone.get(phone))
    return matches


def reset_unreviewed_sync(cr):
    """Run before loading module data, without invoking provider write hooks."""
    if column_exists(cr, 'connect_settings', 'telnyx_auto_sync'):
        cr.execute("""
            UPDATE connect_settings SET telnyx_auto_sync = false
             WHERE telnyx_auto_sync IS TRUE AND NOT EXISTS (
                 SELECT 1 FROM ir_config_parameter WHERE key = %s AND value <> ''
             )
        """, [BINDING])


def deployment_id(data_dir):
    """Keep deployment identity outside database backups and the filestore."""
    override = os.getenv('CONNECT_TELNYX_DEPLOYMENT_ID', '').strip()
    if override:
        return override
    directory = Path(data_dir)
    marker = directory / '.connect-telnyx-instance'
    try:
        # Container platforms may mount just sessions and the filestore
        # below a read-only data directory. Neither is a safe marker location.
        if not marker.exists() and directory.is_dir() and not os.access(directory, os.W_OK):
            directory = Path.home() / '.local' / 'state' / 'odoo'
            marker = directory / '.connect-telnyx-instance'
        if not marker.exists():
            directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            # A second worker may be starting at the same time. Only publish
            # a complete value, and never replace the first worker's marker.
            with NamedTemporaryFile(dir=directory, mode='w') as new:
                new.write(secrets.token_hex(32))
                new.flush()
                try:
                    os.link(new.name, marker)
                except FileExistsError:
                    pass
        value = marker.read_text(encoding='ascii').strip()
        if len(value) != 64 or not value.isalnum():
            raise ValueError()
        return value
    except (OSError, ValueError) as error:
        raise UserError('Cannot read the Telnyx deployment marker. Check the Odoo data directory '
                        'or set CONNECT_TELNYX_DEPLOYMENT_ID on every worker.') from error


def _location(value):
    """Review routing destinations without exposing URL credentials or queries."""
    parsed = urlsplit(value or '')
    if not parsed.hostname:
        return ''
    scheme = '' if parsed.scheme == 'https' else parsed.scheme + '://'
    port = ':%s' % parsed.port if parsed.port and parsed.port != 443 else ''
    return scheme + parsed.hostname + port + parsed.path


def _messaging_profile_id(number, messaging):
    # Some accounts report the assignment only in phone_numbers/messaging.
    # Never guess which profile owns a number if the two lists disagree.
    assignment = number.get('messaging_profile_id') or ''
    if messaging:
        other = messaging.get('messaging_profile_id') or ''
        if (messaging.get('phone_number') != number.get('phone_number')
                or (assignment and other and assignment != other)):
            raise ValidationError('Conflicting Telnyx messaging routes. Review the numbers again.')
        assignment = assignment or other
    if not isinstance(assignment, str):
        raise ValidationError('Unknown Telnyx messaging route. Review the numbers again.')
    return assignment


def _messaging_capability(item, phone):
    """Only propose a profile where the carrier lists a usable product."""
    if not item or item.get('phone_number') != phone:
        return 'unknown'
    features = item.get('features')
    if features is None:
        features = {}
    if not isinstance(features, dict):
        return 'unknown'
    if any(isinstance(features.get(kind), dict) and any(
            value is True for value in features[kind].values()) for kind in ('sms', 'mms')):
        return 'available'
    products = item.get('eligible_messaging_products')
    if products is not None:
        if not isinstance(products, list) or any(
                p is not None and (not isinstance(p, str) or not p.strip()) for p in products):
            return 'unknown'
        if any(products):
            return 'available'
    return 'unavailable' if 'sms' in features and 'mms' in features else 'unknown'


class InventorySettings(models.Model):
    _inherit = 'connect.settings'

    telnyx_allow_orders = fields.Boolean(
        string='Allow paid number operations', default=False, groups=ADMIN,
        help='Enable explicit order and release confirmations. Each request still requires review.')
    telnyx_installation_state = fields.Selection(
        [('ready', 'Authorized'), ('unbound', 'Review required'), ('moved', 'Database or settings changed'),
         ('disabled', 'Neutralized database')], compute='_compute_installation_state', groups=ADMIN)

    @api.model
    def _telnyx_require_admin(self):
        if not (self.env.su or self.env.user.has_group(ADMIN)):
            raise AccessError('Only Connect administrators can manage Telnyx inventory.')

    @api.model
    def _telnyx_installation_key(self):
        config = self.env['ir.config_parameter'].sudo()
        key = self.sudo().get_param('telnyx_api_key') or ''
        identity = (self._telnyx_deployment(), self.env.cr.dbname, config.get_param('database.uuid'),
                    (config.get_param('connect.api_url') or '').rstrip('/'),
                    hashlib.sha256(key.encode()).hexdigest())
        return tools.hmac(self.sudo().env, 'connect.telnyx.installation', identity)

    @api.model
    @tools.ormcache('self.env.cr.dbname')
    def _telnyx_deployment(self):
        self.env.cr.execute('SELECT oid FROM pg_database WHERE datname=current_database()')
        return (self.env.cr.fetchone()[0], deployment_id(tools.config['data_dir']))

    @api.model
    def _telnyx_binding_state(self):
        config = self.env['ir.config_parameter'].sudo()
        if str(config.get_param('database.is_neutralized')).lower() in ('true', '1', 'yes', 'on'):
            return 'disabled'
        saved = config.get_param(BINDING)
        if not saved:
            return 'unbound'
        return 'ready' if secrets.compare_digest(saved, self._telnyx_installation_key()) else 'moved'

    def _compute_installation_state(self):
        state = self._telnyx_binding_state()
        for rec in self:
            rec.telnyx_installation_state = state

    @api.model
    def _telnyx_check_binding(self, required=True):
        state = self._telnyx_binding_state()
        if state == 'disabled':
            raise UserError('Telnyx provisioning is disabled on a neutralized database.')
        if state == 'moved' or (required and state != 'ready'):
            raise UserError('Review the Telnyx account and authorize this database before making changes.')

    @api.model
    def _telnyx_identity(self):
        result = self._telnyx_api_request('GET', 'whoami', timeout=8)
        account = confirmed_account_id(result)
        if not account:
            raise UserError('Telnyx could not confirm the configured account.')
        expected = self.sudo().get_param('telnyx_account_sid')
        if expected and account != expected:
            raise UserError('The API key does not match the configured TeXML account. Review the credentials.')
        return account

    @api.model
    def _telnyx_inventory(self, path, key="id", *, api_key=None):
        """Refuse incomplete pages. They must never trigger archival or reassignment."""
        result = {}
        expected = None
        for page in range(1, 101):
            response = self._telnyx_api_request(
                'GET', path, params={'page[number]': page, 'page[size]': 100}, timeout=12,
                **({'api_key': api_key} if api_key else {}))
            if has_errors(response):
                break
            rows, meta = response.get('data'), response.get('meta')
            if not isinstance(rows, list) or not isinstance(meta, dict):
                break
            current, pages, total = (meta.get(k) for k in ('page_number', 'total_pages', 'total_results'))
            size = meta.get('page_size', 100)
            if (any(type(n) is not int for n in (current, pages, total, size))
                    or current != page or not 1 <= size <= 100 or len(rows) > size
                    or not 0 <= pages <= 100 or not 0 <= total <= pages * size):
                break
            if page == 1:
                expected = (pages, total, size)
            if (pages, total, size) != expected:
                break
            if not rows:
                if page == 1 and total == 0 and pages in (0, 1):
                    return {}
                break
            if not page <= pages <= total:
                break
            for row in rows:
                identity = row.get(key) if not has_errors(row) else None
                if (not isinstance(identity, str) or not identity or identity.strip() != identity
                        or identity in result):
                    raise UserError('Inconsistent Telnyx inventory. Refresh and retry.')
                result[identity] = row
            if page == pages:
                if len(result) == total:
                    return result
                break
            if len(result) >= total:
                break
        raise UserError('Telnyx returned an incomplete inventory. No changes were made.')

    @api.model
    def _check_telnyx_number_links(self, inventory):
        # Compare both routes before any update, including a standalone caller ID sync.
        if not inventory:
            return
        for model, field in (('connect.telnyx.number', 'phone_number'),
                             ('connect.telnyx.outgoing_callerid', 'number')):
            linked = self.env[model].sudo().with_context(active_test=False).search([
                ('sid', 'in', list(inventory))])
            if any(row[field] != inventory[row.sid]['phone_number'] for row in linked):
                raise ValidationError('A Telnyx ID now identifies a different phone number. '
                                      'Review the assignments before syncing.')

    @api.model
    def _telnyx_number_inventory(self, *, api_key=None):
        """Check each number list before using it to archive DIDs or remove caller IDs."""
        inventory = self._telnyx_inventory('phone_numbers', **({'api_key': api_key} if api_key else {}))
        phones = set()
        for item in inventory.values():
            phone = item.get('phone_number')
            if not isinstance(phone, str) or not E164.fullmatch(phone) or phone in phones:
                raise ValidationError('Invalid or duplicate phone number in the Telnyx inventory.')
            phones.add(phone)
        if api_key is None:
            self._check_telnyx_number_links(inventory)
        reviewed = self.env.context.get('telnyx_reviewed_numbers')
        if reviewed is not None and set(reviewed) != {(sid, row['phone_number']) for sid, row in inventory.items()}:
            raise ValidationError('The Telnyx inventory changed during sync. Review the numbers again.')
        return inventory

    @api.model
    def _telnyx_messaging_inventory(self, **options):
        try:
            return self._telnyx_inventory('phone_numbers/messaging', **options)
        except UserError:
            # Missing SMS permissions must not lead to unreviewed changes.
            return {}

    @api.model
    def _telnyx_sync_snapshot(self, *, candidate=None, reset=False):
        self._telnyx_require_admin()
        url = self.env['ir.config_parameter'].sudo().get_param('connect.api_url') or ''
        if (urlsplit(url).scheme != 'https' or not urlsplit(url).hostname or self.check_api_url()
                or urlsplit(url).username or urlsplit(url).query or urlsplit(url).fragment):
            raise ValidationError('Configure a public HTTPS Connect API URL before sync.')
        if self._telnyx_binding_state() == 'disabled':
            raise UserError('This database is neutralized.')
        if candidate:
            account, key, inventory = candidate
            # A verified account switch discards the old assignments.
            if not reset:
                self._check_telnyx_number_links(inventory)
            options = {'api_key': key}
        else:
            account = self._telnyx_identity()
            inventory = self._telnyx_number_inventory()
            options = {}
        capabilities = self._telnyx_messaging_inventory(**options) if inventory else {}
        applications = self._telnyx_inventory('texml_applications', **options)
        profiles = self._telnyx_inventory('messaging_profiles', **options)
        numbers = self.env['connect.telnyx.number'].with_context(active_test=False).search([])
        if reset:
            numbers = numbers.browse()
        matches = _matching_routes(numbers, inventory)
        apps = self.env['connect.telnyx.texml'].search([], order='id')
        if reset:
            apps = apps.browse()
        number_app = apps.filtered(lambda a: a.code_type == 'model_method'
                                   and a.model == 'connect.telnyx.number' and a.method == 'route_call')[:1]
        dedicated_profiles = {sid for sid, item in profiles.items() if item.get('ai_assistant_id')}
        if not reset:
            dedicated_profiles.update(self.env['connect.telnyx.ai.messaging'].sudo().search([]).mapped('profile_sid'))
        profiles = {sid: item for sid, item in profiles.items() if sid not in dedicated_profiles}
        profile = not reset and self.sudo().get_param('telnyx_messaging_profile_id')
        if profile not in profiles:
            profile = next((p['id'] for p in profiles.values() if p.get('name') == 'Odoo Connect'), False)
        voice = number_app.sid or next((a['id'] for a in applications.values()
                                         if a.get('friendly_name') == 'Number Calls'), False)
        services = []
        for app in apps:
            remote = applications.get(app.sid) or next((a for a in applications.values()
                                                       if a.get('friendly_name') == app.name), {})
            services.append({'name': app.name, 'before': _location(remote.get('voice_url')),
                             'after': _location(app.voice_url), 'id': remote.get('id') or '',
                             'status': _location(remote.get('status_callback')),
                             'next_status': _location(app.voice_status_url)})
        required = ['Number Calls'] if not number_app else []
        if reset:
            required.extend(['SIP Domain Calls', 'Reject', 'Connection Failed'])
        for name in required:
            remote = next((a for a in applications.values() if a.get('friendly_name') == name), {})
            services.append({'name': name, 'before': _location(remote.get('voice_url')),
                             'after': _location(callback_url(url, 'telnyx/webhook/texml/')),
                             'id': remote.get('id') or '', 'status': _location(remote.get('status_callback')),
                             'next_status': _location(callback_url(url, 'telnyx/webhook/callstatus'))})
        services.append({'name': 'Messaging', 'id': profile or '',
                         'before': _location(profiles.get(profile, {}).get('webhook_url')),
                         'after': _location(callback_url(url, 'telnyx/webhook/message'))})
        rows = []
        dedicated = set() if reset else self.env['connect.telnyx.ai.messaging']._dedicated_numbers()
        for sid, remote in sorted(inventory.items()):
            phone = remote['phone_number']
            current = matches[sid]
            skip = bool(current and (current.is_ignored or current.released_at or current._release_pending()))
            connection = remote.get('connection_id') or ''
            messaging = _messaging_profile_id(remote, capabilities.get(sid))
            capability = _messaging_capability(capabilities.get(sid), phone)
            if phone in dedicated or messaging in dedicated_profiles:
                capability = 'assistant'
            elif messaging and messaging not in profiles:
                capability = 'unknown'
            update_profile = not skip and capability == 'available'
            rows.append({'id': sid, 'phone': phone, 'ignored': skip,
                         'before': connection, 'after': connection if skip else (voice or 'Create Number Calls'),
                         'profile': messaging, 'messaging': capability,
                         'next_profile': (profile or 'Create Odoo Connect') if update_profile else messaging,
                         'action': 'Ignored' if skip else 'Update' if current else 'Import'})
        phones = {row['phone'] for row in rows}
        for n in numbers.filtered(lambda r: r.active and r.sid and r.sid not in inventory
                                  and r.phone_number not in phones):
            skip = n.is_ignored or n._release_pending()
            rows.append({'id': n.sid, 'phone': n.phone_number, 'ignored': skip,
                         'action': 'Ignored' if skip else 'Archive'})
        domains = self.env['connect.telnyx.domain'].search([], order='id')
        assistants = self.env['connect.telnyx.ai_assistant'].search([], order='id')
        return {'database': self.env.cr.dbname, 'url': url, 'account': account,
                'binding': self._telnyx_binding_state(), 'rows': rows, 'services': services,
                'domains': [] if reset else domains.mapped('subdomain'),
                'assistants': [] if reset else assistants.mapped('name')}

    @api.model
    def _telnyx_plan_signature(self, snapshot, when):
        body = json.dumps(snapshot, sort_keys=True, ensure_ascii=True)
        return tools.hmac(self.sudo().env, 'connect.telnyx.review',
                          (self._telnyx_installation_key(), self.env.uid, body, when))

    @api.model
    def telnyx_review_sync(self):
        plan = self._telnyx_sync_snapshot()
        when = int(time.time())
        return dict(plan, when=when, signature=self._telnyx_plan_signature(plan, when))

    @api.model
    def telnyx_confirm_sync(self, when, signature, action):
        self._telnyx_require_admin()
        if (type(when) is not int or not 0 <= time.time() - when <= 300 or not isinstance(signature, str)
                or not signature.isascii() or action not in ('authorize', 'apply')):
            raise UserError('Refresh the Telnyx review before continuing.')
        plan = self._telnyx_sync_snapshot()
        if not secrets.compare_digest(signature, self._telnyx_plan_signature(plan, when)):
            raise UserError('The Telnyx routes have changed. Refresh and review the new plan.')
        if action == 'authorize':
            if plan['binding'] == 'ready':
                return False
            self._telnyx_authorize_installation(plan)
            return True
        self._telnyx_reviewed_settings(plan).telnyx_sync()
        return True

    @api.model
    def _telnyx_authorize_installation(self, plan):
        if self._telnyx_binding_state() == 'disabled':
            raise UserError('This database is neutralized.')
        self.env['ir.config_parameter'].sudo().set_param(BINDING, self._telnyx_installation_key())
        self.sudo().search([], limit=1).write({
            'telnyx_allow_orders': False, 'telnyx_allow_ports': False, 'telnyx_auto_sync': False,
            'telnyx_allow_reservations': False,
            'telnyx_verify_profile': False, 'telnyx_verify_channels': 'sms',
            'telnyx_monitor_account': False, 'telnyx_balance': False,
            'telnyx_available_credit': False, 'telnyx_checked_at': False,
            'telnyx_issues': False, 'telnyx_issue_types': False,
        })
        self.sudo()._reset_contact_checks()
        self.env['connect.settings']._reset_voice_checks()
        if not self.sudo().get_param('telnyx_account_sid'):
            self.sudo().set_param('telnyx_account_sid', plan['account'])

    @api.model
    def _telnyx_reviewed_settings(self, plan):
        self._telnyx_check_binding()
        expected = tuple((row['id'], row['phone']) for row in plan['rows'] if 'before' in row)
        messaging = tuple(row['id'] for row in plan['rows']
                          if row.get('messaging') == 'available' and not row['ignored'])
        routes = tuple((row['id'], row['before'], row['profile']) for row in plan['rows']
                       if 'before' in row and not row['ignored'])
        # The final service is the messaging profile, after all TeXML applications.
        return self.with_context(telnyx_confirmed_sync=CONFIRMED_SYNC, telnyx_reviewed_numbers=expected,
                                 telnyx_reviewed_profile=plan['services'][-1]['id'],
                                 telnyx_reviewed_messaging=messaging, telnyx_reviewed_routes=routes)

    def action_telnyx_review_sync(self):
        self._telnyx_require_admin()
        return {'type': 'ir.actions.client', 'tag': 'connect_telnyx.sync_review',
                'name': 'Review Telnyx routes'}
