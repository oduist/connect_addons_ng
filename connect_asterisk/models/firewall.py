"""Administrator policy, observed kernel bans and append-only SIP audit events."""
from datetime import timedelta
from ipaddress import IPv4Address
import secrets

from odoo import api, fields, models
from odoo.exceptions import AccessError, ValidationError

from ..deploy.firewall.firewall import Policy
from .pbx import require_admin

FIREWALL = 'connect.asterisk.firewall'
BAN = FIREWALL + '.ban'
LOG = FIREWALL + '.log'
EDITABLE = {'threshold', 'window', 'duration', 'trusted', 'blocked'}


class Firewall(models.Model):
    _name = FIREWALL
    _description = 'SIP Firewall'
    _rec_name = 'name'

    name = fields.Char(default='SIP Firewall', readonly=True)
    threshold = fields.Integer(string='Failures before ban', default=5, required=True)
    window = fields.Integer(string='Window (seconds)', default=60, required=True)
    duration = fields.Integer(string='Ban duration (seconds)', default=3600, required=True)
    trusted = fields.Text(string='Trusted networks')
    blocked = fields.Text(string='Blocked networks')
    revision = fields.Char(default=lambda self: secrets.token_hex(16), readonly=True)
    applied = fields.Char(readonly=True)
    last_seen = fields.Datetime(readonly=True)
    ami_connected = fields.Boolean(readonly=True)
    total = fields.Integer(string='Timed bans', readonly=True)
    state = fields.Selection([('offline', 'Offline'), ('pending', 'Pending'),
                              ('active', 'Active'), ('disconnected', 'AMI disconnected')],
                             compute='_compute_state')
    ban_ids = fields.One2many(BAN, 'firewall_id', readonly=True)
    log_ids = fields.One2many(LOG, 'firewall_id', readonly=True)

    @api.depends('revision', 'applied', 'ami_connected', 'last_seen')
    def _compute_state(self):
        for rec in self:
            if not rec.last_seen or rec.last_seen < fields.Datetime.now() - timedelta(seconds=30):
                rec.state = 'offline'
            elif not rec.ami_connected:
                rec.state = 'disconnected'
            else:
                rec.state = 'active' if rec.applied == rec.revision else 'pending'

    def _policy(self):
        self.ensure_one()
        return dict(SIP_MAX_FAILURES=self.threshold, SIP_WINDOW_SECONDS=self.window,
                    SIP_BAN_SECONDS=self.duration, SIP_TRUSTED_NETWORKS=self.trusted or '',
                    SIP_BLOCKED_NETWORKS=self.blocked or '')

    @api.constrains(*EDITABLE)
    def _validate_policy(self):
        for rec in self:
            try:
                Policy(rec._policy())
            except ValueError as exc:
                raise ValidationError(str(exc)) from exc

    def _log(self, action, detail, actor=False):
        self.env[LOG].sudo().create({
            'firewall_id': self.id, 'action': action, 'detail': detail, 'actor_id': actor,
        })

    def write(self, vals):
        require_admin(self.env)
        if set(vals) - EDITABLE:
            raise AccessError('Only the firewall can report its state.')
        if not vals:
            return True
        self.ensure_one()
        old = self._policy()
        result = super().write(dict(vals, revision=secrets.token_hex(16)))
        changes = [f'{key}: {old[key]} → {value}' for key, value in self._policy().items()
                   if old[key] != value]
        if changes:
            self._log('Policy changed', '\n'.join(changes), self.env.uid)
        return result

    def action_refresh(self):
        require_admin(self.env)
        return {'type': 'ir.actions.client', 'tag': 'reload'}

    def _sync(self, data):
        """Validate one bounded report before mutating any record."""
        self.ensure_one()
        rows = data['bans']
        total = data['total']
        revision = data['applied']
        if (type(data['ami']) is not bool or not isinstance(rows, list)
                or type(total) is not int or not 0 <= total <= 65536
                or len(rows) != min(total, 512)
                or not isinstance(revision, str) or len(revision) > 32):
            raise ValueError('Invalid report')
        seen = {}
        now = fields.Datetime.now()
        for row in rows:
            address = str(IPv4Address(row['ip']))
            ttl = row['ttl']
            if (address in seen or type(ttl) is not int or not 1 <= ttl <= 2147483
                    or row['reason'] not in ('InvalidPassword', 'InvalidAccountID',
                                              'ChallengeResponseFailed', 'Authentication failure')):
                raise ValueError('Invalid ban')
            seen[address] = (now + timedelta(seconds=ttl), row['reason'])

        releases = []
        for ban in self.ban_ids:
            current = seen.get(ban.address)
            if current and abs((current[0] - ban.expires).total_seconds()) <= 5:
                seen.pop(ban.address)
                if ban.pending:
                    releases.append(ban.address)
                continue
            if not current and total > len(rows) and ban.expires > now:
                continue
            self._log('Ban removed' if ban.expires > now else 'Ban expired', ban.address)
            ban.unlink()
        for address, (expires, reason) in seen.items():
            self.env[BAN].create({'firewall_id': self.id, 'address': address,
                                  'expires': expires, 'reason': reason})
            self._log('IP banned', f'{address} ({reason})')
        if revision and revision == self.revision and revision != self.applied:
            self._log('Policy applied', revision)
        super().write({'last_seen': now, 'ami_connected': data['ami'],
                       'total': total, 'applied': revision})
        return {'revision': self.revision, 'policy': self._policy(), 'release': releases}


class FirewallBan(models.Model):
    _name = BAN
    _description = 'Active SIP Ban'
    _rec_name = 'address'
    _order = 'id desc'

    firewall_id = fields.Many2one(FIREWALL, required=True, ondelete='cascade')
    address = fields.Char(required=True)
    reason = fields.Char(required=True)
    expires = fields.Datetime(required=True)
    pending = fields.Boolean(string='Release pending')

    def action_release(self):
        require_admin(self.env)
        self.ensure_one()
        if not self.pending:
            self.sudo().write({'pending': True})
            self.firewall_id._log('Release requested', self.address, self.env.uid)
        return {'type': 'ir.actions.client', 'tag': 'reload'}


class FirewallLog(models.Model):
    _name = LOG
    _description = 'SIP Firewall Event'
    _rec_name = 'action'
    _order = 'id desc'

    firewall_id = fields.Many2one(FIREWALL, required=True, ondelete='cascade')
    action = fields.Char(required=True)
    detail = fields.Text()
    actor_id = fields.Many2one('res.users', string='Administrator', ondelete='set null')

    @api.autovacuum
    def _expire_logs(self):
        self.search([('create_date', '<', fields.Datetime.now() - timedelta(days=90))],
                    limit=10000).unlink()
