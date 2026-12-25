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


def check_access(records, operation):
    """Check the model ACL and record rules, under the original user."""
    records.check_access_rights(operation)
    if records:
        records.check_access_rule(operation)


def has_access(records, operation):
    from odoo.exceptions import AccessError
    try:
        check_access(records, operation)
    except AccessError:
        return False
    return True


def filtered_access(records, operation):
    if not records.check_access_rights(operation, raise_exception=False):
        return records.browse()
    return records._filter_access_rules(operation)


def group_rows(records, domain, groupby, aggregates=(), limit=None):
    """Expose native 16.0 read_group results as tuples for Connect reports."""
    from odoo import fields

    columns = [key.split(':')[0] for key in groupby]
    keys = []
    for i, spec in enumerate(aggregates):
        if spec == '__count':
            keys.append(spec)
        else:
            field, operator = spec.split(':')
            alias = 'aggregate_%d' % i
            columns.append('%s:%s(%s)' % (alias, operator, field))
            keys.append(alias)
    rows = records.read_group(domain, columns, groupby, limit=limit, lazy=False)
    result = []
    for row in rows:
        values = []
        for key in groupby:
            field = records._fields[key.split(':')[0]]
            value = row[key]
            if field.type == 'many2one':
                value = records.env[field.comodel_name].browse(value and value[0])
            elif value and key.endswith(':day'):
                start = fields.Datetime.to_datetime(row['__range'][key]['from'])
                value = fields.Datetime.context_timestamp(records, start).date()
            values.append(value)
        result.append(tuple(values + [row[key] for key in keys]))
    return result


def sanitized_phone(record, number, country=False):
    """Use the SMS sanitizer from 16.0 even for documents without _phone_format."""
    from odoo.addons.phone_validation.tools import phone_validation

    if record and record._name == 'crm.lead' and not country:
        country = record.country_id or record.partner_id.country_id or record.company_id.country_id
    return phone_validation.phone_sanitize_numbers_w_record(
        [number], record, country=country)[number]['sanitized']


def oldest_unchecked_first(records, domain, field, tie_breaker, limit):
    """Odoo 16 rejects NULLS FIRST in ORM ordering. Fill one bounded batch."""
    unchecked = records.search(domain + [(field, '=', False)], limit=limit, order=tie_breaker)
    if limit and len(unchecked) >= limit:
        return unchecked
    checked = records.search(
        domain + [(field, '!=', False)],
        limit=limit - len(unchecked) if limit else None,
        order=f'{field} asc, {tie_breaker}',
    )
    return unchecked | checked
