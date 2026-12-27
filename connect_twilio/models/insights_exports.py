"""Sanitize Voice Insights reports and verify authenticated page provenance."""

import csv
from datetime import datetime, timezone
from io import StringIO
import json
import re
from urllib.parse import urlsplit

from odoo.exceptions import UserError, ValidationError

from .insights_values import number
from .twilio_api import JsonPayload, read_pages, request

ID = re.compile(r'voiceinsights_report_[a-z0-9]{26}')
TYPES = [('account', 'Account'), ('inbound', 'Inbound numbers'), ('outbound', 'Outbound numbers')]
FILTER_KEYS = {
    'call_state': ('completed', 'fail', 'busy', 'noanswer', 'canceled'),
    'call_direction': ('inbound', 'outbound'),
    'call_type': ('carrier', 'sip', 'trunking', 'client', 'whatsapp'),
    'silent': ('true', 'false'),
}
ACCOUNT = ('call_deliverability_score', 'call_answer_score', 'total_calls', 'call_direction', 'call_state',
           'call_type', 'aloc', 'twilio_edge_location', 'caller_country_code', 'callee_country_code',
           'average_queue_time_ms', 'silent_calls_percentage', 'network_issues', 'KYT', 'answering_machine_detection')
PHONE = ('total_calls', 'call_answer_score', 'call_state_percentage', 'silent_calls_percentage')
OUTBOUND = ('calls_by_device_type', 'answer_rate_device_type', 'blocked_calls_by_carrier',
            'short_duration_calls_percentage', 'long_duration_calls_percentage',
            'potential_robocalls_percentage', 'answering_machine_detection')
MAX_EXPORT = 12 * 1024 * 1024


def filters(value):
    """Accept only the documented account filter dimensions."""
    result = []
    for line in (value or '').splitlines():
        if not line.strip():
            continue
        key, sep, values = line.partition('=')
        key = key.strip()
        parts = [v.strip() for v in values.split(',')]
        if (not sep or len(parts) > 250 or len(parts) != len(set(parts))
                or any(item['key'] == key for item in result)):
            raise ValidationError('Use one filter per line with distinct, comma-separated values.')
        if key in ('caller_country_code', 'callee_country_code'):
            valid = all(re.fullmatch('[A-Z]{2}', v) for v in parts)
        elif key == 'twilio_regions':
            valid = all(re.fullmatch('[a-z]{2}[0-9]', v) for v in parts)
        else:
            valid = all(v in FILTER_KEYS.get(key, ()) for v in parts)
        if not valid:
            raise ValidationError('Unsupported report filter or value. Check the Voice Insights guide.')
        result.append({'key': key, 'values': parts})
    return result


def same_window(meta, body):
    if not isinstance(meta, dict):
        return False

    def stamp(value):
        date = datetime.fromisoformat(value.replace('Z', '+00:00'))
        return date.astimezone(timezone.utc) if date.tzinfo else None

    def normalized(items):
        return sorted((entry['key'], sorted(entry['values'])) for entry in items or [])

    try:
        return (all(stamp(meta[k]) == stamp(v) for k, v in body['time_range'].items())
                and normalized(meta.get('filters')) == normalized(body.get('filters')))
    except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
        return False


def checked_report(row, account, body, expected=None):
    if (row.account_sid != account or not ID.fullmatch(row.report_id or '')
            or expected and row.report_id != expected or row.status not in ('created', 'running', 'completed')
            or not same_window(row.request_meta, body)):
        raise UserError('Report does not match the reviewed account, period, filters or identifier.')
    return row


def submit_report(api, kind, account, body):
    if kind == 'account':
        method, key = api.reports.create, 'insights_v2_create_account_report_request'
    else:
        method = api.inbound_reports.create if kind == 'inbound' else api.outbound_reports.create
        key = 'insights_v2_create_phone_numbers_report_request'
    row = request('Voice Insights report', method, **{key: JsonPayload(body)})
    checked_report(row, account, body)
    return {'report_id': row.report_id, 'state': 'created' if row.status == 'created' else 'running'}


