"""Read registration requirements and redacted bundle evidence for a number draft."""

import re
from datetime import datetime, timezone

from odoo.exceptions import UserError, ValidationError

from .catalog import check_rows
from .number_inventory import INVALID, canonical, checked, moment, verify
from .pricing import display
from .twilio_api import read_pages, request, valid_sid

TYPES = [('business', 'Business'), ('individual', 'Individual')]
STATUSES = {'draft', 'pending-review', 'in-review', 'twilio-rejected', 'twilio-approved', 'provisionally-approved'}


def items(value, *, nested=False):
    if not isinstance(value, list) or len(value) > 250 or any(
            not isinstance(row, list if nested else dict) for row in value):
        raise UserError('Unexpected Twilio registration requirements. Check the regulation in Twilio.')
    return value


def code(value):
    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,99}', value):
        raise UserError(INVALID)
    return value


def field_names(row):
    fields = row.get('fields', [])
    if not isinstance(fields, list) or len(fields) > 250:
        raise UserError(INVALID)
    return ', '.join(code(field) for field in fields) or 'check details in Twilio'


def requirements(row):
    """Describe the provider's grouping without treating alternatives as mandatory."""
    lines = ['%s · %s · %s · %s' % (row.sid, row.iso_country, code(row.number_type), code(row.end_user_type))]
    req = row.requirements
    if not isinstance(req, dict):
        raise UserError(INVALID)
    for user in items(req.get('end_user', [])):
        lines.append('End user · %s · %s' % (display(user.get('name')), field_names(user)))
    for index, group in enumerate(items(req.get('supporting_document', []), nested=True), 1):
        for proof in items(group):
            lines.append('Group %d · %s' % (index, display(proof.get('name'))))
            for doc in items(proof.get('accepted_documents', [])):
                lines.append('  %s · %s' % (display(doc.get('name')), field_names(doc)))
    return lines


def check_rule(inv, rule, sid=None):
    if (not valid_sid(rule.sid, 'RN') or sid and rule.sid != sid or rule.iso_country != inv.iso
            or canonical(rule.number_type) != canonical(inv.kind)
            or inv.order.end_user_type and rule.end_user_type != inv.order.end_user_type):
        raise ValidationError('The regulation does not match the selected market, number type or end user.')


def describe_bundle(row):
    if row.status not in STATUSES:
        raise UserError(INVALID)
    until = moment(row.valid_until)
    expired = until and until <= datetime.now(timezone.utc)
    return ' · '.join(filter(None, (row.sid, row.regulation_sid, row.status,
                                    ('expires ' + until.isoformat()) if until else None,
                                    'expired' if expired else None)))


def registration(inv):
    inv.market()
    api = inv.client.numbers.v2.regulatory_compliance
    filters = dict(iso_country=inv.iso, number_type=inv.kind.replace('_', '-'))
    if inv.order.end_user_type:
        filters['end_user_type'] = inv.order.end_user_type
    rules = read_pages(api.regulations, 'number regulations', include_constraints=True, **filters)
    lines = ['Check the full constraints in Twilio before submitting documents.']
    ids = set()
    for rule in rules:
        check_rule(inv, rule)
        if rule.sid in ids:
            raise UserError(INVALID)
        ids.add(rule.sid)
        lines.extend(requirements(rule))
    if not ids:
        return lines + ['No matching regulations returned. This does not exempt the number from registration.']
    bundles = read_pages(api.bundles, 'number bundles', **filters)
    lines.append('Matching bundles · %d' % len(bundles))
    for row in check_rows(bundles, 'BU', inv.account, 'bundle'):
        if row.regulation_sid not in ids:
            raise UserError(INVALID)
        lines.append(describe_bundle(row))
    return lines


def data_types(inv, proof):
    api = inv.client.numbers.v2.regulatory_compliance
    resource = api.supporting_document_types if proof else api.end_user_types
    label = 'Supporting document types' if proof else 'End user types'
    sid = inv.order.requirement_type_sid
    if sid:
        row = request(label, resource(checked(sid, 'OY')).fetch)
        if row.sid != sid:
            raise UserError(INVALID)
        return [label, sid + ' · ' + display(row.friendly_name)] + [
            '%s · %s' % (code(field.get('machine_name')), display(field.get('friendly_name'))) for field in items(row.fields)]
    rows = read_pages(resource, label)
    if len({r.sid for r in rows}) != len(rows):
        raise UserError(INVALID)
    return [label] + sorted('%s · %s · %s' % (checked(r.sid, 'OY'), code(r.machine_name), display(r.friendly_name))
                            for r in rows)


def evaluation_errors(evaluation):
    # Raw failure reasons can repeat the customer's name, ID, or address.
    errors = set()
    for result in items(evaluation.results or []):
        for problem in [result] + items(result.get('invalid') or []):
            value = str(problem.get('error_code') or '')
            if re.fullmatch('[0-9]{1,8}', value):
                errors.add(value)
    return ', '.join(sorted(errors))


def bundle_details(inv):
    inv.market()
    api = inv.client.numbers.v2.regulatory_compliance
    sid = checked(inv.order.bundle_sid, 'BU')
    resource = api.bundles(sid)
    row = request('registration bundle', resource.fetch)
    verify(row, inv.account, sid, 'BU')
    rule = request('registration rules', api.regulations(checked(row.regulation_sid, 'RN')).fetch,
                   include_constraints=True)
    check_rule(inv, rule, row.regulation_sid)
    lines = [describe_bundle(row)] + requirements(rule)
    assignments = read_pages(resource.item_assignments, 'bundle assignments')
    for item in check_rows(assignments, 'BV', inv.account, 'bundle assignment'):
        if item.bundle_sid != sid or not valid_sid(item.object_sid, '(?:IT|RD|EU|AD)'):
            raise UserError(INVALID)
        lines.append('Assigned · %s · %s' % (item.sid, item.object_sid))
    evaluation = inv.order.evaluation_sid
    if evaluation:
        item = request('bundle evaluation', resource.evaluations(checked(evaluation, 'EL')).fetch)
        if item.sid != evaluation:
            raise UserError(INVALID)
        evaluations = [item]
    else:
        evaluations = read_pages(resource.evaluations, 'bundle evaluations')
    lines.append('Evaluations · %d · the bundle status determines approval' % len(evaluations))
    for item in check_rows(evaluations, 'EL', inv.account, 'evaluation'):
        if item.bundle_sid != sid or item.regulation_sid != rule.sid or item.status not in ('compliant', 'noncompliant'):
            raise UserError(INVALID)
        errors, created = evaluation_errors(item), moment(item.date_created)
        lines.append(' · '.join(filter(None, (item.sid, item.status, created and created.isoformat(),
                                               errors and 'Errors ' + errors))))
    return lines
