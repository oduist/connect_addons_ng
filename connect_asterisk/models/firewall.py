"""Administrator policy, observed kernel bans and append-only SIP audit events."""
import calendar
from datetime import timedelta
from ipaddress import IPv4Address
import secrets

from odoo import api, fields, models
from odoo.exceptions import AccessError, ValidationError

from ..deploy.firewall.firewall import Policy
from ..deploy.firewall.service_acl import SERVICES, TOKEN, TRIAL_SECONDS, networks, normalize
from .pbx import require_admin

FIREWALL = 'connect.asterisk.firewall'
BAN = FIREWALL + '.ban'
LOG = FIREWALL + '.log'
ACL_EDITABLE = {'acl_' + key for key in SERVICES} | {'acl_probe'}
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

    acl_sip = fields.Text(string='SIP · UDP/TCP 5060')
    acl_tls = fields.Text(string='SIP TLS · TCP 5061')
    acl_ws = fields.Text(string='WebSocket · TCP 8088')
    acl_wss = fields.Text(string='Secure WebSocket · TCP 8089')
    acl_rtp = fields.Text(string='RTP · UDP 10000–10199')
    acl_agent = fields.Text(string='Agent · TCP 8082')
    acl_probe = fields.Char(string='Check source IPv4')
    acl_preview = fields.Text(readonly=True)
    acl_id = fields.Char(readonly=True)
    acl_confirmed = fields.Json(readonly=True)
    acl_previous = fields.Json(readonly=True)
    acl_session = fields.Char(readonly=True)
    acl_applied = fields.Char(readonly=True)
    acl_trial = fields.Char(readonly=True)
    acl_running = fields.Char(readonly=True)
    acl_until = fields.Datetime(string='Revert at', readonly=True)
    acl_commit = fields.Boolean(readonly=True)
    acl_error = fields.Boolean(readonly=True)
    acl_state = fields.Selection([
        ('offline', 'Worker unavailable'), ('failed', 'Apply failed'),
        ('waiting', 'Waiting for worker'), ('trial', 'Trial active'),
        ('committing', 'Confirming'), ('ready', 'Ready'),
    ], compute='_compute_acl_state', string='Service access')

    @api.depends('state', 'acl_id', 'acl_session', 'acl_applied', 'acl_running',
                 'acl_trial', 'acl_commit', 'acl_error', 'acl_until')
    def _compute_acl_state(self):
        for rec in self:
            if rec.state == 'offline' or not rec.acl_session:
                rec.acl_state = 'offline'
            elif rec.acl_error:
                rec.acl_state = 'failed'
            elif rec.acl_commit:
                rec.acl_state = 'committing'
            elif rec.acl_running and rec.acl_running == rec.acl_trial and rec.acl_until > fields.Datetime.now():
                rec.acl_state = 'trial'
            elif rec.acl_trial or rec.acl_running or rec.acl_applied != rec.acl_id:
                rec.acl_state = 'waiting'
            else:
                rec.acl_state = 'ready'

    def _acl_rules(self):
        self.ensure_one()
        try:
            return normalize({key: self['acl_' + key] or '' for key in SERVICES})
        except ValueError as exc:
            raise ValidationError(str(exc)) from exc

    @api.constrains(*ACL_EDITABLE)
    def _check_acl(self):
        for rec in self:
            rec._acl_rules()
            if rec.acl_probe:
                try:
                    IPv4Address(rec.acl_probe)
                except ValueError as exc:
                    raise ValidationError('Use one IPv4 address for the access check.') from exc

    def _acl_diff(self):
        draft = self._acl_rules()
        current = self.acl_confirmed or {}
        ip = IPv4Address(self.acl_probe) if self.acl_probe else None
        lines = []
        for key, (title, ports) in SERVICES.items():
            previous = current.get(key, '').replace('\n', ', ') or 'No extra restriction'
            planned = draft.get(key, '').replace('\n', ', ') or 'No extra restriction'
            endpoints = ', '.join(f'{proto.upper()} {port}' for proto, port in ports)
            summary = planned if previous == planned else f'{previous} → {planned}'
            lines.append(f'{title} ({endpoints}): {summary}')
            if ip:
                allowed = (ip.is_loopback or key not in draft
                           or any(ip in net for net in networks(draft[key])))
                verdict = 'Pass to existing rules' if allowed else 'Drop'
                lines.append(f'  {ip} → {verdict}')
        if 'sip' in draft:
            lines.append('Include all carrier signaling addresses and office NAT addresses.')
        if 'ws' in draft or 'wss' in draft:
            lines.append('Include the proxy address seen by Asterisk.')
        if 'rtp' in draft:
            lines.append('Include media relays and WebRTC peers. Signaling and media addresses may differ.')
        if 'agent' in draft:
            lines.append('Include the Odoo host or proxy that reaches the agent.')
        return '\n'.join(lines)

    def action_acl_preview(self):
        require_admin(self.env)
        self.ensure_one()
        super().write({'acl_preview': self._acl_diff()})

    def action_acl_try(self):
        require_admin(self.env)
        self.ensure_one()
        if self.acl_state != 'ready' or self.state != 'active':
            raise ValidationError('Wait for a healthy, synchronized firewall before trying rules.')
        if self.acl_preview != self._acl_diff():
            raise ValidationError('Preview the current service access rules first.')
        if self._acl_rules() == (self.acl_confirmed or {}):
            raise ValidationError('The draft matches the active service rules.')
        super().write({'acl_trial': secrets.token_hex(16),
                       'acl_until': fields.Datetime.now() + timedelta(seconds=TRIAL_SECONDS)})
        self._log('Service trial requested', self.acl_preview, self.env.uid)

    def action_acl_keep(self):
        require_admin(self.env)
        self.ensure_one()
        if (self.acl_state != 'trial' or self.state != 'active'
                or self.acl_until <= fields.Datetime.now() + timedelta(seconds=10)):
            raise ValidationError('Confirm an acknowledged trial with more than 10 seconds remaining.')
        super().write({'acl_commit': True})
        self._log('Service confirmation requested', self.acl_trial, self.env.uid)

    def action_acl_cancel(self):
        require_admin(self.env)
        self.ensure_one()
        if not self.acl_trial or self.acl_commit:
            raise ValidationError('No unconfirmed trial to cancel.')
        self._log('Service rollback requested', self.acl_trial, self.env.uid)
        super().write({'acl_trial': False, 'acl_until': False})

    def action_acl_previous(self):
        require_admin(self.env)
        self.ensure_one()
        if not self.acl_previous or self.acl_trial:
            raise ValidationError('No previous policy available for review.')
        self.write({'acl_' + k: self.acl_previous['rules'].get(k, '') for k in SERVICES})
        self.action_acl_preview()

    def _acl_report(self, report, now):
        if report is None:
            return {'acl_session': False}
        if (not isinstance(report, dict) or type(report.get('error')) is not bool
                or not report.get('session') or any(
                    not isinstance(report.get(key), str) or report[key] and not TOKEN.fullmatch(report[key])
                    for key in ('session', 'active', 'trial'))):
            raise ValueError('Invalid ACL status')
        updates = {'acl_session': report['session'], 'acl_applied': report['active'] or False,
                   'acl_running': report['trial'] or False, 'acl_error': report['error']}
        if self.acl_trial:
            if self.acl_commit and report['active'] == self.acl_trial:
                updates.update(acl_id=self.acl_trial, acl_confirmed=self._acl_rules(),
                               acl_previous={'rules': self.acl_confirmed or {}}, acl_preview=False)
                self._log('Service policy confirmed', self.acl_trial)
            elif now >= self.acl_until or report['session'] != self.acl_session:
                self._log('Service trial expired', self.acl_trial)
            else:
                return updates
            updates.update(acl_commit=False, acl_trial=False, acl_until=False)
        elif self.acl_running and not report['trial']:
            self._log('Service rollback applied', self.acl_running)
        return updates

    def _acl_command(self):
        result = {'id': self.acl_id or '', 'rules': self.acl_confirmed or {}}
        if self.acl_trial:
            result['test'] = {
                'id': self.acl_trial, 'rules': self._acl_rules(), 'session': self.acl_session,
                'expires': calendar.timegm(self.acl_until.utctimetuple()), 'commit': self.acl_commit,
            }
        return result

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
        if set(vals) - EDITABLE - ACL_EDITABLE:
            raise AccessError('Only the firewall can report its state.')
        if not vals:
            return True
        self.ensure_one()
        old = self._policy()
        updates = dict(vals)
        if ACL_EDITABLE.intersection(vals):
            if self.acl_trial:
                raise ValidationError('Finish or cancel the current trial before changing the draft.')
            updates['acl_preview'] = False
        if EDITABLE.intersection(vals):
            updates['revision'] = secrets.token_hex(16)
        result = super().write(updates)
        changes = [f'{key}: {old[key]} → {value}' for key, value in self._policy().items()
                   if old[key] != value]
        if changes:
            self._log('Policy changed', '\n'.join(changes), self.env.uid)
        return result

    def action_refresh(self):
        require_admin(self.env)
        return {'type': 'ir.actions.client', 'tag': 'connect_asterisk.soft_reload'}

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

        acl_updates = self._acl_report(data.get('acl'), now)
        releases = []
        for ban in self.ban_ids:
            current = seen.get(ban.address)
            if current and abs((current[0] - ban.expires).total_seconds()) <= 5:
                seen.pop(ban.address)
                if ban.pending:
                    releases.append(ban.address)
                continue
            if not current and total > len(rows) and ban.expires > now:
                # The report lists at most 512 bans. Still deliver a requested release.
                if ban.pending:
                    releases.append(ban.address)
                continue
            self._log('Ban removed' if ban.expires > now else 'Ban expired', ban.address)
            ban.unlink()
        for address, (expires, reason) in seen.items():
            self.env[BAN].create({'firewall_id': self.id, 'address': address,
                                  'expires': expires, 'reason': reason})
            self._log('IP banned', f'{address} ({reason})')
        if revision and revision == self.revision and revision != self.applied:
            self._log('Policy applied', revision)
        super().write(dict(acl_updates, last_seen=now, ami_connected=data['ami'],
                           total=total, applied=revision))
        response = {'revision': self.revision, 'policy': self._policy(), 'release': releases}
        if self.acl_session:
            response['acl'] = self._acl_command()
        return response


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
        return {'type': 'ir.actions.client', 'tag': 'connect_asterisk.soft_reload'}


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
