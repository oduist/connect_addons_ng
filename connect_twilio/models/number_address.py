"""Non-emergency address changes reuse the one-attempt number order."""

import re

from odoo.addons.connect.compat import check_access
from odoo.exceptions import UserError, ValidationError

from .catalog import check_rows
from .number_inventory import INVALID, checked, verify
from .pricing import display
from .twilio_api import read_pages, request, revision

ADDRESS_ACTIONS = {
    'address_create': 'Register address',
    'address_update': 'Update address',
    'address_delete': 'Remove address',
}
PARTS = ('customer_name', 'street', 'street_secondary', 'city', 'region', 'postal_code', 'iso_country')


def address_fields(partner):
    if not partner:
        raise ValidationError('Select a contact with a complete address.')
    check_access(partner, 'read')
    if not partner.active or partner.state_id and partner.state_id.country_id != partner.country_id:
        raise ValidationError('Check the contact and its state or region.')
    values = dict(customer_name=partner.name, street=partner.street, street_secondary=partner.street2 or '',
                  city=partner.city, region=partner.state_id.code or partner.state_id.name,
                  postal_code=partner.zip, iso_country=partner.country_id.code)
    for name in PARTS:
        if name != 'street_secondary' or values[name]:
            if not values[name]:
                raise ValidationError('The selected contact needs a value for %s.' % name.replace('_', ' '))
            values[name] = display(values[name], 255)
    return values


def fingerprint(row):
    return revision({field: getattr(row, field) or '' for field in PARTS}, row.friendly_name or '')


def signature(row):
    return revision(row.sid, fingerprint(row), row.date_updated, row.validated, row.verified, row.emergency_enabled)


def label(order):
    suffix = ' · order %d' % order.id
    name, limit = (order.label or '').strip() or 'Connect address', 64 - len(suffix)
    if len(name) > limit:
        raise ValidationError('Use a label of up to %d characters. The order number is added to it.' % limit)
    return display(name, limit) + suffix


def describe(row):
    if (not re.fullmatch('[A-Z]{2}', row.iso_country or '')
            or type(row.emergency_enabled) is not bool or type(row.validated) is not bool):
        raise UserError(INVALID)
    return '%s · %s · %s · %s' % (row.sid, row.iso_country,
                                 'validated' if row.validated else 'not validated',
                                 'emergency' if row.emergency_enabled else 'ordinary')


def fetch(inv, sid, *, missing=False):
    row = request('address', inv.client.addresses(checked(sid, 'AD')).fetch, allow_missing=missing)
    if row is not None:
        verify(row, inv.account, sid, 'AD')
        describe(row)
    return row


def dependents(inv, sid):
    api = inv.client.addresses(checked(sid, 'AD')).dependent_phone_numbers
    rows = read_pages(api, 'address dependencies')
    return [r.sid for r in check_rows(rows, 'PN', inv.account, 'dependent number')]


def directory(inv, **filters):
    rows = read_pages(inv.client.addresses, 'registered addresses', **filters)
    rows = check_rows(rows, 'AD', inv.account, 'address')
    if any(getattr(row, key) != value for row in rows for key, value in filters.items()):
        raise UserError(INVALID)
    return rows


def addresses(inv):
    sid = inv.order.address_sid
    if sid:
        row = fetch(inv, sid)
        numbers = dependents(inv, sid)
        return [describe(row), 'Dependent numbers · %d' % len(numbers)] + numbers
    filters = {'iso_country': inv.iso} if inv.iso else {}
    rows = directory(inv, **filters)
    return ['Address directory · %s · %d' % (inv.iso or 'all countries', len(rows))] + [describe(r) for r in rows]


