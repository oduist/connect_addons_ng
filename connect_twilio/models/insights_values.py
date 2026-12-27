"""Allowlisted views of Voice Insights data. Never copy raw edge or device metadata."""

from math import isfinite

from odoo import fields
from odoo.exceptions import UserError

from .twilio_api import valid_sid
from .voice_history import _utc

TAGS = {
    'silence': 'Silence detected', 'detected_silence': 'Silence detected',
    'high_jitter': 'High jitter', 'high_packet_loss': 'High packet loss', 'high_latency': 'High latency',
    'high_pdd': 'Long post-dial delay', 'low_mos': 'Low speech quality score', 'ice_failure': 'ICE failed',
    'pstn_short_duration': 'Short PSTN call', 'hd_audio': 'HD audio', 'downsampled': 'HD audio downsampled',
    'invalid_requested_region': 'Invalid mixer region', 'duplicate_identity': 'Duplicate identity',
    'start_failure': 'Failed to start', 'region_configuration_issues': 'Region issue',
    'quality_warnings': 'Quality warnings', 'participant_behavior_issues': 'Participant behavior',
    'no_concurrent_participants': 'No simultaneous participants',
}
EDGES = {'sdk_edge': 'SDK', 'carrier_edge': 'Carrier', 'client_edge': 'Client', 'sip_edge': 'SIP'}
DIRECTIONS = {'inbound': 'In', 'outbound': 'Out', 'both': 'Both'}
EVENTS = {
    'error', 'warning', 'accepted', 'ringing', 'answered', 'completed', 'busy', 'canceled', 'failed',
    'connecting', 'connected', 'disconnected', 'reconnecting', 'reconnected', 'rejected', 'disconnect',
    'mute', 'unmute', 'initiated', 'no-answer', 'high-jitter', 'high-rtt', 'low-mos', 'high-packet-loss',
    'ice-connection-state', 'ice-gathering-state', 'constant-audio-input-level', 'constant-audio-output-level',
    'configurations', 'call_wrap_up', 'final_token_received', 'tts_latency', 'stt_latency', 'interrupt',
    'language_changed', 'cancel', 'accept', 'reject', 'incoming', 'outgoing', 'connect', 'connected-to-ice',
    'high-packets-lost-fraction', 'signaling-state', 'input-device-set', 'ice-candidate', 'audio-level-warning',
}
ANNOTATIONS = {
    'invalid_number': 'Invalid number', 'caller_id': 'Caller ID', 'dropped_call': 'Dropped call',
    'number_reachability': 'Number reachability', 'no_connectivity_issue': 'No connectivity issue',
}
QUALITY = {
    'no_quality_issue': 'No quality issue', 'low_volume': 'Low volume', 'choppy_robotic': 'Choppy or robotic',
    'echo': 'Echo', 'dtmf': 'DTMF', 'latency': 'Latency', 'owa': 'One-way audio', 'static_noise': 'Static noise',
}


def obj(value):
    return value if isinstance(value, dict) else {}


def number(value, maximum=10**9):
    return type(value) in (int, float) and 0 <= value <= maximum and isfinite(value)


def selected(value, allowed, default='Other'):
    return value if isinstance(value, str) and value in allowed else default


def quality_tags(tags):
    if not tags:
        return 'No quality tags reported'
    if not isinstance(tags, list):
        raise UserError('Unrecognized Voice Insights tags.')
    return ', '.join(dict.fromkeys(TAGS.get(selected(key, TAGS), 'Other condition') for key in tags))


def measures(metrics):
    """Report only numeric telemetry. A missing value is distinct from a measured zero."""
    items = []
    metrics = obj(metrics)
    for key, label, unit, maximum in (
            ('packets_loss_percentage', 'Loss', '%', 100), ('packet_loss_percentage', 'Loss', '%', 100),
            ('jitter', 'Jitter', ' ms', 100000), ('latency', 'Latency', ' ms', 100000),
            ('rtt', 'RTT', ' ms', 100000), ('mos', 'MOS', '', 5),
            ('packets_lost', 'Lost packets', '', 10**9)):
        value = metrics.get(key)
        if isinstance(value, dict):
            value = value.get('avg', value.get('value'))
        if number(value, maximum):
            items.append('%s %.12g%s' % (label, round(value, 2), unit))
    return ' · '.join(items)


def streams(data, label):
    for direction, title in DIRECTIONS.items():
        value = measures(obj(data).get(direction))
        if value:
            yield '%s %s · %s' % (label, title, value)


def checked_call(row, account, sid=None):
    if (row.account_sid != account or not valid_sid(row.call_sid, 'CA') or sid and row.call_sid != sid):
        raise UserError('Unexpected Voice Insights account or call.')
    return row


def summary(row):
    if row.processing_state not in ('complete', 'partial'):
        raise UserError('Unknown Call Summary processing state.')
    lines = [row.processing_state.title() + ' · ' + quality_tags(row.tags)]
    properties = obj(row.properties)
    delay = properties.get('pdd_ms')
    sip = properties.get('last_sip_response_num')
    if number(delay):
        lines.append('Post-dial delay %.12g ms' % round(delay, 1))
    if type(sip) is int and 100 <= sip <= 699:
        lines.append('Last SIP response %d' % sip)
    for key, label in EDGES.items():
        lines.extend(streams(obj(getattr(row, key, None)).get('metrics'), label))
    return '\n'.join(lines)


def _timestamp(value):
    stamp = _utc(value)
    return fields.Datetime.to_string(stamp) + ' UTC' if stamp else '—'


def event_line(row):
    edge = selected(row.edge, EDGES)
    level = selected(row.level, ('ERROR', 'WARNING', 'INFO', 'DEBUG'))
    name = selected(row.name, EVENTS)
    code = obj(obj(getattr(row, edge, None)).get('error')).get('code')
    suffix = ' · %s' % code if type(code) is int and 100 <= code <= 999999 else ''
    return '%s · %s · %s · %s%s' % (_timestamp(row.timestamp), EDGES.get(edge, 'Other'), level, name, suffix)


def metric_lines(rows):
    """Keep extrema for each edge and direction without retaining a device timeline."""
    samples = {}
    stats = {'jitter': ('Peak jitter', ' ms', max), 'latency': ('Peak latency', ' ms', max),
             'rtt': ('Peak RTT', ' ms', max), 'mos': ('Minimum MOS', '', min),
             'packets_lost': ('Lost packets', '', sum)}
    for row in rows:
        key = selected(row.edge, EDGES)
        stream = (EDGES.get(key, 'Other'), DIRECTIONS.get(selected(row.direction, DIRECTIONS), 'Other'))
        edge = obj(getattr(row, key, None))
        metrics = obj(edge.get('interval')) or edge
        group = samples.setdefault(stream, {'count': 0})
        group['count'] += 1
        for field in stats:
            value = metrics.get(field)
            if isinstance(value, dict):
                value = value.get('value', value.get('max'))
            if number(value, 5 if field == 'mos' else 10**9):
                group.setdefault(field, []).append(value)
    lines = []
    for (edge, direction), group in sorted(samples.items()):
        lines.append('%s %s · %s samples' % (edge, direction, group['count']))
        for key, (title, units, aggregate) in stats.items():
            if key in group:
                lines.append('%s %.12g%s' % (title, round(aggregate(group[key]), 2), units))
    return '\n'.join(lines) or 'No metrics returned.'
