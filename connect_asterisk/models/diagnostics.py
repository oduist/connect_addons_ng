"""Private, expiring measurements from the managed PBX."""
from odoo.addons.connect import compat
from datetime import datetime, timedelta, timezone
import math
import re

from odoo import api, fields, models, release
from odoo.exceptions import ValidationError

from .pbx import ADMIN, LOGIN


HEALTH = 'connect.asterisk.health'
PEER_STATES = [('registered', 'Registered'), ('unregistered', 'Unregistered'),
               ('rejected', 'Rejected'), ('stopped', 'Stopped'), ('reachable', 'Reachable'),
               ('unreachable', 'Unreachable'), ('unmonitored', 'Not qualified'),
               ('offline', 'Offline')]
FAULTS = {'unregistered', 'rejected', 'stopped', 'unreachable', 'low', 'offline'}
DISK = [('config', 'Configuration and state'), ('events', 'Pending event database'),
        ('recordings', 'Recordings'), ('voicemail', 'Voicemail'), ('logs', 'Asterisk logs')]


def _bounded(value, maximum=2 ** 31 - 1):
    if type(value) is not int or not 0 <= value <= maximum:
        raise ValueError('Invalid disk measurement')
    return value


def _reading(item):
    if not isinstance(item, dict):
        raise ValueError('Invalid peer')
    key, state, rtt = item['peer'], item['state'], item.get('latency_ms')
    if not re.fullmatch(LOGIN, key) or state not in dict(PEER_STATES):
        raise ValueError('Invalid peer state')
    if rtt is not None and (type(rtt) not in (int, float) or not math.isfinite(rtt)
                            or not 0 <= rtt <= 3600000):
        raise ValueError('Invalid peer latency')
    provider = re.fullmatch(r'provider-([1-9][0-9]{0,8})', key)
    if not provider and (key.startswith('provider-') or state not in ('registered', 'offline', 'unreachable')):
        raise ValueError('Invalid device state')
    return {'kind': 'provider' if provider else 'device', 'peer': key,
            'state': state, 'latency_ms': rtt or 0, 'has_latency': rtt is not None}


