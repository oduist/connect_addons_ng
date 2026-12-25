"""Odoo series differences at ORM boundaries."""
import base64

from odoo import release

if release.version_info[0] >= 20:
    from odoo.tools.binary import BinaryBytes


def binary_value(data):
    """Wrap raw bytes for a Binary field without changing transport encoding."""
    if release.version_info[0] >= 20:
        return BinaryBytes(data)
    return base64.b64encode(data)


def binary_content(value, *, validate=False):
    """Read raw bytes from a Binary field."""
    if release.version_info[0] >= 20:
        return value.content
    return base64.b64decode(value, validate=validate)


def binary_base64(value):
    """Encode a Binary field once for a JSON payload."""
    if not value:
        return ''
    if release.version_info[0] >= 20:
        return value.to_base64()
    return value.decode('ascii')


def invalidate_read_access(env, *models):
    """Clear Odoo 20's per-user read decisions in every context of this transaction."""
    if release.version_info[0] >= 20:
        for model in models:
            env.transaction.invalidate_access_cache(model)


# Odoo 15 has no native JSON field. Use the same JSONB representation as
# newer series, including isolated copies of values read from the cache.
import copy
import json

from psycopg2.extras import Json as PgJson

from odoo import fields
from odoo.exceptions import AccessError
from odoo.http import Response
from odoo.tools import date_utils


class Json(fields.Field):
    type = 'json'
    column_type = ('jsonb', 'jsonb')

    def convert_to_cache(self, value, record, validate=True):
        if not value:
            return None
        return json.loads(json.dumps(value, default=date_utils.json_default))

    def convert_to_column(self, value, record, values=None, validate=True):
        if validate:
            value = self.convert_to_cache(value, record)
        return None if value is None else PgJson(value)

    def convert_to_record(self, value, record):
        return False if value is None else copy.deepcopy(value)

    def convert_to_export(self, value, record):
        return json.dumps(value) if value else ''


def json_response(data, headers=None, cookies=None, status=200):
    response = Response(json.dumps(data, default=date_utils.json_default), status=status,
                        headers=headers, content_type='application/json')
    for key, value in (cookies or {}).items():
        response.set_cookie(key, value)
    return response


def check_access(records, operation):
    records.check_access_rights(operation)
    if records:
        records.check_access_rule(operation)


def has_access(records, operation):
    try:
        check_access(records, operation)
    except AccessError:
        return False
    return True


def filtered_access(records, operation):
    if not records.check_access_rights(operation, raise_exception=False):
        return records.browse()
    return records._filter_access_rules(operation)


def search_count(records, domain, limit=None):
    return len(records.search(domain, limit=limit))


def invalidate_recordset(records, fnames=None, flush=True):
    if flush:
        records.flush(fnames, records)
    records.invalidate_cache(fnames, records.ids)


def read_group(records, domain, groupby, aggregates=(), limit=None):
    """Return relational keys and named aggregates using 15.0 read_group."""
    specs = []
    keys = []
    for i, aggregate in enumerate(aggregates):
        if aggregate == '__count':
            keys.append('__count')
        else:
            field, op = aggregate.split(':')
            keys.append('metric_%s' % i)
            specs.append('%s:%s(%s)' % (keys[-1], op, field))
    names = [item.split(':')[0] for item in groupby]
    result = []
    for row in records.read_group(domain, names + specs, groupby, limit=limit, lazy=False):
        values = []
        for key, name in zip(groupby, names):
            value = row[key]
            field = records._fields[name]
            if field.type == 'many2one':
                value = records.env[field.comodel_name].browse(value[0] if value else [])
            elif value and key.endswith(':day'):
                start = fields.Datetime.to_datetime(row['__range'][name]['from'])
                value = fields.Datetime.context_timestamp(records, start).date()
            values.append(value)
        result.append(tuple(values + [row[key] for key in keys]))
    return result


def phone_number(record, number, country=None):
    """Use the 15.0 SMS validator for documents without partner._phone_format."""
    from odoo.addons.phone_validation.tools.phone_validation import phone_sanitize_numbers_w_record
    return phone_sanitize_numbers_w_record([number], record, country=country)[number]['sanitized']


def oldest_unchecked(records, domain, timestamp, order, limit):
    """Odoo 15 rejects NULLS FIRST. Process untouched rows before the oldest checks."""
    pending = records.search(domain + [(timestamp, '=', False)], order=order, limit=limit)
    if limit and len(pending) >= limit:
        return pending
    return pending | records.search(
        domain + [(timestamp, '!=', False)], order=timestamp + ', ' + order,
        limit=limit - len(pending) if limit else None)
