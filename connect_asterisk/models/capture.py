"""Private, typed SIP signaling captures for the managed PBX."""
from odoo.addons.connect import compat
from datetime import datetime, timedelta, timezone
import ipaddress
import re
import secrets
import struct

from odoo import api, fields, models, release
from odoo.exceptions import ValidationError
from odoo.addons.connect.compat import binary_value

from .pbx import ADMIN, require_admin
from .trace import TRACE

if release.version_info[0] >= 19:
    from odoo.models import Constraint


CAPTURE = 'connect.asterisk.capture'
METHODS = {'INVITE', 'ACK', 'BYE', 'CANCEL', 'OPTIONS', 'REGISTER', 'PRACK',
           'UPDATE', 'INFO', 'MESSAGE', 'NOTIFY', 'SUBSCRIBE', 'REFER', 'PUBLISH'}
MAX_PACKETS = 1000


def _integer(value, limit):
    if type(value) is not int or not 0 <= value <= limit:
        raise ValueError('Invalid packet field')
    return value


def _validate(packet, start):
    """Project again at the trust boundary. Do not retain unknown keys."""
    if not isinstance(packet, dict):
        raise ValueError('Expected typed packet')
    code = _integer(packet['code'], 699)
    method, dialog = packet['method'], packet['dialog']
    sec = _integer(packet['sec'], 2 ** 32 - 1)
    if ((code and code < 100) or method not in METHODS or not re.fullmatch('[a-f0-9]{32}', dialog)
            or not start - 60 <= sec <= start + 120):
        raise ValueError('Unexpected packet')
    row = dict(code=code, method=method, dialog=dialog, sec=sec,
               usec=_integer(packet['usec'], 999999), seq=_integer(packet['seq'], 2 ** 31 - 1))
    for key in ('src', 'dst'):
        row[key] = str(ipaddress.IPv4Address(packet[key]))
    for key in ('sport', 'dport'):
        row[key] = _integer(packet[key], 65535)
    return row


def _pcap(packets):
    """Build fresh Ethernet/IP/UDP records. Never serve a file supplied by the agent."""
    out = bytearray(struct.pack('<IHHIIII', 0xA1B2C3D4, 2, 4, 0, 0, 65535, 1))
    for row in packets:
        method, code = row['method'], row['code']
        first = f'SIP/2.0 {code} Response' if code else f'{method} sip:anonymous@pbx.invalid SIP/2.0'
        payload = (f'{first}\r\nCall-ID: {row["dialog"]}\r\nCSeq: {row["seq"]} {method}\r\n'
                   'Content-Length: 0\r\n\r\n').encode('ascii')
        udp = struct.pack('!HHHH', row['sport'] or 5060, row['dport'] or 5060, 8 + len(payload), 0)
        ip = struct.pack('!BBHHHBBH4s4s', 0x45, 0, 28 + len(payload), 0, 0, 64, 17, 0,
                         ipaddress.IPv4Address(row['src']).packed, ipaddress.IPv4Address(row['dst']).packed)
        total = sum(struct.unpack('!10H', ip))
        while total >> 16:
            total = (total & 0xFFFF) + (total >> 16)
        ip = ip[:10] + struct.pack('!H', 0xFFFF ^ total) + ip[12:]
        frame = b'\x00' * 12 + b'\x08\x00' + ip + udp + payload
        out.extend(struct.pack('<IIII', row['sec'], row['usec'], len(frame), len(frame)))
        out.extend(frame)
    return bytes(out)


