"""Compare account usage with normalized ledger observations. Never mutate charges."""

from datetime import datetime, timedelta
from decimal import Decimal, localcontext
import re

from .twilio_api import valid_sid
from .usage_records import total
from .whatsapp import is_phone

LIMIT = 25000
AMOUNT = r'[+-]?[0-9]{1,14}(?:\.[0-9]{1,14})?'


def _phone(leg):
    if leg.call_type != 'phone' or not valid_sid(leg.sid, 'CA'):
        return False
    if leg.technical_direction == 'inbound':
        return is_phone(leg.caller) and is_phone(leg.to or leg.called)
    return leg.technical_direction in ('outbound-api', 'outbound-dial') and is_phone(leg.to or leg.called)


def _cost(rec, voice):
    if voice:
        if rec.twilio_charge_state == 'free':
            return Decimal(0), ''
        if (rec.twilio_charge_state == 'priced' and re.fullmatch(AMOUNT, rec.twilio_charge_amount or '')
                and re.fullmatch('[A-Z]{3}', rec.twilio_charge_unit or '')):
            return Decimal(rec.twilio_charge_amount), rec.twilio_charge_unit
    else:
        match = re.fullmatch('(' + AMOUNT + r') ([A-Z]{3})', rec.twilio_reported_price or '')
        if match:
            return Decimal(match[1]), match[2]
    return None, ''


def observations(report, category, start, end):
    voice = category == 'calls'
    stamp = 'twilio_started_at' if voice else 'twilio_sent_at'
    model = 'connect.channel' if voice else 'connect.message'
    account = 'twilio_account_sid' if voice else 'account_sid'
    first, last = datetime.fromisoformat(start), datetime.fromisoformat(end) + timedelta(days=1)
    domain = [(account, '=', report.account_sid), '|',
              '&', (stamp, '>=', first), (stamp, '<', last),
              '&', (stamp, '=', False), '&', ('create_date', '>=', first), ('create_date', '<', last)]
    if not voice:
        domain += [('message_sid', '!=', False), ('message_type', 'in', ('sms', 'mms', 'RCS'))]
    records = report.env[model].search(domain, order='id', limit=LIMIT + 1)
    if len(records) > LIMIT:
        return None
    data = {}
    duplicates = estimated = 0
    for rec in records:
        if voice:
            if not _phone(rec):
                continue
            sid = rec.sid
        else:
            if ((rec.twilio_delivery_channel or rec.message_type) != category
                    or not valid_sid(rec.message_sid, '(?:SM|MM)')):
                continue
            sid = rec.message_sid
        value = _cost(rec, voice)
        if sid in data:
            duplicates += 1
            if data[sid] != value:
                data[sid] = (None, '')
            continue
        data[sid] = value
        estimated += int(not rec[stamp])
    return data, duplicates, estimated


def compare(report, category, rows, contiguous):
    if report.include_subaccounts:
        return 'Ledger comparison is available for the selected account only.'
    if category not in ('calls', 'sms', 'mms'):
        return 'Select phone calls, SMS or MMS for a ledger comparison.'
    if not rows or not contiguous:
        return 'No continuous Twilio period to compare. Try a shorter date range.'
    price, currency = total(rows)
    if price is None:
        return 'Cannot compare missing prices or multiple currencies.'
    first, last = rows[0]['start_date'], rows[-1]['end_date']
    found = observations(report, category, first, last)
    if found is None:
        return 'More than 25,000 ledger rows. Select a shorter period to compare.'
    charges, duplicates, estimated = found
    lines = ['%s – %s UTC · %d unique SIDs · %d duplicates · %d estimated times' % (
        first, last, len(charges), duplicates, estimated)]
    missing = sum(value is None for value, _unit in charges.values())
    if any(unit and unit != currency for _, unit in charges.values()):
        lines.append('Ledger and usage currencies differ. No difference calculated.')
    elif missing:
        lines.append('%d missing or conflicting charges. Fetch those prices before comparing.' % missing)
    else:
        with localcontext() as ctx:
            ctx.prec = 48
            # The ledger keeps signed provider debits. Usage Records report costs.
            local = -sum((value for value, _unit in charges.values()), Decimal('0'))
            lines.append('Ledger %s %s · Twilio less ledger %s %s' % (
                format(local.copy_abs() if local.is_zero() else local, 'f'), currency, format(price - local, 'f'), currency))
    lines += ['Diagnostic only. Check untracked traffic, fees, reporting lag and UTC boundaries.',
              'Review call legs in Twilio call history.' if category == 'calls' else
              'Review SMS fallback, attempts and segments in Twilio message history.']
    return '\n'.join(lines)
