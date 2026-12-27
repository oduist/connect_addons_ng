"""Parse signed status callbacks without retaining the request or provider details."""

import json
import re
from datetime import timedelta

from odoo import fields
from odoo.exceptions import AccessError, ValidationError

from .live_profile import unique_object
from .twilio_api import valid_sid

RESOURCE = {
    'caption': ('Transcription', 'GT'),
    'stream': ('Stream', 'MZ'),
    'siprec': ('Siprec', 'SR'),
}
TRACK_LABELS = {'inbound_track': 'Inbound', 'outbound_track': 'Outbound'}
MAX_LINES = 8
AGE = timedelta(minutes=2)
INVALID = 'Invalid live voice callback.'
DENIED = 'Unrecognized live voice session.'


def event_data(session, form):
    """The account and call must agree even if the resource response was lost."""
    prefix, resource = RESOURCE[session.kind]
    sid = form.get(prefix + 'Sid')
    name = form.get(prefix + 'Name') or form.get('Name')
    if (form.get('AccountSid') != session.account_sid or form.get('CallSid') != session.call_sid
            or not valid_sid(sid, resource) or session.sid and sid != session.sid
            or name and name != session.name):
        raise AccessError(DENIED)
    event = form.get(prefix + 'Event', '')
    allowed = ['started', 'stopped', 'error']
    if session.kind == 'caption':
        allowed.append('content')
    if event not in [prefix.lower() + '-' + key for key in allowed]:
        raise ValidationError(INVALID)
    return sid, event.split('-')[-1]


def caption(session, form):
    """Merge a partial or final phrase into a small chronological window."""
    raw, track, sequence = (form.get(key) for key in ('TranscriptionData', 'Track', 'SequenceId'))
    final = form.get('Final')
    if (track not in TRACK_LABELS or session.track not in (track, 'both_tracks')
            or final not in ('true', 'false') or not isinstance(sequence, str)
            or not re.fullmatch(r'[0-9]{1,9}', sequence)
            or not isinstance(raw, str) or len(raw) > 65536):
        raise ValidationError(INVALID)
    try:
        phrase = json.loads(raw, object_pairs_hook=unique_object)['transcript']
        if not isinstance(phrase, str) or '\0' in phrase:
            raise ValueError()
        phrase.encode('utf-8')
    except (ValueError, KeyError, TypeError, RecursionError):
        raise ValidationError(INVALID) from None
    phrase = ' '.join(phrase.split())[:600]
    seq = int(sequence)
    if not phrase or (final == 'false' and not session.interim):
        return {}
    now = fields.Datetime.now()
    rows = session._recent(now)
    if (any(row['seq'] == seq for row in rows) or seq <= session.floor
            or not rows and session.caption_at and seq <= session.last_sequence):
        return {}
    if final == 'false' and any(row['track'] == track and row['seq'] > seq for row in rows):
        return {}
    rows = [row for row in rows if row['track'] != track or row['final'] or row['seq'] > seq]
    rows.append(dict(seq=seq, track=track, final=final == 'true', phrase=phrase, at=fields.Datetime.to_string(now)))
    rows.sort(key=lambda row: row['seq'])
    dropped = rows[:-MAX_LINES]
    floor = max(session.floor, dropped[-1]['seq']) if dropped else session.floor
    return dict(lines=rows[-MAX_LINES:], floor=floor, last_sequence=max(session.last_sequence, seq), caption_at=now)
