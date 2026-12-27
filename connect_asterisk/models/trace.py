"""Call-scoped technical history. All identifiers refer to the managed PBX."""
from odoo.addons.connect import compat
from datetime import datetime, timedelta, timezone
import hashlib
import re

from odoo import api, fields, models

from .pbx import ADMIN, require_admin


TRACE = 'connect.asterisk.trace'
LOG_CATEGORIES = {'Channel unavailable', 'Application unavailable', 'Channel request failed',
                  'Route unavailable', 'Missing file', 'Missing resource', 'Authentication failed',
                  'Media negotiation failed', 'Timeout'}
METRICS = {'rxcount', 'txcount', 'lp', 'rlp', 'rxjitter', 'txjitter', 'rtt'}


def _quality(raw):
    stats = {}
    for pair in raw[:1024].split(';'):
        key, _, value = pair.partition('=')
        if key in METRICS and re.fullmatch(r'\d{1,10}(?:\.\d{1,10})?', value):
            stats[key] = float(value)
    if not METRICS <= stats.keys():
        return None
    if not (stats['rxcount'] or stats['txcount']):
        return None
    if any(v > 2 ** 31 - 1 for v in stats.values()):
        return None
    rx, tx, lost, remote = (int(stats[k]) for k in ('rxcount', 'txcount', 'lp', 'rlp'))
    return dict(kind='media', detail=f'RTP received {rx}, sent {tx}, lost {lost}, remote lost {remote}',
                rx_packets=rx, tx_packets=tx, lost=lost, remote_lost=remote,
                loss_pct=100 * lost / (rx + lost) if rx + lost else 0,
                rx_jitter=1000 * stats['rxjitter'], tx_jitter=1000 * stats['txjitter'],
                rtt_ms=1000 * stats['rtt'], has_rtt=bool(stats['rtt']))


def _detail(event):
    name = event.get('Event')
    if name == 'Newchannel':
        return dict(kind='channel', detail='Channel opened')
    if name == 'Newstate' and event.get('ChannelStateDesc') == 'Up':
        return dict(kind='channel', detail='Answered')
    if name == 'Hangup':
        cause = str(event.get('Cause', ''))
        if not re.fullmatch(r'\d{1,3}', cause):
            return None
        text = str(event.get('Cause-txt') or '')
        if not re.fullmatch(r"[a-zA-Z0-9 ,.'()/_-]{1,100}", text):
            text = ''
        return dict(kind='hangup', detail=f'Cause {cause} {text}'.rstrip(), cause=int(cause))
    if name == 'Newexten':
        ctx, app, priority = (str(event.get(key, '')) for key in ('Context', 'Application', 'Priority'))
        if (re.fullmatch(r'[a-zA-Z0-9_-]{1,60}', ctx) and re.fullmatch(r'[A-Za-z]{1,32}', app)
                and re.fullmatch(r'[0-9]{1,6}', priority)):
            return dict(kind='dialplan', detail=f'{ctx} · {priority} · {app}')
    if name == 'AsteriskLog':
        level, source, tag = (str(event.get(k, '')) for k in ('Level', 'Source', 'LogID'))
        number = str(event.get('Line', ''))
        category = event.get('Category', '')
        if (level in ('WARNING', 'NOTICE', 'ERROR') and re.fullmatch(r'[A-Za-z_0-9./-]{1,80}\.c', source)
                and re.fullmatch(r'[0-9a-fA-F]{8}', tag) and re.fullmatch(r'\d{0,8}', number)):
            location = source + (':' + number if number else '')
            detail = f'{level} · {location}'
            if isinstance(category, str) and category in LOG_CATEGORIES:
                detail += f' · {category}'
            return dict(kind='log', log_id='C-' + tag, detail=detail)
    if name != 'VarSet':
        return None
    var = event.get('Variable')
    value = str(event.get('Value') or '')
    if var == 'RTPAUDIOQOS':
        return _quality(value)
    if var == 'PBX_LOGID' and re.fullmatch(r'\[C-[0-9a-fA-F]{8}\]', value):
        return dict(kind='channel', log_id=value[1:-1], detail='Asterisk ' + value)
    if var == 'PBX_SIPID' and re.fullmatch(r'[0-9a-f]{32}', value):
        return dict(kind='channel', sip_key=value, detail='SIP dialog ' + value[:12])
    if var == 'PBX_PROVIDER' and re.fullmatch(r'provider-[0-9]{1,10}', value):
        return dict(kind='route', detail='Inbound · ' + value)
    if var == 'PBX_DEST' and re.fullmatch(r'[a-z]{2,20}-[0-9]{1,20}', value):
        return dict(kind='route', detail='Destination · ' + value)
    if var in ('DIALSTATUS', 'PBX_QUEUE_RESULT') and re.fullmatch(r'[A-Z_]{1,40}', value):
        return dict(kind='route', detail=('Queue' if var == 'PBX_QUEUE_RESULT' else 'Dial') + ' · ' + value)
    return None