class Health(models.Model):
    _name = HEALTH
    _description = 'PBX Health History'
    _order = 'observed_at desc, id desc'
    _rec_name = 'peer'

    observed_at = fields.Datetime(required=True, index=True, default=fields.Datetime.now)
    kind = fields.Selection([('provider', 'Provider'), ('device', 'Device'),
                             ('disk', 'Storage'), ('agent', 'Agent')], required=True, index=True)
    peer = fields.Char(required=True, index=True, string='Source')
    provider_id = fields.Many2one('connect.asterisk.trunk', ondelete='set null', string='Provider')
    device_id = fields.Many2one('connect.asterisk.endpoint', ondelete='set null', string='Phone')
    state = fields.Selection(PEER_STATES + [('low', 'Low space'), ('ok', 'OK')], required=True)
    latency_ms = fields.Float(string='SIP RTT (ms)', digits=(12, 3), group_operator='avg')
    has_latency = fields.Boolean()
    free_mb = fields.Integer(string='Free (MiB)', group_operator='min')
    current = fields.Boolean(default=True, index=True, string='Latest')
    alert = fields.Selection([('loss', 'Warning'), ('recovery', 'Recovered')], index=True)
    event_key = fields.Char(index='btree_not_null')

    def _notify(self):
        group = self.env.ref(ADMIN)
        admins = group.all_user_ids if release.version_info[0] >= 19 else group.users
        for obs in self:
            failed = obs.alert == 'loss'
            label = obs.provider_id.name or obs.peer
            text = f'{label} — {dict(self._fields["state"].selection)[obs.state]}'
            if obs.kind == 'disk':
                text += f' ({obs.free_mb} MiB free)'
            for partner in admins.filtered(lambda u: u.active and not u.share).partner_id:
                self.env['bus.bus']._sendone(partner, 'simple_notification', {
                    'title': 'Oduist PBX', 'type': 'warning' if failed else 'success',
                    'sticky': False, 'message': text,
                })

    @api.model
    def _observe(self, readings, *, complete=False, at=None, event_key=None):
        """Archive transitions immediately and sample stable providers every five minutes."""
        if event_key and compat.search_count(self, [('event_key', '=', event_key)], limit=1):
            return
        now = at or fields.Datetime.now()
        domain = [('current', '=', True)]
        if not complete:
            domain.append(('peer', 'in', [r['peer'] for r in readings]))
        previous = {(h.kind, h.peer): h for h in self.search(domain)}
        updates = []
        retired = self.browse()
        for reading in readings:
            kind, peer, state = reading['kind'], reading['peer'], reading['state']
            old = previous.pop((kind, peer), None)
            historical = old and old.observed_at > now
            if old and old.state == state and not historical:
                if (kind not in ('provider', 'disk') or
                        (old.observed_at > now - timedelta(minutes=5) and
                         old.has_latency == reading.get('has_latency', False))):
                    continue
            alert = False
            if not historical:
                if old:
                    retired |= old
                if kind != 'device' and state != 'unmonitored':
                    if state in FAULTS and (not old or old.state not in FAULTS):
                        alert = 'loss'
                    elif state not in FAULTS and old and old.state in FAULTS:
                        alert = 'recovery'
            updates.append(dict(reading, alert=alert, observed_at=now,
                                event_key=event_key, current=not historical))
        if complete:
            for (kind, peer), old in previous.items():
                if kind in ('device', 'provider'):
                    retired |= old
        if retired:
            retired.write({'current': False})
        if not updates:
            return
        provider_ids = [int(u['peer'][9:]) for u in updates if u['kind'] == 'provider']
        providers = self.env['connect.asterisk.trunk'].browse(provider_ids).exists()
        devices = [u['peer'] for u in updates if u['kind'] == 'device']
        phones = {p.asterisk_sip_user: p.id for p in self.env['connect.asterisk.endpoint'].search(
            [('asterisk_channel', 'in', ['PJSIP/' + login for login in devices])])} if devices else {}
        for vals in updates:
            if vals['kind'] == 'provider':
                pid = int(vals['peer'][9:])
                if pid in providers.ids:
                    vals['provider_id'] = pid
            elif vals['kind'] == 'device':
                vals['device_id'] = phones.get(vals['peer'])
        self.create(updates).filtered('alert')._notify()

    @api.model
    def _contact(self, event):
        state = {'Reachable': 'registered', 'NonQualified': 'registered',
                 'Unreachable': 'unreachable', 'Removed': 'offline'}.get(event.get('ContactStatus'))
        name, timestamp = event.get('AOR'), event.get('EventTime')
        if (not state or not isinstance(name, str) or name.startswith('provider-')
                or not re.fullmatch(LOGIN, name) or type(timestamp) not in (int, float)
                or not 0 < timestamp < 32503680000):
            return
        at = datetime.fromtimestamp(timestamp, timezone.utc).replace(tzinfo=None, microsecond=0)
        now = fields.Datetime.now()
        if at < now - timedelta(days=30) or at > now + timedelta(minutes=5):
            return
        self._observe([{'kind': 'device', 'peer': name, 'state': state}],
                      at=at, event_key=f'{name}/{state}/{timestamp}')

    @api.model
    def _check_agent(self):
        self.env['connect.asterisk.capture'].sudo()._expire()
        self.env['connect.asterisk.supervision'].sudo()._expire()
        self.env['connect.asterisk.provisioning'].sudo()._expire()
        self.env['connect.asterisk.announcement'].sudo()._expire()
        settings = self.env['connect.settings'].sudo().search([], limit=1)
        if settings.asterisk_enabled and settings.asterisk_managed:
            self.env['connect.channel'].sudo()._asterisk_reconcile_media()
        if (settings.asterisk_enabled and settings.asterisk_managed and settings.asterisk_health_seen
                and settings.asterisk_health_seen < fields.Datetime.now() - timedelta(minutes=3)):
            self.sudo()._observe([{'kind': 'agent', 'peer': 'PBX agent', 'state': 'offline'}])

    @api.autovacuum
    def _expire_health(self):
        cutoff = fields.Datetime.now() - timedelta(days=30)
        self.search([('current', '=', False), ('observed_at', '<', cutoff)], limit=20000).unlink()


class Settings(models.Model):
    _inherit = 'connect.settings'

    asterisk_low_space = fields.Integer(string='Warn below (MiB)', default=1024, groups=ADMIN,
                                       required=True)
    asterisk_health_seen = fields.Datetime(string='Last PBX report', readonly=True, groups=ADMIN)
    asterisk_storage = fields.Text(string='Disk usage', readonly=True, groups=ADMIN)

    @api.constrains('asterisk_low_space')
    def _check_low_space(self):
        if any(not 1 <= s.asterisk_low_space <= 2 ** 31 - 1 for s in self):
            raise ValidationError('The low space threshold must be at least one MiB.')

    def _pbx_health(self, report):
        self.ensure_one()
        free = _bounded(report['free_mb'])
        media = _bounded(report.get('media_free_mb', free))
        minimum = min(free, media)
        low = minimum < self.asterisk_low_space
        readings = [{'kind': 'disk', 'peer': 'PBX storage', 'state': 'low' if low else 'ok',
                     'free_mb': minimum}, {'kind': 'agent', 'peer': 'PBX agent', 'state': 'ok'}]
        peers = report.get('peers')
        if peers is not None:
            if not isinstance(peers, list) or len(peers) > 10000:
                raise ValueError('Invalid peers')
            readings += [_reading(item) for item in peers]
            if len(set(r['peer'] for r in readings)) != len(readings):
                raise ValueError('Duplicate peers')
        usage = [f'State volume free: {free:,} MiB', f'Media volume free: {media:,} MiB']
        disk = report.get('disk')
        if disk is not None:
            if not isinstance(disk, dict):
                raise ValueError('Invalid disk data')
            for key, label in DISK:
                size = _bounded(disk[key], 2 ** 63 - 1)
                usage.append(f'{label}: {size / 1048576:,.2f} MiB')
            if disk.get('partial'):
                usage.append('Partial scan. Actual usage may be higher.')
        self.env[HEALTH]._observe(readings, complete=peers is not None)
        return {'asterisk_storage': '\n'.join(usage), 'asterisk_health_seen': fields.Datetime.now()}
