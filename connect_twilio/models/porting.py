"""US port-in reads. Discard letters, contact data, carrier PINs and provider URLs."""

import re
import time
from datetime import datetime, timedelta, timezone

from odoo.exceptions import UserError, ValidationError

from .number_inventory import checked
from .twilio_api import request, revision

PORTS = {'port': 'Port in a US number', 'port_cancel': 'Cancel single-number port',
         'port_remove': 'Cancel one number in a port'}
INVALID = 'Twilio returned unexpected porting data. Verify the account, request and phone number.'
STATUSES = {'pending', 'in_review', 'waiting_for_signature', 'in_progress', 'action_required', 'completed',
            'canceling', 'canceled', 'rejected', 'scheduled', 'submitted', 'not_portable', 'in_process',
            'port_submitted', 'port_pending', 'port_rejected', 'port_approved', 'approved', 'port_date_confirmed',
            'expired'}


def state(value):
    if not isinstance(value, str):
        raise UserError(INVALID)
    name = re.sub('[- ]', '_', value.strip().lower())
    name = {'cancelled': 'canceled', 'cancelling': 'canceling'}.get(name, name)
    if name not in STATUSES:
        raise UserError(INVALID)
    return name


def request_summary(sid, status, count):
    return '%s · %s · %d %s' % (sid, status.replace('_', ' '), count, 'number' if count == 1 else 'numbers')


def error_code(value):
    return 'code %s' % value if value and re.fullmatch('[0-9]{1,8}', str(value)) else ''


def check_number(number):
    if not re.fullmatch(r'\+1[2-9][0-9]{9}', number or ''):
        raise ValidationError('Enter the complete US telephone number in E.164 format.')
    return number


def port_api(inv):
    if not inv.order.env['connect.settings'].get_param('twilio_porting'):
        raise ValidationError('Enable US number porting (Public Beta) in Twilio settings first.')
    return inv.client.numbers.v1


def portability(inv):
    api = port_api(inv)
    row = request('number portability', api.porting_portabilities(check_number(inv.phone)).fetch,
                  target_account_sid=inv.account)
    if (row.phone_number != inv.phone or row.account_sid not in (None, inv.account)
            or type(row.portable) is not bool or type(row.pin_and_account_number_required) is not bool
            or row.number_type not in ('LOCAL', 'MOBILE', 'TOLL-FREE', 'UNKNOWN')
            or row.country != 'US'):
        raise UserError(INVALID)
    allowed = row.portable and not row.account_sid and row.number_type in ('LOCAL', 'MOBILE')
    pin = row.pin_and_account_number_required or row.number_type == 'MOBILE'
    lines = [' · '.join(filter(None, (inv.phone, row.country, row.number_type,
                                       'portable' if allowed else 'unavailable for port-in',
                                       error_code(row.not_portable_reason_code))))]
    if allowed:
        lines.append('Carrier account number and PIN required' if pin else 'Carrier account number required')
    return lines, allowed, pin, row.number_type.lower()


def directory(inv):
    """This API uses Token/Size and meta.next_token without meta.key or a page URL."""
    api = port_api(inv)
    params, seen, found = {'Size': 50}, set(), {}
    deadline = time.monotonic() + 30
    for _ in range(20):
        if time.monotonic() > deadline:
            break
        # The generic SDK Page rejects a payload containing both meta and
        # port_in_requests without meta.key. Use the same version transport.
        page = request('port-in directory', api.fetch, method='GET', uri='/Porting/PortIn/PortInRequests',
                       params=dict(params), headers={'Accept': 'application/json'})
        if (not isinstance(page, dict) or not isinstance(page.get('meta'), dict)
                or not isinstance(page.get('port_in_requests'), list) or len(page['port_in_requests']) > 50):
            raise UserError(INVALID)
        for row in page['port_in_requests']:
            if not isinstance(row, dict) or row.get('account_sid', inv.account) != inv.account:
                raise UserError(INVALID)
            sid = checked(row.get('port_in_request_sid'), 'KW')
            count, done = row.get('phone_numbers_requested'), row.get('phone_numbers_ported')
            if sid in found or type(count) is not int or type(done) is not int or not 0 <= done <= count <= 1000:
                raise UserError(INVALID)
            found[sid] = '%s · %s · %d/%d ported' % (sid, state(row.get('port_in_request_status')), done, count)
        token = page['meta'].get('next_token')
        if token in (None, ''):
            return found
        if not isinstance(token, str) or not token.isprintable() or len(token) > 1024 or token in seen:
            raise UserError(INVALID)
        seen.add(token)
        params['Token'] = token
    raise UserError('Could not inspect the complete port-in directory.')


