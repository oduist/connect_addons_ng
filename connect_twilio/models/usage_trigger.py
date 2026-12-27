"""A reviewed UsageTrigger and its latest authenticated firing."""

from datetime import datetime, timezone
from decimal import Decimal
from email.utils import parsedate_to_datetime

from odoo.exceptions import UserError, ValidationError
from twilio.base.exceptions import TwilioRestException

from .catalog import check_rows
from .twilio_api import callback_url, read_pages, request, revision, valid_sid, verified_callbacks
from .usage_records import category_code, scalar

RECUR = [('daily', 'Daily'), ('monthly', 'Monthly'), ('yearly', 'Yearly'), ('alltime', 'Once')]
MEASURES = [('price', 'Price'), ('usage', 'Usage'), ('count', 'Count')]
OPS = {'create': 'Create threshold', 'update': 'Update label and callback', 'delete': 'Remove threshold'}
MISMATCH = 'Check the account and original usage threshold in Twilio.'


def threshold(value):
    text = scalar(value)
    if not text or Decimal(text) <= 0:
        raise ValidationError('Use a positive absolute threshold, without a currency sign or offset.')
    return text


def settings(record):
    value = threshold(record.trigger_value)
    category = record._category()
    if not category or record.include_subaccounts:
        raise ValidationError('Select one usage category without report subaccounts.')
    if category == 'totalprice' and record.trigger_by != 'price':
        raise ValidationError('Use a price threshold for totalprice.')
    if record.trigger_by == 'count' and not Decimal(value) == int(Decimal(value)):
        raise ValidationError('Use a whole number for an event count.')
    return {'usage_category': category, 'recurring': record.trigger_recurring,
            'trigger_by': record.trigger_by, 'trigger_value': value}


def matching(record, row):
    expected = settings(record)
    return (row.usage_category == expected['usage_category'] and (row.recurring or 'alltime') == expected['recurring']
            and row.trigger_by == expected['trigger_by']
            and Decimal(threshold(row.trigger_value)) == Decimal(expected['trigger_value']))


def label(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 64 or not value.isprintable():
        raise ValidationError('Use a threshold name with up to 64 printable characters.')
    return value.strip()


def directory(record, resource):
    query = {'recurring': record.trigger_recurring, 'trigger_by': record.trigger_by}
    category = record._category()
    if category:
        query['usage_category'] = category
    rows = read_pages(resource, 'usage thresholds', **query)
    return '\n'.join('%s · %s · %s · %s' % (r.sid, category_code(r.usage_category), r.trigger_by, scalar(r.trigger_value))
                     for r in check_rows(rows, 'UT', record.account_sid, 'threshold')) or 'No thresholds found.'


def destination(record):
    return callback_url(record.env, 'usage', edge=False)


def fetch(record, resource, sid, *, missing=False):
    if not valid_sid(sid, 'UT'):
        raise ValidationError('Enter the exact UT SID.')
    row = request('usage threshold', resource(sid).fetch, allow_missing=missing)
    if row is not None and (row.account_sid != record.account_sid or row.sid != sid or not matching(record, row)
                            or row.callback_url != destination(record) or row.callback_method != 'POST'):
        raise UserError(MISMATCH)
    return row


class TriggerPlan:
    def __init__(self, record, resource):
        self.resource, self.record, self.sid = resource, record, record.trigger_sid
        self.op = record.trigger_op
        if (record.trigger_uncertain or record.trigger_lookup or self.op not in OPS
                or bool(self.sid) != (self.op != 'create')):
            raise ValidationError('Check the existing threshold or choose an action for this report.')
        verified_callbacks(record.env)
        info = settings(record)
        previous = None
        if self.sid:
            row = fetch(record, resource, self.sid)
            previous = label(row.friendly_name)
            if previous != record.trigger_remote_name:
                raise UserError('This threshold changed. Load the original again.')
        self.body = {}
        if self.op != 'delete':
            self.body.update(callback_method='POST', callback_url=destination(record),
                             friendly_name=label(record.trigger_name))
            if self.op == 'create':
                self.body.update(info)
            elif previous == self.body['friendly_name']:
                raise ValidationError('Enter a different threshold name.')
        self.preview = '\n'.join([
            '%s · %s · %s' % (record.account_sid, OPS[self.op], self.sid or 'new'),
            '%s · %s · %s · %s' % (info['usage_category'], info['recurring'], info['trigger_by'], info['trigger_value']),
            '%s → %s' % (previous or '—', self.body.get('friendly_name') or '—'),
            'POST ' + destination(record),
            'Twilio evaluates this threshold independently of report dates. This does not stop calls or messages.',
        ])
        self.digest = revision(record.id, self.preview, info, self.body, self.op, self.sid)

    def submit(self):
        if self.op == 'delete':
            if not request('removing usage threshold', self.resource(self.sid).delete):
                raise UserError('Twilio did not confirm threshold removal.')
            return {'sid': self.sid}
        rejected = []

        def publish(**body):
            if self.op != 'create':
                return self.resource(self.sid).update(**body)
            try:
                return self.resource.create(**body)
            except TwilioRestException as exc:
                # A definite rejection created nothing, so there is no UT SID
                # to recover. A timeout or server error stays unconfirmed.
                if 400 <= (exc.status or 0) < 500 and exc.status != 408:
                    rejected.append(str(exc.code or exc.status))
                    return None
                raise

        row = request('publishing usage threshold', publish, **self.body)
        if rejected:
            return {'sid': False, 'rejected': rejected[0]}
        if (not valid_sid(row.sid, 'UT') or self.sid and self.sid != row.sid
                or row.account_sid != self.record.account_sid):
            raise UserError(MISMATCH)
        return {'sid': row.sid}


def fired_at(text):
    if not isinstance(text, str) or len(text) > 64:
        return None
    # Python 3.10 and older do not read a trailing Z in an ISO timestamp.
    for parse, value in ((parsedate_to_datetime, text),
                         (datetime.fromisoformat, text.replace('Z', '+00:00'))):
        try:
            stamp = parse(value)
            if stamp.tzinfo:
                return stamp.astimezone(timezone.utc).replace(tzinfo=None, microsecond=0)
        except (ValueError, TypeError, OverflowError, IndexError):
            continue
    return None


def accept_event(report, data):
    """Update a single authenticated alert, with no ledger writes or network calls."""
    token = data.get('IdempotencyToken')
    fired = fired_at(data.get('DateFired'))
    if (not isinstance(token, str) or not token.isprintable() or not 1 <= len(token) <= 255 or not fired
            or data.get('UsageCategory') != report._category() or data.get('TriggerBy') != report.trigger_by
            or (data.get('Recurring') or 'alltime') != report.trigger_recurring):
        return False
    try:
        current = scalar(data.get('CurrentValue'))
        wanted = threshold(data.get('TriggerValue'))
        if current is None or Decimal(wanted) != Decimal(report.trigger_value):
            return False
    except UserError:
        return False
    fingerprint = revision(token)
    if (report.trigger_last_token != fingerprint
            and (not report.trigger_fired or report.trigger_fired < fired)):
        report._save({'trigger_last_token': fingerprint, 'trigger_fired': fired, 'trigger_observed': current})
    return True
