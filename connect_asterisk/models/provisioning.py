"""Authenticated, administrator-approved enrollment of a single desk phone."""
from odoo.addons.connect.compat import check_access
from datetime import timedelta
import hashlib
import json
import re
import secrets
from urllib.parse import urlsplit

from odoo import api, fields, models, release
from odoo.exceptions import ValidationError

from .pbx import LOGIN, SECRET, VERSION, require_admin

if release.version_info[0] >= 19:
    from odoo.models import Constraint


MODEL = 'connect.asterisk.provisioning'
ENDPOINT = 'connect.asterisk.endpoint'
COMMON = {'T46S': 66, 'T46U': 108, 'T53W': 95, 'T54W': 96}
DEVICE = re.compile(r'Yealink SIP-(T46S|T46U|T53W|T54W) ([0-9.]{3,30})(?: ([0-9a-fA-F:-]{12,17}))?', re.I)
TRANSPORT = {'udp': 0, 'tcp': 1, 'tls': 2}
DTMF = {'inband': 0, 'rfc4733': 1, 'info': 2, 'auto': 1, 'auto_info': 3}
PENDING = ('waiting', 'detected', 'approved')
HEADER = '#!version:1.0.0.1\r\n'


def normalize_mac(mac):
    mac = (mac or '').strip().replace(':', '').replace('-', '').lower()
    if not re.fullmatch(r'[0-9a-f]{12}', mac) or int(mac[:2], 16) & 1 or mac == '0' * 12:
        return False
    return mac


def identify(agent, filename):
    match = DEVICE.fullmatch(agent.strip()[:256]) if isinstance(agent, str) and len(agent) <= 256 else None
    if not match:
        return None
    model, _, reported = match.groups()
    model = model.upper()
    mac = normalize_mac(reported)
    if reported and not mac:
        return None
    filename = filename.lower()
    common = filename == f'y{COMMON[model]:012d}.cfg'
    if not common:
        if not re.fullmatch(r'[0-9a-f]{12}\.cfg', filename):
            return None
        requested = normalize_mac(filename[:-4])
        if not requested or (mac and mac != requested):
            return None
        mac = requested
    return model, mac, common


def render_account(server, number, peer):
    protocol, opts = peer['transport'], peer.get('options') or {}
    if (protocol not in TRANSPORT or not re.fullmatch(LOGIN, peer['login'])
            or not re.fullmatch(SECRET, peer['password']) or not re.fullmatch(r'[0-9]{1,15}', number)
            or not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9.-]{0,251}', server or '')):
        raise ValidationError('Check the SIP hostname and the published desk phone.')
    port = 5061 if protocol == 'tls' else 5060
    sdes = opts.get('media') == 'sdes'
    if sdes and protocol != 'tls':
        raise ValidationError('Use TLS with SDES.')
    values = [('enable', 1), ('label', number), ('display_name', number),
              ('auth_name', peer['login']), ('user_name', peer['login']), ('password', peer['password']),
              ('sip_server.1.address', server), ('sip_server.1.port', port),
              ('sip_server.1.transport_type', TRANSPORT[protocol]),
              ('dtmf.type', DTMF[opts.get('dtmf', 'rfc4733')]),
              ('srtp_encryption', 2 if sdes else 0), ('outbound_proxy_enable', int(bool(opts.get('proxy'))))]
    if opts.get('proxy'):
        if (not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9.-]{0,251}', opts['proxy'])
                or type(opts.get('proxy_port', 0)) is not int or not 0 <= opts.get('proxy_port', 0) <= 65535):
            raise ValidationError('Check the published SIP proxy.')
        values += [('outbound_proxy.1.address', opts['proxy']), ('outbound_proxy.1.port', opts.get('proxy_port') or port)]
    return HEADER + ''.join(f'account.1.{key} = {value}\r\n' for key, value in values)


