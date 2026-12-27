"""Review and reconcile US port-in instructions without storing carrier secrets."""

from datetime import datetime, timedelta, timezone

from odoo.addons.connect.compat import check_access
from odoo.exceptions import UserError, ValidationError
from odoo.tools import email_normalize

from .number_address import address_fields
from .number_inventory import checked, moment
from .porting import INVALID, PORTS, PortStatus, check_number, directory, port_api, portability
from .pricing import entered
from .twilio_api import JsonPayload, request, revision, valid_sid


def subscriber(order):
    data = address_fields(order.address_contact_id)
    signer = order.port_signer_id
    if not signer or not signer.active or not signer.name or order.end_user_type not in ('individual', 'business'):
        raise ValidationError('Select the subscriber type and a contact authorized to sign the transfer letter.')
    check_access(signer, 'read')
    email = email_normalize(signer.email or '')
    if not email or email.casefold() != signer.email.strip().casefold() or data['iso_country'] != 'US':
        raise ValidationError('Check the US billing address and the single email address of the authorized signer.')
    address = dict(street=data['street'], city=data['city'], state=data['region'], zip=data['postal_code'], country='US')
    if data['street_secondary']:
        address['street_2'] = data['street_secondary']
    return dict(customer_type=order.end_user_type.title(), customer_name=data['customer_name'],
                account_telephone_number=check_number(order.port_billing_phone), address=address,
                authorized_representative=entered(signer.name, 255), authorized_representative_email=email)


def secret_ok(value):
    return isinstance(value, str) and 1 <= len(value) <= 64 and value == value.strip() and value.isprintable()


class PortPlan:
    def __init__(self, inv):
        self.inv, self.order = inv, inv.order
        self.api = port_api(inv)
        self.op, self.sid = inv.order.operation, inv.order.port_request_sid
        if not (inv.order.reference or '').strip():
            raise ValidationError('Enter an approval reference for this porting request.')
        self.lines = [PORTS[self.op] + ' · ' + inv.account, entered(inv.order.reference, 255)]
        self.blockers, self.body, self.pin = [], {}, False
        if self.op == 'port':
            self._create()
        else:
            self._cancel()
        self.lines += ['Blocked · ' + issue for issue in self.blockers]
        self.digest = revision(self.order.id, self.op, self.lines, self.body, self.reservation, self.order.acknowledge)

    def _create(self):
        order, inv = self.order, self.inv
        if self.sid or order.port_phone_sid or inv.iso != 'US' or inv.kind not in ('local', 'mobile'):
            raise ValidationError('Start a new order for a US local or mobile number without a previous request SID.')
        lines, allowed, self.pin, kind = portability(inv)
        self.lines += lines
        if not allowed or kind != inv.kind:
            self.blockers.append('Check eligibility and the selected number type.')
        if inv.owned():
            self.blockers.append('The account already owns this number.')
        self.body = dict(account_sid=inv.account, documents=[checked(order.port_bill_sid, 'RD')],
                         losing_carrier_information=subscriber(order))
        if order.port_target:
            if order.port_target < datetime.now(timezone.utc).date() + timedelta(days=7):
                raise ValidationError('Allow at least seven days before the requested US port date.')
            self.body['target_port_in_date'] = order.port_target.isoformat()
        self.lines += [
            'Subscriber #%d · authorized signer #%d' % (order.address_contact_id.id, order.port_signer_id.id),
            'Bill · ' + order.port_bill_sid, 'Target date · %s' % (order.port_target or 'carrier assignment'),
            'Review both contacts. Twilio may email the authorization letter to the signer.',
            'Estimated number rental · ' + inv.price(),
            'Verify transfer and carrier charges separately. The transfer can interrupt service.',
        ]
        self.reservation = dict(reservation=inv.account + '/' + inv.phone,
                                request_before=revision(sorted(directory(inv))))

    def _cancel(self):
        order = self.order
        if self.op == 'port_remove':
            checked(order.port_phone_sid, 'PU')
        status = PortStatus(self.inv, self.sid, order.port_phone_sid)
        self.pu = status.pu
        whole = self.op == 'port_cancel'
        self.lines += status.lines + ['Cancel the entire request.' if whole else 'Cancel only this phone number.']
        self.blockers += status.cancellation_blockers(whole)
        self.reservation = dict(reservation=self.inv.account + '/cancel/' + self.sid, request_before=status.signature)

    def validate_secrets(self, credentials):
        account, pin = credentials or ('', '')
        if not secret_ok(account) or self.pin and not secret_ok(pin) or pin and not self.pin:
            raise ValidationError('Check the carrier account number and PIN requirements.')

    def submit(self, credentials=None):
        if self.op == 'port':
            self.validate_secrets(credentials)
            account, pin = credentials
            number = {'phone_number': self.inv.phone}
            if self.pin:
                number['pin'] = pin
            body = JsonPayload(self.body, phone_numbers=[number],
                               losing_carrier_information=dict(self.body['losing_carrier_information'],
                                                               account_number=account))
            row = request('port-in submission', self.api.porting_port_ins.create,
                          numbers_v1_porting_port_in_create=body)
            if row.account_sid != self.inv.account or not valid_sid(row.port_in_request_sid, 'KW'):
                raise UserError(INVALID)
            return row.port_in_request_sid
        target = (self.api.porting_port_ins(self.sid) if self.op == 'port_cancel'
                  else self.api.porting_port_in_phone_number(self.sid, self.pu))
        request('port cancellation', target.delete)
        return self.sid