class AddressPlan:
    def __init__(self, inv):
        order = inv.order
        self.inv, self.sid, self.op = inv, order.address_sid, order.operation
        self.lines = [ADDRESS_ACTIONS[self.op] + ' · ' + inv.account]
        if not (order.reference or '').strip():
            raise ValidationError('Enter the approval reference for this address change.')
        self.lines.append(display(order.reference, 255))
        self.blockers, self.body = [], {}
        before = target = False
        key = self.sid
        row = None
        if self.op != 'address_create':
            row = fetch(inv, self.sid)
            before = signature(row)
            self.lines.append(describe(row))
            if row.emergency_enabled:
                self.blockers.append('Emergency address')
            self.blockers += ['Dependent number · ' + number for number in dependents(inv, self.sid)]
            if order.search_count([('id', '!=', order.id), ('account_sid', '=', inv.account),
                                   ('address_sid', '=', self.sid), ('reservation', '!=', False)]):
                self.blockers.append('An outstanding order uses this address')
        elif self.sid:
            raise ValidationError('A new address must not specify an existing SID.')
        if self.op == 'address_delete':
            self.lines.append('Remove this address from the selected account. Verify any external use first.')
        else:
            contact = order.address_contact_id
            data = address_fields(contact)
            if data['iso_country'] != inv.iso or row and row.iso_country != inv.iso:
                raise ValidationError('The contact and the address must match the market. Country changes need a new address.')
            name = label(order) if not row else display(order.label or row.friendly_name, 64)
            target = revision(data, name)
            self.lines += ['Contact #%d · %s · %s' % (contact.id, inv.iso, name),
                           'Check the contact before approval. Its name, street, city, region, postal code and country '
                           'identify the address. No emergency registration or automatic correction.']
            self.body = dict(data, friendly_name=name, auto_correct_address=False)
            if not data['street_secondary'] and not (row and row.street_secondary):
                self.body.pop('street_secondary')
            if row:
                self.body.pop('iso_country')
                if target == fingerprint(row):
                    self.blockers.append('No change to the address')
            else:
                self.body['emergency_enabled'] = False
                key = 'new/' + revision(data)
                candidates = directory(inv, iso_country=inv.iso)
                for candidate in candidates:
                    if candidate.friendly_name == name or all(
                            (getattr(candidate, k) or '') == value for k, value in data.items()):
                        self.blockers.append('An address already matches · ' + candidate.sid)
        self.lines += ['Blocked · ' + issue for issue in self.blockers]
        self.digest = revision(order.id, self.op, self.lines, before, target, order.acknowledge)
        self.reservation = dict(reservation=inv.account + '/' + key, request_before=before, request_target=target)

    def submit(self):
        api = self.inv.client.addresses
        if self.op == 'address_delete':
            if not request('remove address', api(self.sid).delete):
                raise UserError(INVALID)
            return self.sid
        op = api.create if self.op == 'address_create' else api(self.sid).update
        row = request('register address', op, **self.body)
        verify(row, self.inv.account, self.sid or row.sid, 'AD')
        return row.sid


def address_result(inv, receipt):
    order = inv.order
    if order.operation == 'address_delete':
        if (receipt and receipt != order.address_sid or fetch(inv, order.address_sid, missing=True)
                or order.address_sid in {r.sid for r in directory(inv)}):
            raise UserError('Address removal has not been confirmed.')
        return order.address_sid, 'Address removed from the selected account.'
    sid = receipt or order.address_sid
    if not sid:
        matches = directory(inv, friendly_name=label(order))
        if len(matches) != 1:
            raise UserError('No unique receipt for this address yet.')
        sid = matches[0].sid
    row = fetch(inv, sid)
    if (order.address_sid and row.sid != order.address_sid or fingerprint(row) != order.request_target
            or row.emergency_enabled):
        raise UserError('Twilio has not confirmed the exact reviewed address.')
    return row.sid, describe(row)


def address_unchanged(inv):
    order = inv.order
    if order.operation == 'address_create':
        return (not directory(inv, friendly_name=label(order))
                and not any(fingerprint(r) == order.request_target for r in directory(inv, iso_country=inv.iso)))
    row = fetch(inv, order.address_sid)
    return signature(row) == order.request_before and any(
        r.sid == row.sid and signature(r) == order.request_before for r in directory(inv, iso_country=row.iso_country))
