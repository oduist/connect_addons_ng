"""Scoped Twilio Bulk Export jobs and the separate daily configuration."""

from datetime import datetime, timedelta, timezone
import re

from odoo.exceptions import UserError, ValidationError

from .bulk_files import iso_day
from .twilio_api import REST_ERRORS, read_pages, request, revision, valid_sid

MISMATCH = 'Twilio returned another job, account scope or date range. No changes were applied.'
INVALID = 'Twilio returned an unrecognized job status. Read the job in Twilio before continuing.'
STATES = ('ErrorDuringRun', 'Submitted', 'Running', 'CompletedEmptyRecords', 'Completed',
          'Failed', 'RunningToBeDeleted', 'DeletedByUserRequest')
OPEN = ('Submitted', 'Running', 'ErrorDuringRun')


def today():
    return datetime.now(timezone.utc).date()


def last_day():
    return today() - timedelta(days=2)


def dates(record):
    if not record.start or not record.end or record.start > record.end:
        raise ValidationError('Select an inclusive UTC date range.')
    if record.end > last_day():
        raise ValidationError('The last custom export day must be at least two UTC days ago.')
    length = (record.end - record.start).days + 1
    if length > 366:
        raise ValidationError('Select at most 366 days. The daily quota is shared with other accounts in the family.')
    return length


def _details(record, details):
    counts, seen = {}, set()
    if details is None:
        details = []
    if not isinstance(details, list):
        raise UserError(INVALID)
    for entry in details:
        if not isinstance(entry, dict):
            raise UserError(INVALID)
        key = str(entry.get('status') or '').replace('_', '').lower()
        status = next((name for name in STATES if name.lower() == key), None)
        days = entry.get('days')
        count = entry.get('count')
        if (not status or type(count) is not int or count < 0
                or days is not None and (not isinstance(days, list) or len(days) != count)):
            raise UserError(INVALID)
        for day in days or []:
            if not record.start <= iso_day(day) <= record.end or day in seen:
                raise UserError(INVALID)
            seen.add(day)
        if count:
            counts[status] = counts.get(status, 0) + count
    length = (record.end - record.start).days + 1
    if sum(counts.values()) > length:
        raise UserError(INVALID)
    if not counts or sum(counts.values()) < length:
        state = 'pending'
    elif any(key in counts for key in ('RunningToBeDeleted', 'DeletedByUserRequest')):
        state = 'canceling' if 'RunningToBeDeleted' in counts else 'canceled'
    elif any(key in counts for key in OPEN):
        state = 'active'
    elif 'Failed' in counts:
        state = 'failed'
    else:
        state = 'complete'
    text = ' · '.join('%s %d' % (key, counts[key]) for key in STATES if key in counts)
    return state, text or 'Per-day status unavailable'


def job_values(record, row, expected=None):
    if (not valid_sid(row.job_sid, 'JS') or expected and row.job_sid != expected
            or row.resource_type != record.resource or row.friendly_name != record.reference
            or row.start_day != str(record.start) or row.end_day != str(record.end)
            or row.webhook_url or row.email):
        raise UserError(MISMATCH)
    state, summary = _details(record, row.details)
    position = str(row.job_queue_position or '')
    estimate = row.estimated_completion_time
    return dict(job_sid=row.job_sid, state=state, summary=summary,
                position=position if re.fullmatch(r'[0-9]{1,9}', position) else False,
                estimate=estimate if isinstance(estimate, str) and re.fullmatch(
                    r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d)?', estimate) else False)


def discover(record, api):
    jobs = read_pages(api.exports(record.resource).export_custom_jobs, 'custom export jobs')
    candidates = [job for job in jobs if job.friendly_name == record.reference]
    if len(candidates) > 1:
        raise UserError('Several jobs have the same reference. Check Twilio before continuing.')
    if not candidates:
        return None
    return job_values(record, candidates[0], record.job_sid)


def fetch(record, api, sid, *, missing=False):
    if not valid_sid(sid, 'JS'):
        raise ValidationError('No valid export job is linked to this request.')
    row = request('export status', api.exports.jobs(sid).fetch, allow_missing=missing)
    return job_values(record, row, sid) if row is not None else None


def configuration(record, row):
    if row.resource_type != record.resource or type(row.enabled) is not bool:
        raise UserError(MISMATCH)
    return dict(daily='on' if row.enabled else 'off', external=bool(row.webhook_url))


def read_config(record, api):
    return configuration(record, request('daily export settings', api.export_configuration(record.resource).fetch))


def plan(record, api):
    text = ['Account %s · %s' % (record.account_sid, record.resource)]
    op = record.operation
    if op == 'submit':
        length = dates(record)
        if record.job_sid or record.state != 'draft' or discover(record, api):
            raise UserError('Read the existing job before requesting another export.')
        record._check_overlap()
        text += ['Request %s through %s UTC · %d days' % (record.start, record.end, length),
                 'One account-wide file per day. Twilio may notify account owners and administrators.',
                 'No external email or callback requested. Reference %s' % record.reference]
    elif op == 'cancel':
        job = fetch(record, api, record.job_sid)
        if job['state'] != 'active' or record.state == 'canceling':
            raise UserError('Only a confirmed, unfinished export can be canceled.')
        text += ['Cancel %s · %s through %s UTC' % (record.job_sid, record.start, record.end),
                 job['summary'], 'Generated files and original calls or messages are unaffected.']
    else:
        current = read_config(record, api)
        if current['external']:
            raise UserError('An external callback is configured. Manage daily exports in Twilio Console.')
        desired = 'on' if op == 'enable' else 'off'
        if current['daily'] == desired:
            raise UserError('The daily export already uses this setting.')
        text += ['Daily exports · %s → %s' % (current['daily'], desired),
                 'Applies to the entire account for this resource. No email or webhook is added.']
    return dict(preview='\n'.join(text), digest=revision(record.id, op, text))


def apply(record, api):
    if record.operation == 'submit':
        rejected = []

        def create(**body):
            try:
                return api.exports(record.resource).export_custom_jobs.create(**body)
            except REST_ERRORS as exc:
                # A definite rejection created no job. A timeout or server
                # error stays unconfirmed and keeps the range reserved.
                if 400 <= (exc.status or 0) < 500 and exc.status != 408:
                    rejected.append(str(exc.code or exc.status))
                    return None
                raise

        row = request('custom export', create, start_day=str(record.start), end_day=str(record.end),
                      friendly_name=record.reference)
        return {'rejected': rejected[0]} if rejected else job_values(record, row)
    if record.operation == 'cancel':
        if request('cancel export', api.exports.jobs(record.job_sid).delete) is not True:
            raise UserError(INVALID)
        return dict(state='canceling', summary='Cancellation accepted', position=False, estimate=False)
    enabled = record.operation == 'enable'
    result = configuration(record, request('daily export update',
                                          api.export_configuration(record.resource).update, enabled=enabled))
    if result['external'] or (result['daily'] == 'on') != enabled:
        raise UserError(MISMATCH)
    return result
