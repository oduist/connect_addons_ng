"""Bounded Telnyx insight templates and response validation."""
from datetime import date, datetime, timezone
import json
import re

from odoo import fields

from .ai_gather import BAD_TEXT, _unique


INTAKE = {
    'topic': ('string', 'Short purpose of this call.'),
    'product': ('string', 'Product or service explicitly requested.'),
    'quantity': ('integer', 'Confirmed number of units. Omit if unknown.'),
    'requested_date': ('string', 'Explicitly confirmed calendar date, YYYY-MM-DD. Omit relative dates.'),
    'outcome': ('string', 'Actual outcome of this conversation.'),
    'next_step': ('string', 'Agreed action without inventing a commitment.'),
}
INTAKE_SCHEMA = {
    'type': 'object', 'additionalProperties': False, 'required': ['topic'],
    'properties': {key: {'type': kind, 'description': text} for key, (kind, text) in INTAKE.items()},
}
IDENTIFIER = re.compile(r'[A-Za-z0-9_-]{1,128}')
QUALITY_NUMBERS = {
    'time_to_first_speech_ms': 'telnyx_first_speech_ms',
    'response_latency_p50_ms': 'telnyx_latency_p50',
    'response_latency_p95_ms': 'telnyx_latency_p95',
    'user_turn_count': 'telnyx_user_turns',
    'assistant_turn_count': 'telnyx_assistant_turns',
    'silence_timeout_count': 'telnyx_silence_timeouts',
    'error_count': 'telnyx_ai_errors',
}
FAILURES = {'stt_failure': 'STT', 'llm_failure': 'LLM', 'tts_failure': 'TTS'}
QUALITY_FIELDS = set(QUALITY_NUMBERS.values()) | {
    'telnyx_quality_at', 'telnyx_quality_attempt', 'telnyx_ai_version', 'telnyx_ai_end_reason',
    'telnyx_ai_task', 'telnyx_ai_loop', 'telnyx_ai_failures', 'telnyx_quality_present', 'telnyx_ai_handoff',
    'telnyx_ai_handoff_key',
}


def timestamp(raw):
    if not isinstance(raw, str) or len(raw) > 40:
        return None
    try:
        value = datetime.fromisoformat(raw.replace('Z', '+00:00'))
        return value.astimezone(timezone.utc) if value.tzinfo else None
    except (ValueError, OverflowError):
        return None


def ordered_turns(messages, *, strict=False):
    """Prefer actual speech time. Older single-agent exports had no timestamps."""
    times = [timestamp(m.get('sent_at')) or timestamp(m.get('created_at')) for m in messages]
    if not all(times):
        return None if strict else messages
    return [turn for _, turn in sorted(zip(times, messages), key=lambda row: row[0])]


def speech_text(message):
    """Keep spoken text from legacy strings and multimodal content blocks."""
    text = message.get('text') or message.get('content')
    if isinstance(text, str):
        return text.strip()
    if not isinstance(text, list):
        return ''
    parts = []
    for item in text:
        if isinstance(item, dict):
            if item.get('type') not in (None, 'text', 'output_text'):
                continue
            item = item.get('text')
        if isinstance(item, str) and item.strip():
            parts.append(item.strip())
    return ' '.join(parts)


def parse_intake(raw):
    if isinstance(raw, str) and len(raw) <= 16384:
        try:
            raw = json.loads(raw, object_pairs_hook=_unique)
        except (ValueError, RecursionError):
            return {}
    if not isinstance(raw, dict) or set(raw) - INTAKE.keys():
        return {}
    result = {}
    for key, value in raw.items():
        if value is None or value == '':
            continue
        if key == 'quantity':
            if type(value) is not int or not 1 <= value <= 1000000:
                return {}
        elif not isinstance(value, str) or len(value) > 500 or BAD_TEXT.search(value):
            return {}
        else:
            value = value.strip()
            if key == 'requested_date':
                try:
                    if date.fromisoformat(value).isoformat() != value:
                        return {}
                except ValueError:
                    return {}
        if value:
            result[key] = value
    return result if result.get('topic') else {}


def split_insights(items, summary_id, intake_id):
    """Some legacy summary events omit the template ID entirely."""
    text, intake = '', {}
    for item in items:
        if not isinstance(item, dict):
            continue
        key, raw = item.get('insight_id'), item.get('result')
        if intake_id and key == intake_id:
            intake = intake or parse_intake(raw)
        elif (not text and (not key or key == summary_id) and isinstance(raw, str)
              and not raw.lstrip().startswith(('{', '['))):
            text = raw.strip()
    return text, intake


def quality_values(record, conversation, assistant):
    if (not isinstance(record, dict) or record.get('conversation_id') != conversation
            or not assistant or record.get('assistant_id') != assistant):
        return {}
    values = {}
    for key, field in QUALITY_NUMBERS.items():
        value = record.get(key)
        if value is None:
            continue
        if type(value) not in (int, float) or not 0 <= value <= 2147483647:
            return {}
        values[field] = round(value)
    for key in (*FAILURES, 'loop_detected', 'task_success'):
        if record.get(key) is not None and type(record[key]) is not bool:
            return {}
    for key, field in [('assistant_version_id', 'telnyx_ai_version'), ('end_reason', 'telnyx_ai_end_reason')]:
        value = record.get(key)
        if value is not None:
            if not isinstance(value, str) or not IDENTIFIER.fullmatch(value):
                return {}
            values[field] = value
    # A version alone is not a report. Marking it complete would stop all retries.
    if (not values.keys() - {'telnyx_ai_version'}
            and all(record.get(k) is None for k in (*FAILURES, 'loop_detected', 'task_success'))):
        return {}
    values.update(
        telnyx_ai_task={True: 'success', False: 'failure'}.get(record.get('task_success'), 'unknown'),
        telnyx_ai_loop={True: 'yes', False: 'no'}.get(record.get('loop_detected'), 'unknown'),
        telnyx_ai_failures=', '.join(name for key, name in FAILURES.items() if record.get(key)),
        telnyx_quality_present=list(values),
        telnyx_quality_at=fields.Datetime.now(),
    )
    return values
