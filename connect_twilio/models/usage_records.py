"""Validate and summarize disjoint Usage Record slices without adding category subtotals."""

import csv
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, localcontext
from io import StringIO
import re

from odoo.exceptions import UserError, ValidationError

from .twilio_api import read_pages

PERIODS = {
    'range': 'Selected dates', 'daily': 'Daily', 'monthly': 'Monthly', 'yearly': 'Yearly',
    'today': 'Today', 'yesterday': 'Yesterday', 'this_month': 'This month', 'last_month': 'Last month',
    'all_time': 'All time',
}
RANGES = ('range', 'daily', 'monthly', 'yearly')
CATEGORIES = [
    ('totalprice', 'Total price'), ('calls', 'Phone calls'), ('sms', 'SMS'), ('mms', 'MMS'),
    ('phonenumbers', 'Phone numbers'), ('other', 'Specific usage code'), ('all', 'All categories'),
]
COLUMNS = ('start_date', 'end_date', 'category', 'count', 'count_unit', 'usage', 'usage_unit',
           'price', 'price_unit', 'as_of')
INVALID = 'Twilio returned invalid or inconsistent Usage Records. Check the report scope.'


def category_code(value):
    if not isinstance(value, str) or not re.fullmatch('[a-z0-9][a-z0-9._-]{0,99}', value):
        raise ValidationError('Use the exact Twilio usage code in lowercase.')
    return value


def scalar(value):
    if value is None or value == '':
        return None
    if isinstance(value, Decimal) and value.is_finite() and -18 <= value.as_tuple().exponent <= 18:
        value = format(value, 'f')
    if not re.fullmatch(r'-?[0-9]{1,18}(?:\.[0-9]{1,18})?', str(value)):
        raise UserError(INVALID)
    return str(value)


def unit(value):
    if value is None or value == '':
        return ''
    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9][a-zA-Z0-9 _.()/+-]{0,79}', value):
        raise UserError(INVALID)
    return value


def utc(value):
    if not value:
        return ''
    try:
        stamp = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if not stamp.tzinfo:
            raise ValueError()
        return stamp.astimezone(timezone.utc).strftime('%Y-%m-%d %H:%M:%S')
    except (ValueError, AttributeError, TypeError, OverflowError):
        raise UserError(INVALID) from None


def normalize(row, account, category, start, end):
    first, last = row.start_date, row.end_date
    if (row.account_sid != account or category and row.category != category
            or type(first) is not date or type(last) is not date or first > last
            or start and (first < start or last > end)):
        raise UserError(INVALID)
    price, currency = scalar(row.price), unit(row.price_unit).upper()
    if (currency or price is not None) and not re.fullmatch('[A-Z]{3}', currency):
        raise UserError(INVALID)
    return dict(start_date=first.isoformat(), end_date=last.isoformat(), category=category_code(row.category),
                count=scalar(row.count), count_unit=unit(row.count_unit), usage=scalar(row.usage),
                usage_unit=unit(row.usage_unit), price=price, price_unit=currency, as_of=utc(row.as_of))


def collect(report, client):
    category = report._category()
    if client.account_sid != report.account_sid or report.period not in PERIODS:
        raise ValidationError('Check the usage account and period.')
    query = {'include_subaccounts': report.include_subaccounts}
    if category:
        query['category'] = category
    start = end = None
    if report.period in RANGES:
        start, end = report.start, report.end
        if not start or not end or start > end or end > datetime.now(timezone.utc).date():
            raise ValidationError('Enter an ordered date range ending no later than today in UTC.')
        query.update(start_date=start, end_date=end)
    records = client.usage.records
    resource = records if report.period == 'range' else getattr(records, report.period)
    rows = read_pages(resource, 'usage records', page_size=500, max_items=10000, **query)
    data = [normalize(row, report.account_sid, category, start, end) for row in rows]
    data.sort(key=lambda row: (row['category'], row['start_date'], row['end_date']))
    last = {}
    contiguous = True
    for row in data:
        key = row['category']
        first = date.fromisoformat(row['start_date'])
        if key in last:
            if first <= last[key]:
                raise UserError('Usage periods overlap or repeat. Refine the report and refresh.')
            contiguous &= first - last[key] == timedelta(days=1)
        last[key] = date.fromisoformat(row['end_date'])
    return data, contiguous


def total(rows):
    if (not rows or len({r['category'] for r in rows}) != 1
            or any(r['price'] is None for r in rows) or len({r['price_unit'] for r in rows}) != 1):
        return None, ''
    with localcontext() as ctx:
        ctx.prec = 48
        amount = sum(Decimal(r['price']) for r in rows)
    return amount, rows[0]['price_unit']


def summary(data, category):
    if not data:
        return 'Twilio returned no rows. No amount has been inferred.'
    rows = data if category else [r for r in data if r['category'] == 'totalprice']
    amount, currency = total(rows)
    lines = []
    if amount is not None:
        lines.append('%s · %s %s' % (category or 'totalprice', format(amount, 'f'), currency))
    else:
        lines.append('No single price. Check for missing amounts, multiple currencies or absent totalprice.')
    if not category:
        lines.append('Category rows may overlap. Only totalprice contributes to the account amount.')
    lines.append('%d rows · first 40 shown · all rows available in CSV' % len(data))
    for row in data[:40]:
        values = [row['start_date'] + ' – ' + row['end_date'], row['category']]
        for key in ('count', 'usage', 'price'):
            number = row[key] if row[key] is not None else 'unknown'
            values.append(('%s %s %s' % (key, number, row[key + '_unit'])).rstrip())
        lines.append(' · '.join(values))
    return '\n'.join(lines)


def csv_text(report, rows):
    out = StringIO(newline='')
    writer = csv.writer(out)
    writer.writerow(['account_sid', 'include_subaccounts', 'period', *COLUMNS])
    for row in rows:
        writer.writerow([report.account_sid, report.include_subaccounts, report.period, *[row[k] for k in COLUMNS]])
    return out.getvalue()
