from odoo.addons.connect import compat
from copy import deepcopy
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from psycopg2.errors import UniqueViolation

from odoo.tools.misc import mute_logger
from odoo import fields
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
        self.exists = True
        self.comments = []
        self.date = fields.Datetime.now() + timedelta(days=7)
        self.windows = [{'started_at': self.date.isoformat() + 'Z',
                         'ended_at': (self.date + timedelta(hours=1)).isoformat() + 'Z'}]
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
            rows = ([self.order] if self.exists else []) if path == 'porting_orders' else self.inventory
            if path == 'porting_orders' and params['params'].get('include_phone_numbers') != 'true':
                rows = [dict(row, phone_numbers=None) for row in rows]
            return {'data': deepcopy(rows), 'meta': {'page_number': 1, 'total_pages': 1, 'total_results': len(rows)}}
        if (method, path) == ('GET', 'porting_orders/' + self.order['id']):
            return {'data': deepcopy(self.order)}
        if (method, path) == ('GET', 'porting_orders/case-120/allowed_foc_windows'):
            return {'data': self.windows}
        if path == 'porting_orders/case-120/comments':
            if method == 'GET':
                return {'data': self.comments}
            if method == 'POST':
                return {'data': dict(params['payload'], id='comment-1',
                                     user_type='user', porting_order_id='case-120')}
        if (method, path) == ('POST', 'porting_orders'):
            self.exists = True
            self.order['customer_reference'] = params['payload']['customer_reference']
            return {'data': [deepcopy(self.order)]}
        if (method, path) == ('POST', 'documents'):
            return {'data': {'id': 'doc-1', 'customer_reference': params['payload']['customer_reference']}}
        if (method, path) == ('PATCH', 'porting_orders/case-120'):
            self.order.update(params['payload'])
            return {'data': deepcopy(self.order)}
        if (method, path) == ('POST', 'porting_orders/case-120/actions/confirm'):
            self.order['status']['value'] = 'in-process'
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

    def test_rejected_requirement_is_counted_as_open(self):
        self.order['requirements'] = [
            {'required': True, 'missing': False, 'requirement_status': status}
            for status in ('requirement-info-exception', 'requirement-info-under-review', 'approved')]
        self.port.action_refresh()
        self.assertEqual(self.port.missing, 1)

    def test_cancelled_case_keeps_history_and_releases_phone_for_new_order(self):
        self.order['status'] = {'value': 'cancelled'}
        self.port.action_refresh()
        self.assertEqual(self.port.state, 'cancelled')
        self.order.update(id='case-121', status={'value': 'draft'})
        replacement = self.Phone.create({'phone': self.phone, 'lookup_sid': 'case-121'})
        replacement.action_refresh()
        self.assertEqual(replacement.carrier_id, 'case-121')
        self.assertEqual(self.port.carrier_id, 'case-120')
        self.assertEqual(self.port.event_ids.state, 'cancelled')
        replacement.flush(['reserved_phone'])
        with mute_logger('odoo.sql_db'), self.assertRaises(UniqueViolation), self.env.cr.savepoint():
            self.Phone.create({'phone': self.phone}).flush(['reserved_phone'])

    def test_replacement_filters_only_confirmed_cancellations(self):
        self.order['status'] = {'value': 'cancelled'}
        self.port.action_refresh()
        previous = self.port
        self.port = self.Phone.create({'phone': self.phone})
        self.port.action_refresh()
        self.assertFalse(self.port.carrier_id)
        self.port.lookup_sid = previous.carrier_id
        with self.assertRaisesRegex(UserError, 'already tracked'):
            self.port.action_refresh()
        self.port.lookup_sid = False
        self.port.action_portability()
        self.enable()
        for status in ({'value': 'draft'}, {'value': 'cancel-pending'}, {'value': 'cancelled', 'error': 'stale'}):
            with patch.dict(self.order, status=status), self.assertRaises(UserError):
                self.reviewed().action_create_draft()
        self.assertNotIn(('POST', 'porting_orders'), self.api)
        self.reviewed().action_create_draft()
        reference = self.port.request_ref

        def provider(method, path, **params):
            if (method, path) == ('POST', 'porting_orders'):
                self.order.update(id='case-121', status={'value': 'draft'})
            return self.provider(method, path, **params)

        with patch.object(type(self.settings), '_telnyx_api_request', side_effect=provider):
            self.port._send_once(reference, 'draft', {'phone_numbers': [self.phone], 'customer_reference': reference})
        self.assertEqual(self.api.count(('POST', 'porting_orders')), 1)
        self.assertEqual(self.port.carrier_id, 'case-121')
        self.assertEqual(previous.carrier_id, 'case-120')
        self.assertEqual(previous.event_ids.state, 'cancelled')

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
        number = self.env['connect.telnyx.number'].with_context(no_telnyx_create=True).create({
            'phone_number': self.phone, 'sid': 'owned-port', 'routing_company_id': self.env.company.id,
            'destination': 'user', 'user': self.employee.id})
        self.port.action_check_route()
        self.assertEqual(self.port.route, 'ready')
        self.employee.user.active = False
        self.port.action_check_route()
        self.assertEqual(self.port.route, 'local')
        assistant = self.env['connect.telnyx.ai_assistant'].with_context(skip_telnyx_ai_sync=True).create({
            'name': 'Port assistant', 'instructions': 'Help callers.', 'sid': 'assistant-test'})
        number.write({'destination': 'ai_assistant', 'ai_assistant': assistant.id})
        self.port.action_check_route()
        self.assertEqual(self.port.route, 'ready')
        assistant.active = False
        self.port.action_check_route()
        self.assertEqual(self.port.route, 'local')
        self.assertTrue(all(method == 'GET' for method, _ in self.api))

    def enable(self):
        self.settings.set_param('telnyx_allow_orders', True)
        self.settings.set_param('telnyx_allow_ports', True)
        compat.invalidate_recordset(self.port)

    def reviewed(self, task=None):
        return self.port.with_context(port_review=self.port._review_token(), port_task=task)

    def form(self, task):
        action = self.reviewed(task).action_change()
        return self.env[action['res_model']].with_user(self.admin).browse(action['res_id'])

    def test_portability_and_draft_reject_errors_inside_rows(self):
        self.exists = False
        for error in ({'error': 'uncertain'}, {'errors': ['uncertain']}):
            with patch.dict(self.check, error), self.assertRaises(UserError):
                self.port.action_portability()
            self.assertFalse(self.port.available)
        self.port.action_portability()
        self.enable()
        self.reviewed().action_create_draft()
        reference = self.port.request_ref
        data = {'phone_numbers': [self.phone], 'customer_reference': reference}
        self.order['errors'] = ['uncertain']
        with self.assertRaises(UserError):
            self.port._send_once(reference, 'draft', data)
        self.assertEqual(self.port.pending, 'draft')
        self.assertFalse(self.port.carrier_id)
        with self.assertRaises(UserError):
            self.port.action_refresh()
        self.order.pop('errors')
        self.port.action_refresh()
        self.assertEqual(self.port.carrier_id, 'case-120')
        self.assertFalse(self.port.pending)
        self.assertEqual(self.api.count(('POST', 'porting_orders')), 1)

    def test_create_once_and_recover_missing_draft_response(self):
        self.exists = False
        self.port.action_portability()
        with self.assertRaises(UserError):
            self.reviewed().action_create_draft()
        self.enable()
        self.reviewed().action_create_draft()
        with self.assertRaises(UserError):
            self.reviewed().action_create_draft()
        reference = self.port.request_ref
        data = {'phone_numbers': [self.phone], 'customer_reference': reference}
        self.port._send_once(reference, 'draft', data)
        self.port._send_once(reference, 'draft', data)
        self.assertEqual(self.api.count(('POST', 'porting_orders')), 1)
        self.assertEqual(self.port.state, 'draft')
        self.assertFalse(self.port.pending)
        self.port._update(pending='draft', request_ref=reference, carrier_id=False)
        self.port.action_refresh()
        self.assertFalse(self.port.pending)
        self.assertEqual(self.port.carrier_id, 'case-120')
        self.assertEqual(self.api.count(('POST', 'porting_orders')), 1)

    def test_carrier_change_requires_fresh_review_and_two_switches(self):
        self.order.update(requirements_met=True, requirements=[])
        self.port.action_refresh()
        self.settings.set_param('telnyx_allow_orders', True)
        with self.assertRaises(UserError):
            self.reviewed().action_submit_port()
        self.enable()
        previous = self.reviewed()
        self.order['status']['value'] = 'exception'
        with self.assertRaises(UserError):
            previous.action_submit_port()
        self.port.action_refresh()
        with self.assertRaises(UserError):
            previous.action_submit_port()
        self.reviewed().action_submit_port()
        self.assertEqual(self.port.pending, 'submit')
        self.port._send_once(self.port.request_ref, 'submit', {})
        self.assertEqual(self.port.state, 'in-process')
        self.assertFalse(self.port.pending)
        with self.assertRaises(UserError):
            self.reviewed().action_submit_port()
        self.assertEqual(self.api.count(('POST', 'porting_orders/case-120/actions/confirm')), 1)

    def _stage_subscriber(self):
        self.enable()
        self.port.action_refresh()
        wizard = self.form('subscriber')
        wizard.write({
            'entity': 'Workshop', 'signer': 'Sam Jones', 'billing_phone': self.phone,
            'account_number': 'ACC-123', 'street': '10 Bridge Road', 'city': 'London',
            'region': 'Greater London', 'postal_code': 'SE1 2AB', 'country_id': self.env.ref('base.uk').id,
        })
        payload = wizard._payload()
        wizard.action_send()
        self.assertFalse(wizard.exists())
        self.assertEqual(self.port.pending, 'subscriber')
        return payload

    def test_newer_port_order_with_stale_postcode_needs_review(self):
        self.order['end_user']['location'] = {'postal_code': 'SE1 2AA'}
        payload = self._stage_subscriber()

        def stale(method, path, **kwargs):
            result = self.provider(method, path, **kwargs)
            if method == 'PATCH':
                result['data']['updated_at'] = '2026-03-20T14:01:00Z'
                result['data']['end_user']['location']['postal_code'] = 'SE1 2AA'
            return result

        with patch.object(type(self.settings), '_telnyx_api_request', side_effect=stale):
            with self.assertRaises(UserError):
                self.port._send_once(self.port.request_ref, 'subscriber', payload)
        self.assertEqual(self.port.pending, 'subscriber')
        self.assertTrue(self.port.request_ref)
        self.assertEqual(self.api.count(('PATCH', 'porting_orders/case-120')), 1)

    def test_matching_port_subscriber_details_can_include_carrier_fields(self):
        payload = self._stage_subscriber()

        def confirmed(method, path, **kwargs):
            result = self.provider(method, path, **kwargs)
            if method == 'PATCH':
                result['data']['end_user']['admin']['id'] = 'provider-admin'
            return result

        with patch.object(type(self.settings), '_telnyx_api_request', side_effect=confirmed):
            self.port._send_once(self.port.request_ref, 'subscriber', payload)
        self.assertFalse(self.port.pending)
        self.assertEqual(self.api.count(('PATCH', 'porting_orders/case-120')), 1)

    def _check_conflicting_port_receipt(self, task):
        self.enable()
        self.port.action_refresh()
        wizard = self.form(task)
        if task == 'reply':
            wizard.body = 'Please check the invoice.'
        else:
            wizard.document = b'JVBERi0xLjQ='
        payload = wizard._payload()
        wizard.action_send()
        reference = self.port.request_ref

        def conflict(method, path, **kwargs):
            result = self.provider(method, path, **kwargs)
            if method == 'POST':
                result['errors'] = [{'code': 'unconfirmed'}]
            return result

        with patch.object(type(self.settings), '_telnyx_api_request', side_effect=conflict):
            with self.assertRaises(UserError):
                self.port._send_once(reference, task, payload)
        self.assertEqual(self.port.pending, task)
        self.assertEqual(self.port.request_ref, reference)
        self.assertFalse(self.port.staged_loa or self.port.staged_invoice)
        self.assertFalse(any(label.startswith('Verified') for label in self.port.event_ids.mapped('label')))
        with self.assertRaises(UserError):
            self.port._stage(task, payload)
        self.assertEqual(sum(method == 'POST' for method, path in self.api), 1)

    def test_unconfirmed_authorization_needs_review(self):
        self._check_conflicting_port_receipt('loa')

    def test_unconfirmed_invoice_needs_review(self):
        self._check_conflicting_port_receipt('invoice')

    def test_unconfirmed_reply_needs_review(self):
        self._check_conflicting_port_receipt('reply')

    def test_preflight_change_does_not_leave_an_unsent_reply_pending(self):
        self.enable()
        self.port.action_refresh()
        wizard = self.form('reply')
        wizard.body = 'Please check the cutover'
        payload = wizard._payload()
        wizard.action_send()
        self.order['status']['value'] = 'exception'
        self.port._send_once(self.port.request_ref, 'reply', payload)
        self.assertNotIn(('POST', 'porting_orders/case-120/comments'), self.api)
        self.assertFalse(self.port.pending or self.port.request_ref or self.port.request_digest)
        self.port.action_refresh()
        self.assertTrue(self.form('reply').can_send)

    def test_neutralization_removes_unsubmitted_port_documents(self):
        self.enable()
        self.port.action_refresh()
        wizard = self.form('loa')
        wizard.document = b'JVBERi0xLjQ='
        settings = self.env['connect.settings'].sudo().search([], limit=1)
        settings.write({'telnyx_lookup_access': 'user', 'telnyx_lookup_cnam': True})
        settings._store_lookup_page({'date': '2026-01-10', 'checks': {}})
        self.env['base'].flush()
        self.env.cr.execute((Path(__file__).parents[1] / 'data' / 'neutralize.sql').read_text())
        self.env.cache.invalidate()
        self.assertFalse(wizard.exists())
        self.assertTrue(self.port.exists())
        self.assertFalse(settings.telnyx_lookup_access or settings.telnyx_lookup_cnam or settings.telnyx_lookup_book)
        self.assertEqual(settings.telnyx_lookup_limit, 20)

    def test_documents_and_windows(self):
        self.enable()
        self.port.action_refresh()
        wiz = self.form('loa')
        with self.assertRaises(AccessError):
            wiz.write({'task': 'date'})
        wiz.document = b'JVBERi0xLjQ='
        upload = wiz._payload()
        wiz.action_send()
        self.assertFalse(wiz.exists())
        self.port._send_once(self.port.request_ref, 'loa', upload)
        self.assertEqual(self.port.staged_loa, 'doc-1')
        self.assertFalse(self.port.loa_ref)
        self.reviewed().action_link_documents()
        self.port._send_once(self.port.request_ref, 'attach', {'documents': {'loa': 'doc-1'}})
        self.assertEqual(self.port.loa_ref, 'doc-1')
        self.assertFalse(self.port.staged_loa)
        wiz = self.form('date')
        self.assertTrue(wiz.overview)
        wiz.cutover = self.date + timedelta(days=1)
        with self.assertRaises(UserError):
            wiz.action_send()
        wiz.cutover = self.date
        payload = wiz._payload()
        wiz.action_send()
        self.port._send_once(self.port.request_ref, 'date', payload)
        self.assertEqual(self.port.requested_at, self.date)
        self.assertFalse(self.port.confirmed_at)

    def test_comments_are_transient_and_order_bound(self):
        self.port.action_refresh()
        self.comments = [{'body': 'Sensitive note', 'porting_order_id': 'case-120',
                          'user_type': 'admin', 'created_at': '2026-03-20T14:00:00Z'}]
        wiz = self.form('reply')
        self.assertIn('Sensitive note', wiz.overview)
        self.assertFalse(wiz.can_send)
        self.enable()
        wiz = self.form('reply')
        wiz.body = 'Please review the invoice'
        payload = wiz._payload()
        wiz.action_send()
        self.port._send_once(self.port.request_ref, 'reply', payload)
        self.assertFalse(self.port.pending)
        self.assertNotIn('invoice', ' '.join(self.port.event_ids.mapped('label')))
        self.comments[0]['porting_order_id'] = 'different'
        with self.assertRaises(UserError):
            self.form('reply').overview
