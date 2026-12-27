"""Bind a number action to exact ownership, prices and dependencies (ADR-123)."""

from odoo.addons.connect import compat
from odoo.exceptions import UserError, ValidationError

from .catalog import CALLER, NUMBER, SENDER, Catalog, check_rows
from .messaging_service import MEMBER
from .number_inventory import INVALID, TYPED, TYPES, capabilities, checked, describe, verify
from .pricing import display, entered
from .twilio_api import read_pages, request, revision
from .whatsapp import is_phone

ACTIONS = {'buy': 'Purchase number', 'link': 'Link to Connect', 'release': 'Release number'}
DEFAULT_ROUTES = {
    'voice_url': ('https://demo.twilio.com/welcome/voice/', 'https://demo.twilio.com/welcome/voice'),
    'sms_url': ('https://demo.twilio.com/welcome/sms/reply/', 'https://demo.twilio.com/welcome/sms/reply'),
}
ROUTES = ('voice_url', 'voice_fallback_url', 'sms_url', 'sms_fallback_url', 'status_callback')
PENDING = ('unconfirmed', 'accepted', 'scheduled', 'queued', 'sending')


def local_dependencies(order):
    phone, sid = order.phone, order.number_sid
    checks = [
        ('Connect number', NUMBER, ['|', ('phone_number', '=', phone), ('sid', '=', sid)]),
        ('Caller ID', CALLER, ['|', ('number', '=', phone), ('sid', '=', sid)]),
        ('WhatsApp sender', SENDER, [('number', '=', phone)]),
        ('Messaging pool', MEMBER, [('present', '=', True), '|', ('sid', '=', sid), ('address', '=', phone)]),
        ('Pending messages', 'connect.message', [('account_sid', '=', order.account_sid),
                                                 ('from_number', '=', phone), ('status', 'in', PENDING)]),
        ('Open call', 'connect.channel', [('twilio_account_sid', '=', order.account_sid),
                                         ('status', 'in', ['queued', 'initiated', 'ringing', 'in-progress']),
                                         '|', ('caller', '=', phone), ('called', '=', phone)]),
    ]
    # Record rules must not hide a dependency from the administrator who releases the number.
    return [label for label, model, domain in checks
            if compat.search_count(order.env[model].sudo().with_context(active_test=False), domain, limit=1)]


def external_dependencies(inv, row):
    api = inv.client
    problems = []
    if row.origin != 'twilio':
        problems.append('Hosted or unknown number origin')
    if (row.emergency_status != 'Inactive' or row.emergency_address_sid
            or row.emergency_address_status not in (None, '', 'unregistered')):
        problems.append('Emergency calling or address registration')
    for key in ('voice_application_sid', 'sms_application_sid', 'trunk_sid', 'address_sid', 'bundle_sid', 'identity_sid'):
        if getattr(row, key):
            problems.append(key.replace('_', ' '))
    for key in ROUTES:
        url = getattr(row, key)
        if url and url not in DEFAULT_ROUTES.get(key, ()):
            problems.append('Custom ' + key.replace('_', ' '))
    installed = read_pages(api.incoming_phone_numbers(row.sid).assigned_add_ons, 'number add-ons')
    for item in check_rows(installed, 'XE', inv.account, 'number add-on'):
        if item.resource_sid != row.sid:
            raise UserError(INVALID)
        problems.append('Assigned add-on ' + item.sid)
    services = read_pages(api.messaging.v1.services, 'number service dependencies', sender_sid_query=row.sid)
    for service in check_rows(services, 'MG', inv.account, 'Messaging Service'):
        problems.append('Messaging Service ' + service.sid)
    if inv.kind == 'toll_free':
        regs = read_pages(api.messaging.v1.tollfree_verifications, 'number registrations',
                          tollfree_phone_number_sid=row.sid, include_sub_accounts=False)
        for reg in check_rows(regs, 'HH', inv.account, 'registration'):
            if reg.tollfree_phone_number_sid != row.sid:
                raise UserError(INVALID)
            problems.append('Toll-free registration ' + reg.sid)
    if api.username != inv.account:
        problems.append('Use the account Auth Token to check WhatsApp dependencies')
    else:
        senders = read_pages(api.messaging.v2.channels_senders, 'WhatsApp senders', channel='whatsapp')
        for sender in check_rows(senders, 'XE', inv.account, 'WhatsApp sender', sender=True):
            if not sender.sender_id:
                raise UserError(INVALID)
            if sender.sender_id in (inv.phone, 'whatsapp:' + inv.phone):
                problems.append('WhatsApp sender ' + sender.sid)
    return problems