def transfer(inv, sid):
    api = port_api(inv)
    row = request('port-in request', api.porting_port_ins(checked(sid, 'KW')).fetch)
    if (row.account_sid != inv.account or row.port_in_request_sid != sid
            or not isinstance(row.phone_numbers, list) or not 1 <= len(row.phone_numbers) <= 1000):
        raise UserError(INVALID)
    phones = {}
    seen = set()
    for entry in row.phone_numbers:
        if not isinstance(entry, dict):
            raise UserError(INVALID)
        number = check_number(entry.get('phone_number'))
        pu = checked(entry.get('port_in_phone_number_sid'), 'PU')
        if pu in seen or number in phones:
            raise UserError(INVALID)
        seen.add(pu)
        phones[number] = pu
    return row, phones


def inspect_transfer(inv, sid):
    row, phones = transfer(inv, sid)
    lines = [request_summary(sid, state(row.port_in_request_status), len(phones))]
    for number, pu in list(phones.items())[:100]:
        lines.append('%s · ends in %s' % (pu, number[-4:]))
    if len(phones) > 100:
        lines.append('First 100 shown. Check a specific E.164 number for details.')
    return lines


class PortStatus:
    def __init__(self, inv, sid, expected=None):
        row, phones = transfer(inv, sid)
        pu = phones.get(check_number(inv.phone))
        if not pu or expected and pu != expected:
            raise UserError(INVALID)
        resource = port_api(inv).porting_port_in_phone_number(sid, pu)
        item = request('port-in number', resource.fetch)
        if (item.port_in_request_sid != sid or item.account_sid != inv.account or item.phone_number_sid != pu
                or item.phone_number != inv.phone or item.country != 'US'
                or (item.phone_number_type or '').lower() not in ('local', 'mobile')):
            raise UserError(INVALID)
        self.sid, self.pu, self.row, self.item, self.count = sid, pu, row, item, len(phones)
        self.parent = state(row.port_in_request_status)
        self.status = state(item.port_in_phone_number_status)
        if self.parent == 'expired' and self.status not in ('completed', 'canceled'):
            # The unsigned request has ended, whatever its number still reports.
            self.status = 'expired'
        self.lines = [request_summary(sid, self.parent, len(phones)),
                      ' · '.join(filter(None, (pu, inv.phone, self.status.replace('_', ' '),
                                              error_code(item.rejection_reason_code))))]
        if item.port_date:
            self.lines.append('Carrier port date · ' + item.port_date.isoformat())
        if row.target_port_in_date:
            self.lines.append('Requested date · ' + row.target_port_in_date.isoformat())
        self.signature = revision(inv.account, self.lines, sorted(phones.items()), row.date_created, item.last_updated)

    def cancellation_blockers(self, whole):
        blockers = []
        if whole and self.count != 1:
            blockers.append('Use the individual phone action for a multi-number request.')
        if (self.parent in ('completed', 'canceled', 'canceling', 'expired')
                or self.status in ('completed', 'canceled', 'canceling', 'expired')):
            blockers.append('Transfer is complete, expired or cancellation is already in progress.')
        cutoff = datetime.now(timezone.utc) + timedelta(hours=72)
        when = self.item.port_date
        if when:
            if not when.tzinfo or when <= cutoff:
                blockers.append('The carrier port date is not more than 72 hours away.')
        elif self.row.target_port_in_date and self.row.target_port_in_date <= cutoff.date():
            blockers.append('The requested transfer is too close. Check the carrier deadline in Twilio.')
        return blockers
