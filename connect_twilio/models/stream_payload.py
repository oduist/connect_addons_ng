"""Normalize only the fields needed to compare a signed CloudEvent."""

from odoo.addons.connect import compat
import json
import re
from datetime import datetime, timezone

from odoo.exceptions import AccessError, ValidationError
from odoo.addons.connect.models.channel import CALL_END_STATUSES

from .message_event import ORDER
from .twilio_api import valid_sid
from .voice import PROGRESS

STREAM = 'connect.twilio.event.stream'
EVENT = 'connect.twilio.stream.event'
VOICE = 'com.twilio.voice.status-callback.call.'
SUMMARY = 'com.twilio.voice.insights.call-summary.complete'
MESSAGE = 'com.twilio.messaging.message.'
INBOUND = 'com.twilio.messaging.inbound-message.received'
TEST = 'com.twilio.eventstreams.test-event'
SCHEMAS = 'https://events-schemas.twilio.com/'
CALL_STATUS = {'initiated': 'initiated', 'ringing': 'ringing', 'answered': 'in-progress', 'completed': 'completed'}
# Voice Insights has its own call states. A complete summary always describes
# an ended call, even when its state does not name a ledger outcome.
SUMMARY_STATUS = {**{status: status for status in CALL_END_STATUSES}, 'noanswer': 'no-answer', 'fail': 'failed',
                  'undialed': 'ended', 'ringing': 'ended', 'answered': 'ended'}
TYPES = {
    **{VOICE + name: ('Voice.WebhookEvent', 2) for name in CALL_STATUS},
    SUMMARY: ('VoiceInsights.CallSummary', 10),
    **{MESSAGE + name: ('Messaging.MessageStatus', 8)
       for name in ('queued', 'sent', 'delivered', 'read', 'failed', 'undelivered')},
    INBOUND: ('Messaging.InboundMessageV1', 8),
}
TYPE_NAMES = [(name, name.removeprefix('com.twilio.')) for name in TYPES]
TEST_SCHEMA = SCHEMAS + 'EventStreams.TestSink/1'
INVALID = 'Invalid Event Streams delivery.'
DENIED = 'Unrecognized Twilio sender or subscription.'


def timestamp(value):
    if not isinstance(value, str) or not re.fullmatch(
            r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,9})?(?:Z|[+-]\d\d:\d\d)', value):
        raise ValidationError(INVALID)
    try:
        # Keep milliseconds for ordering events within the same second.
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00')).astimezone(timezone.utc)
        if parsed.year < 2008 or parsed.year > 2100:
            raise ValueError()
        return parsed.replace(tzinfo=None)
    except (ValueError, OverflowError):
        raise ValidationError(INVALID) from None


def _object(raw):
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except (ValueError, RecursionError):
            raise ValidationError(INVALID) from None
    if not isinstance(raw, dict):
        raise ValidationError(INVALID)
    return raw


def _account(stream, entries, *, leg=None):
    accounts = [source[key] for source in entries for key in ('account_sid', 'accountSid', 'AccountSid')
                if key in source]
    if accounts:
        if any(value != stream.account_sid for value in accounts):
            raise AccessError(DENIED)
    elif not leg or not compat.search_count(stream.env['connect.channel'], [
            ('sid', '=', leg), ('twilio_account_sid', '=', stream.account_sid)], limit=1):
        raise AccessError(DENIED)


def _voice(stream, event, data, kind):
    sid = data.get('sid')
    params = _object(_object(data.get('request', {})).get('parameters', {}))
    if not valid_sid(sid, 'CA') or params.get('CallSid', sid) != sid:
        raise ValidationError(INVALID)
    _account(stream, [event, data, params], leg=sid)
    status = CALL_STATUS[kind.removeprefix(VOICE)]
    actual = params.get('CallStatus', status)
    if actual != status and not (status == 'completed' and actual in CALL_END_STATUSES):
        raise ValidationError(INVALID)
    # "completed" is a terminal notification and does not imply a successful call.
    if status == 'completed' and 'CallStatus' not in params:
        actual = 'ended'
    return 'call', sid, actual


def _message(stream, event, data, kind):
    _account(stream, [event, data])
    sid = data.get('messageSid')
    expected = kind.rsplit('.', 1)[-1]
    status = data.get('messageStatus', expected)
    if (not valid_sid(sid, '(?:SM|MM)') or not isinstance(status, str) or status.lower() != expected
            or data.get('eventName', kind) != kind):
        raise ValidationError(INVALID)
    return 'message', sid, expected


def normalize(stream, event):
    """No routing, ledger writes, schema downloads or message body retention."""
    if not isinstance(event, dict) or event.get('specversion') != '1.0':
        raise ValidationError(INVALID)
    kind, key = event.get('type'), event.get('id')
    data = _object(event.get('data'))
    source = event.get('source')
    if not isinstance(source, str) or not source or not isinstance(kind, str):
        raise ValidationError(INVALID)
    if valid_sid(source, 'AC') and source != stream.account_sid:
        raise AccessError(DENIED)
    if kind == TEST:
        if key != stream.account_sid or source != 'Sink' or not stream.sink_sid:
            raise AccessError(DENIED)
        _account(stream, [dict(accountSid=key), event, data])
        test = data.get('test_id')
        if (event.get('dataschema') not in (TEST_SCHEMA, TEST_SCHEMA + '.json')
                or not isinstance(test, str) or not re.fullmatch(
                    r'(?:[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}|[A-Za-z]{2}[0-9a-fA-F]{32})', test)):
            raise ValidationError(INVALID)
        return {'test': test, 'at': timestamp(event.get('time'))}
    if not stream.subscription_sid or kind not in TYPES or kind not in (stream.subscribed or {}):
        raise AccessError(DENIED)
    if not valid_sid(key, '(?:EZ|NO)'):
        raise ValidationError(INVALID)
    schema, latest = TYPES[kind]
    version = stream.subscribed[kind]
    url = SCHEMAS + schema + '/' + str(version)
    if not 1 <= version <= latest or event.get('dataschema') not in (url, url + '.json'):
        raise ValidationError(INVALID)
    if kind.startswith(VOICE):
        family, sid, status = _voice(stream, event, data, kind)
    elif kind == SUMMARY:
        _account(stream, [event, data])
        family, sid, state = 'call', data.get('call_sid'), data.get('call_state')
        if not valid_sid(sid, 'CA') or not isinstance(state, str) or state not in SUMMARY_STATUS:
            raise ValidationError(INVALID)
        status = SUMMARY_STATUS[state]
    else:
        family, sid, status = _message(stream, event, data, kind)
    at = timestamp(event.get('time') or data.get('timestamp') or data.get('end_time'))
    return dict(event_id=key, event_type=kind, version=version, family=family,
                resource_sid=sid, state_seen=status, occurred=at.replace(microsecond=0),
                fractional=at.microsecond)


def compare(family, remote, local):
    if remote == local or (remote == 'ended' and local in CALL_END_STATUSES):
        return 'match'
    if family == 'call':
        if remote in PROGRESS and (local in CALL_END_STATUSES or
                                   local in PROGRESS and PROGRESS.index(local) > PROGRESS.index(remote)):
            return 'older'
    elif remote in ORDER and (ORDER.get(local, 0) > ORDER[remote] or
                              local in ('undelivered', 'failed', 'canceled') and ORDER[remote] <= ORDER['sent']):
        return 'older'
    return 'different'