class NumberPlan:
    def __init__(self, inv):
        self.inv, self.order = inv, inv.order
        self.op, self.sid = self.order.operation, self.order.number_sid
        self.lines, self.blockers, self.evidence, self.body = [], [], [], {}
        self.catalog = None
        self.reservation = dict(reservation='%s/%s' % (inv.account, inv.phone))
        self.lines.append('%s · %s · %s' % (ACTIONS[self.op], inv.phone, inv.account))
        if not is_phone(inv.phone) or not (self.order.reference or '').strip():
            raise ValidationError('Enter an E.164 number and an approval reference.')
        self.lines.append(entered(self.order.reference, 255))
        if self.op == 'buy':
            self._buy()
        else:
            row = inv.fetch(self.sid)
            self.lines.append('Owned number · %s · %s' % (row.sid, ', '.join(capabilities(row.capabilities))))
            self.evidence.append((row.sid, row.phone_number, row.date_updated))
            if self.op == 'link':
                self._link(row)
            else:
                self._release(row)
        if self.blockers:
            self.lines += ['Blocked · ' + item for item in sorted(self.blockers)]
        self.digest = revision(self.order.id, self.op, self.lines, self.body, self.evidence, self.order.acknowledge)

    def _buy(self):
        inv, order = self.inv, self.order
        country, available = inv.available(selection=True)
        if inv.phone not in available:
            raise ValidationError('This exact number is no longer available with the selected capabilities.')
        item = available[inv.phone]
        if inv.owned():
            raise ValidationError('This account already owns the number. Link the existing number.')
        # Record rules must not hide an existing record for the number being purchased.
        for model, column in ((NUMBER, 'phone_number'), (CALLER, 'number'), (SENDER, 'number')):
            if order.env[model].sudo().with_context(active_test=False).search_count([(column, '=', inv.phone)]):
                self.blockers.append('Existing Connect record · ' + model)
        self.body.update(phone_number=inv.phone, friendly_name=entered(order.label or inv.phone, 64))
        self.lines += [country + ' · ' + TYPES[inv.kind], describe(inv.phone, item), 'Label · ' + self.body['friendly_name'],
                       'Rental estimate · ' + inv.price(), 'Taxes, usage, setup and registration charges may apply.',
                       'Purchase this number only. Routing and local import are separate.']
        if order.address_sid:
            if order.search_count([('reservation', '=', inv.account + '/' + order.address_sid)]):
                self.blockers.append('An outstanding order modifies this address.')
            self.evidence.append(inv.address(order.address_sid, item['address']))
            self.body['address_sid'] = order.address_sid
        elif item['address'] != 'none':
            self.blockers.append('A validated address is required.')
        if order.bundle_sid:
            self.evidence.append(inv.bundle(order.bundle_sid))
            self.body['bundle_sid'] = order.bundle_sid
        if order.identity_sid:
            self.body['identity_sid'] = checked(order.identity_sid, 'RI')
        for key in ('address_sid', 'bundle_sid', 'identity_sid'):
            if key in self.body:
                self.lines.append('%s · %s' % (key, self.body[key]))

    def _link(self, row):
        settings = self.order.env['connect.settings'].search([], limit=1)
        catalog = self.catalog = Catalog(settings)
        number = self.inv.phone
        create = {'friendly_name': display(row.friendly_name or number, 255)}
        if not catalog._plan(NUMBER, 'Number', dict(sid=row.sid, phone_number=number), 'phone_number', create):
            self.blockers.append('Conflicting or ignored Connect number')
        if not catalog._plan(CALLER, 'DID caller ID', dict(sid=row.sid, number=number, callerid_type='number'),
                             'number', create):
            self.blockers.append('Conflicting caller ID')
        self.evidence += [catalog.evidence, catalog.changes]
        self.lines += catalog.lines
        self.lines.append('Link this number and caller ID locally. Keep existing labels and routes.')
        if not catalog.changes:
            self.blockers.append('No local changes to make')

    def _release(self, row):
        inv = self.inv
        inv.market()
        if inv.kind not in TYPED or inv.owned(typed=True) != row.sid or inv.lookup() != inv.iso:
            raise ValidationError('Check the country and type. Release requires a verified local, mobile or toll-free number.')
        self.lines += [inv.iso + ' · ' + TYPES[inv.kind], 'Current tariff · ' + inv.price(),
                       'Calls and messages to this number will stop. The number can be assigned to someone else.',
                       'Check any uses outside Connect. Release does not guarantee a refund or recovery.']
        self.blockers += local_dependencies(self.order)
        self.blockers += external_dependencies(inv, row)
        self.evidence.append([getattr(row, field) for field in ROUTES])
        if not self.blockers:
            self.lines.append('No protected Connect records or checked Twilio dependencies found.')

    def submit(self):
        if self.op == 'buy':
            row = request('number purchase', self.inv.endpoint().create, **self.body)
            verify(row, self.inv.account, row.sid, 'PN')
            if row.phone_number != self.inv.phone:
                raise UserError(INVALID)
            return row.sid
        if self.op == 'release':
            endpoint = self.inv.client.incoming_phone_numbers(self.sid)
            if not request('number release', endpoint.delete):
                raise UserError('Twilio did not confirm the release.')
            return self.sid
        raise ValidationError('This order has no external operation.')


def ownership(inv, sid=None):
    """Report the observed state. Never claim that a timed-out request caused it."""
    order = inv.order
    if order.operation == 'release':
        if inv.fetch(order.number_sid, missing=True) is None and not inv.owned():
            return order.number_sid, 'The number is no longer in this account.'
    elif order.operation == 'buy':
        owned = inv.owned()
        if owned and (not sid or sid == owned):
            remote = inv.fetch(owned)
            if (remote.origin == 'twilio' and remote.friendly_name == (order.label or inv.phone).strip()
                    and all(not order[key] or getattr(remote, key) == order[key]
                            for key in ('address_sid', 'identity_sid', 'bundle_sid'))):
                return owned, 'Twilio confirms ownership. Link this number separately to use it in Connect.'
    raise UserError('Ownership is not confirmed. Check the original request in Twilio. Do not retry.')