class Provisioning(models.Model):
    _name = MODEL
    _description = 'Desk Phone Enrollment'
    _order = 'id desc'

    name = fields.Char(required=True, string='Phone label')
    endpoint_id = fields.Many2one(ENDPOINT, string='SIP phone', ondelete='restrict', copy=False,
                                  domain="[('asterisk_sip_transport', '!=', 'webrtc')]")
    server = fields.Char(string='SIP server', help='Hostname or IPv4 address reachable from the desk phone.')
    physical_mac = fields.Char(string='MAC on device', copy=False)
    detected_mac = fields.Char(readonly=True, copy=False, string='Reported MAC')
    phone_model = fields.Char(readonly=True, copy=False, string='Model')
    username = fields.Char(readonly=True, copy=False, index='btree_not_null')
    token_digest = fields.Char(readonly=True, copy=False, groups='base.group_no_one')
    issued_by = fields.Many2one('res.users', readonly=True, copy=False)
    issued_at = fields.Datetime(readonly=True, copy=False)
    expires_at = fields.Datetime(readonly=True, copy=False, index=True)
    detected_at = fields.Datetime(readonly=True, copy=False)
    approved_by = fields.Many2one('res.users', readonly=True, copy=False)
    approved_at = fields.Datetime(readonly=True, copy=False)
    delivered_at = fields.Datetime(readonly=True, copy=False)
    revision_id = fields.Many2one(VERSION, readonly=True, copy=False, ondelete='set null')
    state = fields.Selection([('draft', 'Draft'), ('waiting', 'Waiting for phone'), ('detected', 'Detected'),
                              ('approved', 'Approved'), ('delivered', 'Delivered'), ('expired', 'Expired'),
                              ('revoked', 'Revoked')], readonly=True, required=True, default='draft', copy=False)
    reserved_phone = fields.Many2one(ENDPOINT, compute='_reservations', store=True, ondelete='set null')
    reserved_mac = fields.Char(compute='_reservations', store=True)

    if release.version_info[0] >= 19:
        _single_phone = Constraint('UNIQUE(reserved_phone)', 'Another approval is pending for this SIP phone.')
        _single_mac = Constraint('UNIQUE(reserved_mac)', 'Another approval is pending for this MAC.')
    else:
        _sql_constraints = [('single_phone', 'UNIQUE(reserved_phone)', 'Another approval is pending for this SIP phone.'),
                            ('single_mac', 'UNIQUE(reserved_mac)', 'Another approval is pending for this MAC.')]

    @api.depends('state', 'endpoint_id', 'detected_mac')
    def _reservations(self):
        for rec in self:
            rec.reserved_phone = rec.endpoint_id if rec.state == 'approved' else False
            rec.reserved_mac = rec.detected_mac if rec.state == 'approved' else False

    @api.model_create_multi
    def create(self, vals_list):
        require_admin(self.env)
        editable = {'name', 'endpoint_id', 'server', 'physical_mac'}
        if any(set(vals) - editable for vals in vals_list):
            raise ValidationError('Create a new enrollment before issuing credentials.')
        clean = {k: v for k, v in self.env.context.items() if not k.startswith('default_')}
        return super(Provisioning, self.with_context(clean)).create(vals_list)

    def write(self, vals):
        require_admin(self.env)
        if set(vals) - {'name', 'endpoint_id', 'server', 'physical_mac'} or any(
                rec.state not in ('draft', 'waiting', 'detected') for rec in self):
            raise ValidationError('Start a new enrollment to change an approved or closed request.')
        return super().write(vals)

    def _transition(self, **vals):
        return super(Provisioning, self.sudo()).write(vals)

    def _check(self, allowed):
        self.ensure_one()
        require_admin(self.env)
        check_access(self, 'write')
        if self.state not in allowed or (self.expires_at and self.expires_at <= fields.Datetime.now()):
            raise ValidationError('Refresh the enrollment or start a new one.')

    def action_issue(self):
        self._check(('draft',))
        base = self.get_base_url().rstrip('/')
        parsed = urlsplit(base)
        if (parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password
                or parsed.query or parsed.fragment or parsed.path):
            raise ValidationError('Configure the Odoo web base URL as a public HTTPS origin.')
        settings = self.env['connect.settings'].search([], limit=1)
        if not settings.asterisk_enabled or not settings.asterisk_managed:
            raise ValidationError('Enable Oduist PBX before enrolling a desk phone.')
        login, secret = 'pbx-' + secrets.token_hex(10), secrets.token_urlsafe(24)
        now = fields.Datetime.now()
        self._transition(state='waiting', username=login, token_digest=hashlib.sha256(secret.encode()).hexdigest(),
                         issued_by=self.env.uid, issued_at=now, expires_at=now + timedelta(minutes=15))
        return dict(type='ir.actions.client', tag='connect_asterisk.pair',
                    params=dict(login=login, password=secret, url=base + '/connect/asterisk/provision/'))

    def _account(self):
        self.ensure_one()
        s = self.env['connect.settings'].sudo().search([], limit=1)
        rev = s.asterisk_pbx_revision_id
        endpoint = self.endpoint_id
        if not (s.asterisk_enabled and s.asterisk_managed and rev and rev.id == s.asterisk_pbx_applied
                and s.asterisk_health_seen and s.asterisk_health_seen >= fields.Datetime.now() - timedelta(seconds=90)
                and (self.state != 'approved' or rev == self.revision_id)
                and endpoint.active and endpoint.connect_user_id.active and endpoint.connect_user_id.user.active):
            raise ValidationError('Check the active published configuration and the selected SIP phone.')
        for d in json.loads(rev.snapshot)['destinations']:
            if d['kind'] != 'user' or d.get('owner') != endpoint.connect_user_id.user.id:
                continue
            for peer in d['peers']:
                if (peer['login'] == endpoint.asterisk_sip_user and peer['password'] == endpoint.asterisk_sip_password
                        and peer['transport'] == endpoint.asterisk_sip_transport
                        and peer.get('options') == endpoint._sip_options()):
                    return rev, render_account(self.server, d['number'], peer)
        raise ValidationError('Publish the selected phone and wait for activation before enrollment.')

    def action_approve(self):
        self._check(('detected',))
        if not self.detected_mac or normalize_mac(self.physical_mac) != self.detected_mac:
            raise ValidationError('Check the MAC printed on the phone and enter the matching address.')
        rev, _ = self._account()
        self._expire()
        self._transition(state='approved', approved_by=self.env.uid, approved_at=fields.Datetime.now(),
                         revision_id=rev.id, physical_mac=self.detected_mac)
        return dict(type='ir.actions.client', tag='connect_asterisk.soft_reload')

    def action_revoke(self):
        self._check(PENDING)
        self._transition(state='revoked', token_digest=False)
        return dict(type='ir.actions.client', tag='connect_asterisk.soft_reload')

    def action_refresh(self):
        require_admin(self.env)
        self._expire()
        return dict(type='ir.actions.client', tag='connect_asterisk.soft_reload')

    @api.model
    def _expire(self):
        self.sudo().search([('state', 'in', PENDING), ('expires_at', '<=', fields.Datetime.now())]
                           )._transition(state='expired', token_digest=False)

    @api.model
    def _serve(self, username, password, agent, filename, head=False):
        if not re.fullmatch(r'pbx-[0-9a-f]{20}', username or '') or not re.fullmatch(
                r'[a-zA-Z0-9_-]{32}', password or ''):
            return 401, ''
        rec = self.search([('username', '=', username)], limit=1)
        if not rec or not secrets.compare_digest(rec.token_digest or '', hashlib.sha256(password.encode()).hexdigest()):
            return 401, ''
        device = identify(agent, filename)
        if not device:
            return 404, ''
        self.env.cr.execute('SELECT id FROM connect_asterisk_provisioning WHERE id = %s FOR UPDATE SKIP LOCKED', (rec.id,))
        if not self.env.cr.fetchone():
            return 409, ''
        if rec.state not in PENDING or rec.expires_at <= fields.Datetime.now():
            return 401, ''
        model, mac, common = device
        if rec.detected_mac and (model != rec.phone_model or (mac and mac != rec.detected_mac)):
            return 404, ''
        if head:
            return 200, ''
        if mac and rec.state == 'waiting':
            rec._transition(state='detected', detected_mac=mac, phone_model=model, detected_at=fields.Datetime.now())
        if common or rec.state != 'approved':
            return 200, HEADER
        if not mac or mac != rec.detected_mac:
            return 404, ''
        try:
            _, cfg = rec._account()
        except ValidationError:
            return 409, ''
        rec._transition(state='delivered', delivered_at=fields.Datetime.now(), token_digest=False)
        return 200, cfg
