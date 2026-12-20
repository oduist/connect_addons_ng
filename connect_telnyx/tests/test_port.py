from copy import deepcopy
from unittest.mock import patch

from odoo.exceptions import AccessError, UserError
from odoo.tests import new_test_user, tagged

from .common import TelnyxTestCommon


@tagged('post_install', '-at_install')
class TestNumberPort(TelnyxTestCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.settings = cls.env['connect.settings'].sudo()
        cls.settings.set_param('telnyx_account_sid', 'port-account')
        cls.settings.set_param('telnyx_allow_orders', False)
        cls.admin = new_test_user(cls.env, login='tnx_port_manager', groups='base.group_user,connect.group_admin')
        cls.staff = new_test_user(cls.env, login='tnx_port_staff', groups='base.group_user,connect.group_user')
        cls.employee = cls._create_web_phone_user('tnx_port_phone')
        cls.app = cls.env['connect.telnyx.number'].get_number_app()
        cls.app.with_context(skip_telnyx_sync=True).write({'sid': 'routing-app'})
        cls.Phone = cls.env['connect.telnyx.port'].with_user(cls.admin)
        cls.phone = '+442071234548'
        cls.port = cls.Phone.create({'phone': cls.phone})

    def setUp(self):
        super().setUp()
        self.api = []
        self.inventory = []
        self.check = {'phone_number': self.phone, 'portable': True, 'fast_portable': True}
        self.order = {'id': 'case-120', 'phone_numbers': [{'phone_number': self.phone[1:]}],
                      'porting_phone_numbers_count': 1, 'status': {'value': 'draft'},
                      'updated_at': '2026-03-20T14:00:00Z', 'requirements_met': False,
                      'requirements': [{'required': True, 'missing': True}],
                      'end_user': {'admin': {'pin_passcode': 'private-code'}}}
        for method, kwargs in [('_telnyx_api_request', {'side_effect': self.provider}),
                               ('_telnyx_check_binding', {'return_value': True})]:
            mock = patch.object(type(self.settings), method, **kwargs)
            mock.start()
            self.addCleanup(mock.stop)

    def provider(self, method, path, **params):
        self.api.append((method, path))
        if (method, path) == ('GET', 'whoami'):
            return {'data': {'organization_id': 'port-account'}}
        if (method, path) == ('POST', 'portability_checks'):
            self.assertEqual(params['payload'], {'phone_numbers': [self.phone]})
            return {'data': [self.check]}
        if method == 'GET' and path in ('porting_orders', 'phone_numbers'):
            rows = [self.order] if path == 'porting_orders' else self.inventory
            return {'data': deepcopy(rows), 'meta': {'total_pages': 1, 'total_results': len(rows)}}
        if (method, path) == ('GET', 'porting_orders/case-120'):
            return {'data': deepcopy(self.order)}
        raise AssertionError((method, path))

    def test_scoped_portability(self):
        with self.assertRaises(AccessError):
            self.port.with_user(self.staff).action_portability()
        with self.assertRaises(AccessError):
            self.port.write({'state': 'ported'})
        with self.assertRaises(AccessError):
            self.Phone.create({'phone': '+442071234546', 'carrier_id': 'invented'})
        self.assertFalse(self.api)
        self.port.action_portability()
        self.assertEqual(self.port.available, 'yes')
        self.assertTrue(self.port.fast)
        self.assertFalse(self.port.carrier_id)
        self.check.update(portable=False, not_portable_reason='No coverage')
        self.port.action_portability()
        self.assertFalse(self.port.fast)
        self.assertEqual(self.port.reason, 'No coverage')
        self.check.update(phone_number='+12025550000')
        with self.assertRaises(UserError):
            self.port.action_portability()
        self.assertEqual(len(self.port.event_ids), 2)
        with self.assertRaises(AccessError):
            self.port.event_ids[0].write({'label': 'Changed'})

    def test_status_issues_dates_and_replay(self):
        self.order['status'] = {'value': 'exception', 'details': [{
            'code': 'ENTITY_NAME_MISMATCH', 'description': 'private-code',
            'remediation': {'action': 'update_order_fields'}}]}
        self.order['activation_settings'] = {'foc_datetime_requested': '2026-08-20T15:00:00+02:00'}
        self.port.action_refresh()
        self.assertIn('Entity name mismatch', self.port.issues)
        self.assertNotIn('private-code', self.port.issues)
        self.assertEqual(str(self.port.requested_at), '2026-08-20 13:00:00')
        self.assertFalse(self.port.confirmed_at)
        self.assertEqual(self.port.missing, 1)
        self.port.action_refresh()
        self.assertEqual(len(self.port.event_ids), 1)
        self.order['status'] = {'value': 'foc-date-confirmed'}
        self.order['activation_settings']['foc_datetime_actual'] = '2026-08-21T13:00:00Z'
        self.port.action_refresh()
        self.assertNotEqual(self.port.requested_at, self.port.confirmed_at)
        self.assertFalse(self.port.issues)
        self.assertEqual(len(self.port.event_ids), 2)
        self.assertTrue(all(method == 'GET' for method, _ in self.api))

    def test_no_wrong_number_split_or_regression(self):
        self.port.lookup_sid = 'case-120'
        self.order['phone_numbers'][0]['phone_number'] = '+12025550000'
        with self.assertRaises(UserError):
            self.port.action_refresh()
        self.order['phone_numbers'][0]['phone_number'] = self.phone
        self.order['porting_phone_numbers_count'] = 2
        with self.assertRaises(UserError):
            self.port.action_refresh()
        self.order['porting_phone_numbers_count'] = 1
        self.order['status']['value'] = 'ported'
        self.port.action_refresh()
        self.order['status']['value'] = 'draft'
        with self.assertRaises(UserError):
            self.port.action_refresh()
        self.assertEqual(self.port.state, 'ported')
        with self.assertRaises(UserError):
            self.port.unlink()

    def test_post_cutover_checks_never_reconfigure(self):
        self.order['status']['value'] = 'ported'
        self.port.action_refresh()
        self.port.action_check_route()
        self.assertEqual(self.port.route, 'missing')
        self.inventory = [{'id': 'owned-port', 'status': 'active', 'phone_number': self.phone,
                           'connection_id': 'another-app'}]
        self.port.action_check_route()
        self.assertEqual(self.port.route, 'carrier')
        self.inventory[0]['connection_id'] = self.app.sid
        self.port.action_check_route()
        self.assertEqual(self.port.route, 'local')
        self.env['connect.telnyx.number'].with_context(no_telnyx_create=True).create({
            'phone_number': self.phone, 'sid': 'owned-port', 'routing_company_id': self.env.company.id,
            'destination': 'user', 'user': self.employee.id})
        self.port.action_check_route()
        self.assertEqual(self.port.route, 'ready')
        self.assertTrue(all(method == 'GET' for method, _ in self.api))