def _metric(value, level=0):
    # Only numbers, bounded dimension names and metric groups. No arbitrary
    # values, provider URLs or personal attributes from future response fields.
    if value is None or number(value, 10**15):
        return value
    if level < 9 and isinstance(value, dict) and len(value) <= 500:
        return {k: _metric(v, level + 1) for k, v in value.items()
                if re.fullmatch(r'[A-Za-z][A-Za-z0-9 _-]{0,80}', k) and k not in ('url', 'links', 'metadata')}
    if level < 9 and isinstance(value, list) and len(value) <= 1000:
        return [_metric(v, level + 1) for v in value]
    if isinstance(value, str):
        # Carriers and branded use cases are free text. Hide an unusual name
        # without losing the paid report.
        return value if re.fullmatch(r'[A-Za-z][A-Za-z0-9 _-]{0,60}', value) else 'Other'
    raise UserError('Unknown or oversized report metric. No export was saved.')


def _values(row, keys):
    if not isinstance(row, dict) or type(row.get('total_calls')) is not int:
        raise UserError('The report is missing the total number of calls.')
    return {k: _metric(row[k]) for k in keys if k in row and row[k] is not None}


def _phone_rows(api, kind, key, size):
    path = '/v2/Voice/Reports/PhoneNumbers/%s/%s' % (kind.title(), key)

    def verify_page(page, index):
        # Rows have no report ID or account. Verify this page as well as the
        # next cursor in read_pages, including the final page.
        meta = page._payload['meta']
        current = urlsplit(meta['url'])
        if (meta['key'] != 'reports' or meta['page'] != index or current.path != path
                or current.scheme != 'https' or current.netloc != 'insights.twilio.com' or current.fragment
                or not isinstance(page._payload['reports'], list) or 'next_page_url' not in meta):
            raise UserError('The phone report returned an unrelated or incomplete page.')

    resource = api.inbound(key) if kind == 'inbound' else api.outbound(key)
    rows = read_pages(resource, 'phone report', page_size=500, max_items=size, check_page=verify_page)
    seen, data = set(), []
    for row in rows:
        handle = row.handle
        if (not isinstance(handle, str) or not re.fullmatch(r'\+?[0-9]{1,15}', handle)
                or handle in seen):
            raise UserError('Unexpected or duplicate phone number in the report.')
        seen.add(handle)
        values = _values(vars(row), PHONE + (OUTBOUND if kind == 'outbound' else ()))
        data.append(dict(handle=handle, **values))
    return data


def report_result(api, kind, account, key, body):
    if kind == 'account':
        row = request('account report', api.reports(key).fetch)
        checked_report(row, account, body, key)
        if row.status != 'completed':
            return 'running', None, 0
        data = _values(row.report, ACCOUNT)
        total = data['total_calls']
    else:
        data = _phone_rows(api, kind, key, body['size'])
        if not data:
            # Empty pages have no job status. Allow another read, never
            # interpret an empty page as proof that no calls took place.
            return 'empty', None, 0
        total = sum(v['total_calls'] for v in data)
    payload = json.dumps({'type': kind, 'request': body, 'data': data}, allow_nan=False, sort_keys=True)
    if len(payload) > MAX_EXPORT:
        raise UserError('Choose a smaller report. No partial data was saved.')
    return 'ready', payload, total


def phone_csv(payload):
    rows = json.loads(payload)['data']
    out = StringIO(newline='')
    writer = csv.writer(out)
    columns = ('total_calls', 'call_answer_score', 'silent_calls_percentage')
    states = FILTER_KEYS['call_state']
    writer.writerow(['phone', *columns, *[k + '_percentage' for k in states]])
    for row in rows:
        # Force spreadsheet text even for international numbers starting in +.
        values = [row.get(k) for k in columns] + [(row.get('call_state_percentage') or {}).get(k) for k in states]
        if any(v is not None and not number(v, 10**15) for v in values):
            raise UserError('Unexpected values in the phone report.')
        writer.writerow(["'" + row['handle'], *values])
    return out.getvalue()
