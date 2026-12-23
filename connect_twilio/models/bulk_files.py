"""Validate and compare one Twilio gzip day without persisting its contents."""

from collections import Counter, defaultdict
from datetime import date
import gzip
import io
import json
import re
import time
from urllib.parse import parse_qs, urlsplit
import zlib

from odoo.exceptions import UserError

from .twilio_api import read_pages, request, valid_sid
from .voice_download import voice_download

MAX_FILE = 64 * 1024 * 1024
MAX_TEXT = 256 * 1024 * 1024
MAX_LINE = 1024 * 1024
MAX_ROWS = 250000
FORMATS = {'Calls': 'CA', 'Messages': '(?:SM|MM)', 'Conferences': 'CF', 'Participants': 'CA'}
UNAVAILABLE = 'The export is unavailable, expired or does not match the selected account and resource.'
TOO_BIG = 'This day exceeds the Connect file limits. Use Twilio Console for large exports.'


def iso_day(value):
    try:
        if not isinstance(value, str) or not re.fullmatch(r'\d{4}-\d\d-\d\d', value):
            raise ValueError()
        return date.fromisoformat(value)
    except ValueError:
        raise UserError('Twilio returned an invalid UTC date.') from None


def inventory(api, resource):
    source = api.exports(resource)
    if request('export resource', source.fetch).resource_type != resource:
        raise UserError(UNAVAILABLE)
    days = {}
    for item in read_pages(source.days, 'available export days'):
        day = iso_day(item.day).isoformat()
        if (item.resource_type != resource or day in days or type(item.size) is not int or item.size < 0
                or not isinstance(item.create_date, str)
                or not re.fullmatch(r'\d{4}-\d\d-\d\d(?:T\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d)?)?',
                                    item.create_date)):
            raise UserError(UNAVAILABLE)
        days[day] = {'size': item.size, 'created': item.create_date}
    return days


def read_day(api, resource, day, expected):
    if inventory(api, resource).get(day) != expected or not expected:
        raise UserError('The selected export changed or expired. Refresh the list of available days.')
    if expected['size'] > MAX_FILE:
        raise UserError(TOO_BIG)
    reply = request('daily export', api.exports(resource).days(day).fetch_with_http_info)
    try:
        url = reply.data.redirect_to
        parsed = urlsplit(url)
        query = parse_qs(parsed.query, max_num_fields=40)
        # Fetch the signed S3 object using a new HTTP session with no API
        # credentials. The redirect URL never leaves the server.
        if (reply.status_code != 307 or not re.fullmatch(
                r'(?:[a-z0-9.-]+\.)?s3(?:[.-][a-z0-9-]+)?\.amazonaws\.com', parsed.netloc)
                or parsed.scheme != 'https' or parsed.fragment or not parsed.path
                or not (query.get('X-Amz-Signature') or query.get('Signature'))):
            raise ValueError()
    except (AttributeError, TypeError, ValueError):
        raise UserError(UNAVAILABLE) from None
    content = voice_download(url, MAX_FILE)
    if len(content) != expected['size'] or not content.startswith(b'\x1f\x8b'):
        raise UserError(UNAVAILABLE)
    return content


def _unique(items):
    values = dict(items)
    if len(values) != len(items):
        raise ValueError()
    return values


def records(blob, resource, account):
    end = time.monotonic() + 30
    expanded = count = 0
    try:
        with gzip.GzipFile(fileobj=io.BytesIO(blob)) as stream:
            while True:
                line = stream.readline(MAX_LINE + 1)
                if not line:
                    break
                expanded += len(line)
                count += 1
                if count > MAX_ROWS or len(line) > MAX_LINE or expanded > MAX_TEXT or time.monotonic() > end:
                    raise UserError(TOO_BIG)
                item = json.loads(line.decode('utf-8'), object_pairs_hook=_unique)
                if not isinstance(item, dict) or item.get('account_sid') != account:
                    raise ValueError()
                participant = resource == 'Participants'
                sid = item.get('call_sid' if participant else 'sid')
                if (not valid_sid(sid, FORMATS[resource])
                        or participant and not valid_sid(item.get('conference_sid'), 'CF')):
                    raise ValueError()
                status = item.get('status') or ''
                if not isinstance(status, str) or not re.fullmatch(r'[A-Za-z0-9_-]{0,40}', status):
                    raise ValueError()
                yield sid, status.lower()
    except (OSError, EOFError, ValueError, RecursionError, zlib.error):
        raise UserError(UNAVAILABLE) from None


def compare(export, content):
    voice = export.resource == 'Calls'
    if not voice and export.resource != 'Messages':
        raise UserError('Compare the Calls or Messages log with the Connect ledger.')
    model, key, account = (('connect.channel', 'sid', 'twilio_account_sid') if voice else
                           ('connect.message', 'message_sid', 'account_sid'))
    observed, duplicate = {}, 0
    for sid, state in records(content, export.resource, export.account_sid):
        if sid in observed:
            duplicate += 1
            if observed[sid] != state:
                observed[sid] = None
        else:
            observed[sid] = state
    counts, examples = Counter(), []
    identifiers = list(observed)
    for start in range(0, len(identifiers), 1000):
        batch = identifiers[start:start + 1000]
        matches = defaultdict(list)
        for row in export.env[model].search_read([(account, '=', export.account_sid), (key, 'in', batch)],
                                                  [key, 'status']):
            matches[row[key]].append(row['status'])
        for sid in batch:
            statuses = matches[sid]
            if not statuses:
                result = 'Missing'
            elif len(statuses) != 1 or observed[sid] is None:
                result = 'Ambiguous'
            elif not observed[sid] or not statuses[0]:
                result = 'Unknown'
            else:
                result = 'Match' if observed[sid] == statuses[0] else 'Different'
            counts[result] += 1
            if result != 'Match' and len(examples) < 20:
                examples.append('%s · %s' % (result, sid))
    summary = ['%s · %s UTC · %d unique SIDs · %d repeated rows' %
               (export.resource, export.file_day, len(observed), duplicate)]
    summary.append(' · '.join('%s %d' % (key, counts[key]) for key in
                              ('Match', 'Different', 'Missing', 'Ambiguous', 'Unknown')))
    if examples:
        summary += ['First differences (up to 20)'] + examples
    return '\n'.join(summary)