def port_result(inv, receipt):
    order = inv.order
    create = order.operation == 'port'
    sid = receipt or (order.port_recovery_sid if create else order.port_request_sid)
    if not sid or not create and sid != order.port_request_sid:
        raise UserError('Find the matching KW request in Twilio and enter it for verification.')
    status = PortStatus(inv, sid, order.port_phone_sid)
    if create:
        row, created = status.row, moment(status.row.date_created)
        if (status.count != 1 or not isinstance(row.documents, list) or order.port_bill_sid not in row.documents
                or not created or created.astimezone(timezone.utc).replace(tzinfo=None)
                < order.submitted - timedelta(minutes=5) or status.kind not in (inv.kind, 'unknown')):
            raise UserError('The request does not match the reviewed transfer.')
    elif order.operation == 'port_cancel' and status.count != 1:
        raise UserError(INVALID)
    elif status.status == 'completed':
        if not inv.owned():
            raise UserError('The provider reports a completed transfer but ownership is still unconfirmed.')
        status.lines.append('Cancellation did not stop the transfer. The number is now in this account.')
    elif status.status == 'expired':
        status.lines.append('The request expired. The number was not transferred.')
    elif status.status not in ('canceling', 'canceled') and status.parent not in ('canceling', 'canceled'):
        raise UserError('Twilio has not confirmed cancellation yet. Check the original request again.')
    final = status.status in ('completed', 'canceled', 'expired')
    if order.operation == 'port_cancel' and status.status == 'canceled':
        final = status.parent in ('canceled', 'expired')
    if create and status.status == 'completed':
        if not inv.owned():
            raise UserError('Wait until the completed number appears in this account before linking it.')
        status.lines.append('Ownership confirmed. Link and configure the number separately.')
    if not final:
        status.lines.append('Transfer still open. Refresh this order to follow the carrier decision.')
    return sid, '\n'.join(status.lines), not final, status.pu, status.status


def port_unchanged(inv):
    order = inv.order
    if order.operation == 'port':
        # Later transfers of other numbers have their own receipts and prove nothing about this one.
        others = order.search([
            ('id', '!=', order.id), ('operation', '=', 'port'), ('account_sid', '=', inv.account),
            ('phone', '!=', order.phone), ('receipt_sid', '!=', False), ('submitted', '>=', order.submitted)])
        remaining = set(directory(inv)) - set(others.mapped('receipt_sid'))
        return revision(sorted(remaining)) == order.request_before and not inv.owned()
    return PortStatus(inv, order.port_request_sid, order.port_phone_sid).signature == order.request_before
