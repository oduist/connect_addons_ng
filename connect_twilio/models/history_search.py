"""Bounded read-only Twilio history searches for the admin recovery tools."""

import json

from odoo import api, fields, models
from odoo.exceptions import UserError, ValidationError

from .message_api import checked_message, utc_naive
from .twilio_api import account_sid, request, require_admin, sms_client, valid_sid

ADMIN = 'connect.group_admin'
PAGE_SIZE = 50
CALL_FILTERS = (
    'twilio_call_search_from', 'twilio_call_search_to', 'twilio_call_search_parent',
    'twilio_call_search_status', 'twilio_call_start_since', 'twilio_call_start_until',
    'twilio_call_end_since', 'twilio_call_end_until',
)
MESSAGE_FILTERS = (
    'twilio_search_from', 'twilio_search_to', 'twilio_search_day',
    'twilio_search_since', 'twilio_search_until',
)


def dates(name, lower, upper, day=None):
    """Use UTC dates. Passing a date object makes the SDK add a time of midnight."""
    if day and (lower or upper):
        raise ValidationError('Use a single day or a date range.')
    if lower and upper and lower > upper:
        raise ValidationError('Enter dates in chronological order.')
    if day or lower and lower == upper:
        return {name: (day or lower).isoformat()}
    bounds = {}
    if lower:
        bounds[name + '_after'] = lower.isoformat()
    if upper:
        # Twilio reads a bare date here as its midnight, which drops the last day.
        bounds[name + '_before'] = upper.isoformat() + 'T23:59:59Z'
    return bounds


def addresses(origin, destination):
    return {key: value.strip() for key, value in (('from_', origin), ('to', destination))
            if value and value.strip()}


def first_page(fetch, options, describe):
    # A history lookup is a preview, not a bulk import. Never follow a next-page link.
    page = fetch(page_size=PAGE_SIZE, **options)
    lines = []
    seen = set()
    for row in page:
        if len(lines) >= PAGE_SIZE or not row.sid or row.sid in seen:
            raise UserError('Twilio returned an unexpected history page.')
        lines.append(describe(row))
        seen.add(row.sid)
    return json.dumps({'rows': lines, 'more': bool(page.next_page_url)})


def preview(row, when, parent=None):
    return {'sid': row.sid, 'time': fields.Datetime.to_string(utc_naive(when)) if when else '',
            'direction': row.direction or '', 'status': row.status or '', 'parent': parent or ''}


class HistorySearch(models.Model):
    _inherit = 'connect.settings'

    twilio_search_day = fields.Date('Sent on (UTC)', groups=ADMIN, copy=False)
    twilio_search_since = fields.Date('Sent from (UTC)', groups=ADMIN, copy=False)
    twilio_search_until = fields.Date('Sent through (UTC)', groups=ADMIN, copy=False)
    twilio_search_from = fields.Char('From address', groups=ADMIN, copy=False)
    twilio_search_to = fields.Char('To address', groups=ADMIN, copy=False)
    twilio_search_result = fields.Text('Twilio message search', readonly=True, copy=False, groups=ADMIN)

    twilio_call_search_from = fields.Char('Caller address', groups=ADMIN, copy=False)
    twilio_call_search_to = fields.Char('Called address', groups=ADMIN, copy=False)
    twilio_call_search_parent = fields.Char('Parent Call SID', groups=ADMIN, copy=False)
    twilio_call_search_status = fields.Selection([
        ('queued', 'Queued'), ('ringing', 'Ringing'), ('in-progress', 'In progress'),
        ('completed', 'Completed'), ('busy', 'Busy'), ('failed', 'Failed'),
        ('no-answer', 'No answer'), ('canceled', 'Canceled'),
    ], 'Call status', groups=ADMIN, copy=False)
    twilio_call_start_since = fields.Date('Started from (UTC)', groups=ADMIN, copy=False)
    twilio_call_start_until = fields.Date('Started through (UTC)', groups=ADMIN, copy=False)
    twilio_call_end_since = fields.Date('Ended from (UTC)', groups=ADMIN, copy=False)
    twilio_call_end_until = fields.Date('Ended through (UTC)', groups=ADMIN, copy=False)
    twilio_call_search_result = fields.Text('Twilio call search', readonly=True, groups=ADMIN, copy=False)

    @api.onchange(*CALL_FILTERS)
    def _onchange_twilio_call_filters(self):
        self.twilio_call_search_result = False

    @api.onchange(*MESSAGE_FILTERS)
    def _onchange_twilio_message_filters(self):
        self.twilio_search_result = False

    @api.model
    def _twilio_empty_history_filters(self):
        return dict.fromkeys(CALL_FILTERS + MESSAGE_FILTERS + (
            'twilio_recover_message_sid', 'twilio_recover_sid',
            'twilio_call_search_result', 'twilio_search_result'), False)

    def write(self, vals):
        if set(vals).intersection(CALL_FILTERS):
            vals = dict(vals, twilio_call_search_result=False)
        if set(vals).intersection(MESSAGE_FILTERS):
            vals = dict(vals, twilio_search_result=False)
        return super().write(vals)

    def _twilio_recovery_sid(self, name):
        self.ensure_one()
        require_admin(self)
        # Another admin may have saved the shared settings after the form was opened.
        selected = self.env.context.get('twilio_recovery')
        if selected is not None and selected != [self.account_sid, self.twilio_region, self[name]]:
            raise UserError('The selected Twilio account, region or SID changed. Reload and select the record again.')
        return (self[name] or '').strip()

    def action_twilio_search_messages(self):
        self.ensure_one()
        require_admin(self)
        options = addresses(self.twilio_search_from, self.twilio_search_to)
        options.update(dates('date_sent', self.twilio_search_since, self.twilio_search_until, self.twilio_search_day))
        if not options:
            raise ValidationError('Enter a UTC date, sender or recipient.')
        account = account_sid(self.env)

        def describe(row):
            checked_message(row, account)
            return preview(row, row.date_sent)

        self.twilio_search_result = request(
            'message search', first_page, fetch=sms_client(self).messages.page,
            options=options, describe=describe)
        return True

    def action_twilio_search_calls(self):
        self.ensure_one()
        require_admin(self)
        options = addresses(self.twilio_call_search_from, self.twilio_call_search_to)
        options.update(dates('start_time', self.twilio_call_start_since, self.twilio_call_start_until))
        options.update(dates('end_time', self.twilio_call_end_since, self.twilio_call_end_until))
        if self.twilio_call_start_since and self.twilio_call_end_until \
                and self.twilio_call_start_since > self.twilio_call_end_until:
            raise ValidationError('A call cannot end before it starts.')
        parent = (self.twilio_call_search_parent or '').strip()
        if parent:
            if not valid_sid(parent, 'CA'):
                raise ValidationError('Enter a valid parent Call SID beginning with CA.')
            options['parent_call_sid'] = parent
        if self.twilio_call_search_status:
            options['status'] = self.twilio_call_search_status
        if not options:
            raise ValidationError('Enter a date, address, parent Call SID or call status.')
        channels = self.env['connect.channel']

        def describe(row):
            channels._twilio_validate_snapshot(row, row.sid)
            if (row.parent_call_sid and not valid_sid(row.parent_call_sid, 'CA')
                    or parent and row.parent_call_sid != parent):
                raise UserError('Twilio returned an unexpected parent call.')
            return preview(row, row.start_time, row.parent_call_sid)

        self.twilio_call_search_result = request(
            'call search', first_page, fetch=self.get_client().calls.page,
            options=options, describe=describe)
        return True