class Capture(models.Model):
    _name = CAPTURE
    _description = 'PBX SIP Capture'
    _order = 'id desc'
    _rec_name = 'filename'

    key = fields.Char(required=True, index=True, copy=False, groups=ADMIN)
    slot = fields.Char(index=True)
    requester_id = fields.Many2one('res.users', readonly=True, string='Requested by', ondelete='set null')
    state = fields.Selection([('pending', 'Requested'), ('active', 'Capturing'),
                              ('done', 'Ready'), ('failed', 'Failed'),
                              ('discarded', 'Discarded'), ('expired', 'Expired')], required=True, index=True)
    started_at = fields.Datetime(string='Started')
    deadline = fields.Datetime(required=True, index=True, string='Expires')
    packet_count = fields.Integer(string='Packets')
    skipped = fields.Integer(string='Unsupported packets')
    truncated = fields.Boolean(string='Limit reached')
    packets = compat.Json(string='Sanitized SIP packets', groups=ADMIN)
    filename = fields.Char(required=True)
    pcap = fields.Binary(attachment=False, compute='_compute_pcap', groups=ADMIN)
    trace_ids = fields.One2many(TRACE, 'capture_id', string='Matched SIP messages')

    if release.version_info[0] >= 19:
        _single = Constraint('UNIQUE(slot)', 'Another SIP capture is already in progress.')
    else:
        _sql_constraints = [('single', 'UNIQUE(slot)', 'Another SIP capture is already in progress.')]

    @api.depends('state', 'packets', 'deadline')
    def _compute_pcap(self):
        require_admin(self.env)
        for rec in self:
            rec.pcap = (binary_value(_pcap(rec.packets or []))
                        if rec.state == 'done' and rec.deadline > fields.Datetime.now() else False)

    def action_request(self):
        require_admin(self.env)
        settings = self.env['connect.settings'].search([], limit=1)
        settings._check_managed()
        if not settings.asterisk_pbx_revision_id:
            raise ValidationError('Publish a managed PBX configuration before requesting a capture.')
        self.sudo()._expire()
        if compat.search_count(self, [('slot', '=', 'pbx')], limit=1):
            raise ValidationError('A capture is already in progress.')
        key = secrets.token_hex(16)
        capture = self.sudo().create({
            'key': key, 'requester_id': self.env.uid, 'slot': 'pbx', 'state': 'pending',
            'filename': 'oduist-sip-' + key[:10] + '.pcap',
            'deadline': fields.Datetime.now() + timedelta(seconds=60),
        })
        settings._asterisk_agent_sync()
        return {'type': 'ir.actions.act_window', 'name': 'SIP Capture', 'res_model': CAPTURE,
                'res_id': capture.id, 'view_mode': 'form', 'target': 'current'}

    def action_discard(self):
        require_admin(self.env)
        self.ensure_one()
        compat.check_access(self, 'read')
        if self.state in ('pending', 'active', 'done'):
            self.sudo()._clear('discarded')
        return True

    def action_refresh(self):
        require_admin(self.env)
        return True

    def _clear(self, state):
        self.trace_ids.unlink()
        self.write({'packets': False, 'slot': False, 'state': state})

    @api.model
    def _expire(self):
        now = fields.Datetime.now()
        due = self.search([('deadline', '<=', now), ('state', 'in', ('pending', 'active', 'done'))])
        for record in due:
            record._clear('expired' if record.state == 'done' else 'failed')

    @api.autovacuum
    def _cleanup_history(self):
        self._expire()
        self.search([('create_date', '<', fields.Datetime.now() - timedelta(days=30))]).unlink()

    @api.model
    def _pending(self):
        return self.search([('state', '=', 'pending'), ('deadline', '>', fields.Datetime.now())], limit=1).key

    @api.model
    def _report(self, data):
        if not isinstance(data, dict) or not re.fullmatch('[0-9a-f]{32}', data.get('key', '')):
            raise ValueError('Invalid capture request')
        capture = self.search([('key', '=', data['key']), ('slot', '=', 'pbx')], limit=1)
        now = fields.Datetime.now()
        if not capture or capture.deadline <= now:
            return False
        state = data['state']
        if capture.state == 'pending' and state == 'begin':
            capture.write({'started_at': now, 'state': 'active', 'deadline': now + timedelta(seconds=120)})
            return True
        if capture.state != 'active':
            return False
        if state == 'check':
            return True
        if state == 'failed':
            capture._clear('failed')
        elif state == 'done':
            packets = data['packets']
            if not isinstance(packets, list) or len(packets) > MAX_PACKETS:
                raise ValueError('Too many packets')
            start = int(capture.started_at.replace(tzinfo=timezone.utc).timestamp())
            rows = [_validate(row, start) for row in packets]
            capture.write({'packets': rows, 'skipped': _integer(data['skipped'], 2 ** 31 - 1),
                           'packet_count': len(rows), 'truncated': bool(data['truncated']),
                           'state': 'done', 'slot': False, 'deadline': now + timedelta(hours=24)})
            capture._match_dialogs()
        elif state != 'begin':
            raise ValueError('Unknown capture status')
        return False

    def _match_dialogs(self, keys=None):
        """Correlate either arrival order without keeping raw SIP identifiers."""
        Trace = self.env[TRACE]
        for capture in self:
            packets = capture.packets or []
            dialogs = {p['dialog'] for p in packets}
            if keys is not None:
                dialogs &= keys
            if not dialogs:
                continue
            index = {}
            for row in Trace.search([('kind', '=', 'channel'), ('sip_key', 'in', list(dialogs)),
                                     ('observed_at', '>=', capture.started_at - timedelta(hours=6)),
                                     ('observed_at', '<=', capture.started_at + timedelta(minutes=2))]):
                index.setdefault(row.sip_key, []).append(row)
            seen = set(capture.trace_ids.mapped('event_key'))
            entries = []
            for i, p in enumerate(packets):
                if p['dialog'] not in index:
                    continue
                event_key = f'pcap-{capture.id}-{i}'
                if event_key in seen:
                    continue
                at = datetime.fromtimestamp(p['sec'], timezone.utc).replace(tzinfo=None)
                eligible = [r for r in index[p['dialog']] if r.observed_at <= at + timedelta(seconds=3)]
                if not eligible:
                    continue
                endpoint = p['dst'] if p['src'] == '0.0.0.0' else p['src']
                direction = 'To' if p['src'] == '0.0.0.0' else 'From'
                method = (str(p['code']) + ' ' if p['code'] else '') + p['method']
                entries.append(dict(kind='sip', capture_id=capture.id, event_key=event_key,
                                    channel_id=eligible[-1].channel_id.id, sip_key=p['dialog'],
                                    observed_at=at, millisecond=p['usec'] // 1000,
                                    detail=f'{direction} {endpoint} · {method} · CSeq {p["seq"]}'))
            if entries:
                Trace.create(entries)
