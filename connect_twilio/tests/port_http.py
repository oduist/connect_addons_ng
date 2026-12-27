from datetime import datetime, timedelta, timezone
from urllib.parse import unquote, urlsplit

from odoo.tests import new_test_user

from .common import response
from .number_http import NumberHTTP, PHONE

KW = 'KW' + '1' * 32
PU = 'PU' + '7' * 32
RD = 'RD' + 'e' * 32
OTHER = 'KW' + 'a' * 32
PORT = '/v1/Porting/PortIn'


def timestamp(days=0):
    return (datetime.now(timezone.utc) + timedelta(days=days)).strftime('%Y-%m-%dT%H:%M:%SZ')


class PortHTTP(NumberHTTP):
    def __init__(self, account):
        super().__init__(account)
        self.present = self.second = self.loop = False
        self.directory_status = 'in_review'
        self.check = dict(account_sid=None, country='US', portable=True, phone_number=PHONE,
                          number_type='LOCAL', pin_and_account_number_required=False)
        self.transfer = dict(port_in_request_sid=KW, account_sid=account, port_in_request_status='In Review',
                             documents=[RD], phone_numbers=[dict(phone_number=PHONE, port_in_phone_number_sid=PU)],
                             signature_request_url='https://invalid.example/PRIVATE', date_created=timestamp(),
                             losing_carrier_information=dict(account_number='PRIVATE'))
        self.child = dict(port_in_request_sid=KW, phone_number_sid=PU, account_sid=account, phone_number=PHONE,
                          port_in_phone_number_status='In Review', phone_number_type='LOCAL', country='US',
                          port_out_pin=814950, rejection_reason='PRIVATE', last_updated=timestamp())

    def __call__(self, method, url, **kwargs):
        path = unquote(urlsplit(url).path)
        if not path.startswith('/v1/Porting/'):
            return super().__call__(method, url, **kwargs)
        data = (kwargs.get('params') if method == 'GET' else kwargs.get('data')) or {}
        self.calls.append((method, path, data))
        parent = PORT + '/' + KW
        item = parent + '/PhoneNumber/' + PU
        if path == '/v1/Porting/Portability/PhoneNumber/' + PHONE and method == 'GET':
            return response(self.check)
        if path == PORT + '/PortInRequests' and method == 'GET':
            ids = [OTHER] if data.get('Token') else ([KW] if self.present else [])
            next_token = OTHER if self.loop or self.second and 'Token' not in data else None
            return response(dict(meta={'next_token': next_token}, port_in_requests=[
                dict(port_in_request_sid=sid, port_in_request_status=self.directory_status, phone_numbers_requested=1,
                     phone_numbers_ported=0, suggested_action='PRIVATE') for sid in ids]))
        if path == PORT and method == 'POST':
            if kwargs['headers']['Content-Type'] != 'application/json':
                raise AssertionError('Expected JSON')
            self.present = True
            if self.timeout:
                raise TimeoutError('PRIVATE')
            return response(self.transfer, 202)
        if path == parent and method == 'GET':
            return response(self.transfer)
        if path == item and method == 'GET':
            return response(self.child)
        if method == 'DELETE' and path in (parent, item):
            self.child['port_in_phone_number_status'] = 'Canceling'
            if path == parent:
                self.transfer['port_in_request_status'] = 'Canceling'
            return response(None, 204)
        raise AssertionError('Unexpected porting request')


def setup_transfer(env):
    admin = new_test_user(env, login='port-admin', password='local', groups='base.group_user,connect.group_admin')
    agent = new_test_user(env, login='port-agent', password='local', groups='base.group_user,connect.group_user')
    country = env.ref('base.us')
    region = env['res.country.state'].search([('country_id', '=', country.id), ('code', '=', 'NY')], limit=1)
    contact = env['res.partner'].create(dict(name='Example Office', street='100 Example Ave', city='New York',
                                             state_id=region.id, zip='10001', country_id=country.id))
    signer = env['res.partner'].create(dict(name='Example Signer', email='authorized@example.org'))
    values = dict(country_id=country.id, operation='port', number_type='local', phone=PHONE,
                  address_contact_id=contact.id, port_signer_id=signer.id, port_billing_phone=PHONE,
                  end_user_type='business', port_bill_sid=RD, acknowledge=True, reference='Office move')
    return admin, agent, values