class Trace(models.Model):
    _name = TRACE
    _description = 'PBX Call Diagnostics'
    _order = 'observed_at, millisecond, id'
    _rec_name = 'detail'

    observed_at = fields.Datetime(required=True, index=True)
    millisecond = fields.Integer(string='ms', group_operator=False)
    local_time = fields.Char(compute='_compute_local_time', string='Local time')
    event_key = fields.Char(required=True, index=True)
    kind = fields.Selection([('channel', 'Channel'), ('dialplan', 'Dialplan'), ('route', 'Route'),
                             ('hangup', 'Hangup'), ('media', 'Media'), ('log', 'Asterisk log'),
                             ('sip', 'SIP')], required=True, index=True)
    capture_id = fields.Many2one('connect.asterisk.capture', ondelete='cascade', index='btree_not_null')
    channel_id = fields.Many2one('connect.channel', required=True, ondelete='cascade', index=True)
    call_id = fields.Many2one(related='channel_id.call', store=True, index=True, string='Call')
    channel_name = fields.Char(related='channel_id.asterisk_channel')
    peer = fields.Char(index=True)
    detail = fields.Char(required=True)
    log_id = fields.Char(string='Log tag')
    sip_key = fields.Char(string='Dialog fingerprint', index='btree_not_null')
    cause = fields.Integer(group_operator=False)
    rx_packets = fields.Integer(string='Received')
    tx_packets = fields.Integer(string='Sent')
    lost = fields.Integer(string='Lost')
    remote_lost = fields.Integer(string='Remote loss')
    loss_pct = fields.Float(string='Loss (%)', digits=(9, 3), group_operator='avg')
    rx_jitter = fields.Float(string='RX jitter (ms)', digits=(18, 3), group_operator='avg')
    tx_jitter = fields.Float(string='TX jitter (ms)', digits=(18, 3), group_operator='avg')
    rtt_ms = fields.Float(string='RTCP RTT (ms)', digits=(18, 3), group_operator='avg')
    has_rtt = fields.Boolean()

    @api.depends('observed_at', 'millisecond')
    @api.depends_context('tz')
    def _compute_local_time(self):
        for item in self:
            when = fields.Datetime.context_timestamp(item, item.observed_at)
            item.local_time = f'{when:%H:%M:%S}.{item.millisecond:03d}'

    @api.model
    def _ingest(self, payload):
        """Match after processing the ledger so a new channel in this batch is visible."""
        pending = {}
        now = fields.Datetime.now()
        for event in payload:
            if not isinstance(event, dict):
                continue
            sid, timestamp = event.get('Uniqueid'), event.get('EventTime')
            if (not isinstance(sid, str) or not 1 <= len(sid) <= 128 or
                    type(timestamp) not in (int, float) or not 0 < timestamp < 32503680000):
                continue
            when = datetime.fromtimestamp(timestamp, timezone.utc).replace(tzinfo=None)
            data = _detail(event)
            if not data or when > now + timedelta(minutes=5):
                continue
            if when < now - timedelta(days=30 if data['kind'] == 'media' else 7):
                continue
            key = hashlib.sha256(f'{sid}|{timestamp}|{data["kind"]}|{data["detail"]}'.encode()).hexdigest()
            pending[key] = (sid, dict(data, observed_at=when.replace(microsecond=0),
                                      millisecond=when.microsecond // 1000, event_key=key))
        if not pending:
            return
        for existing in self.search([('event_key', 'in', list(pending))]):
            pending.pop(existing.event_key, None)
        if not pending:
            return
        channels = {c.sid: c for c in self.env['connect.channel'].search([
            ('sid', 'in', list({p[0] for p in pending.values()})), ('asterisk_channel', '!=', False)])}
        values = []
        for sid, vals in pending.values():
            channel = channels.get(sid)
            if channel:
                peer = re.match(r'^PJSIP/(.+)-[0-9a-fA-F]{8,}$', channel.asterisk_channel)
                values.append(dict(vals, channel_id=channel.id, peer=peer[1] if peer else False))
        if values:
            records = self.create(values)
            keys = set(records.filtered('sip_key').mapped('sip_key'))
            if keys:
                self.env['connect.asterisk.capture'].search([
                    ('state', '=', 'done'), ('deadline', '>', now)])._match_dialogs(keys)

    @api.autovacuum
    def _expire_traces(self):
        now = fields.Datetime.now()
        for op, days in [('!=', 7), ('=', 30)]:
            self.search([('observed_at', '<', now - timedelta(days=days)),
                         ('kind', op, 'media')], limit=50000).unlink()


class Call(models.Model):
    _inherit = 'connect.call'

    asterisk_has_trace = fields.Boolean(compute='_compute_asterisk_has_trace', groups=ADMIN)

    @api.depends('channels.asterisk_channel')
    def _compute_asterisk_has_trace(self):
        for call in self:
            call.asterisk_has_trace = bool(compat.search_count(self.env[TRACE],
                [('call_id', '=', call.id)], limit=1)) if call.id else False

    def action_pbx_trace(self):
        require_admin(self.env)
        self.ensure_one()
        compat.check_access(self, 'read')
        return {'type': 'ir.actions.act_window', 'name': 'PBX Call Diagnostics',
                'res_model': TRACE, 'view_mode': 'tree,form',
                'domain': [('call_id', '=', self.id)]}
