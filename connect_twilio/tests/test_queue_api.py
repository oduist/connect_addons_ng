from unittest.mock import patch
from uuid import uuid4
from xml.etree import ElementTree

from odoo.addons.connect.system_parameters import set_system_param
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import tagged
from twilio.rest import Client

from .common import TwilioTestCommon, response


@tagged('at_install', '-post_install')
class TestQueueAPI(TwilioTestCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.account = 'AC' + uuid4().hex
        cls.sid = 'QU' + uuid4().hex
        cls.caller = 'CA' + uuid4().hex
        set_system_param(cls.env, 'connect.api_url', 'https://calls.example.org/')
        settings = cls.env['connect.settings'].sudo()
        settings.invalidate_model(['api_url'])
        for key, value in {
            'account_sid': cls.account, 'auth_token': 'local_test_token', 'twilio_auto_sync': False,
            'twilio_verify_requests': True, 'twilio_queue_management': False,
        }.items():
            settings.set_param(key, value)
        cls.settings = settings.search([], limit=1)
        cls.operator = cls._create_connect_user('tw_queue_agent')
        cls.queue = cls.env['connect.twilio.queue'].create({
            'name': 'Accounts', 'agents': [(4, cls.operator.id)]})
        cls.data = dict(AccountSid=cls.account, QueueSid=cls.sid, CallSid=cls.caller, QueuePosition='2')
        cls.row = dict(sid=cls.sid, account_sid=cls.account, friendly_name=cls.queue.name,
                       current_size=0, max_size=1000, average_wait_time=12)
        cls.member = dict(call_sid=cls.caller, queue_sid=cls.sid, position=2, wait_time=7)
        cls.apps = cls.env['connect.twilio.twiml']

    def setUp(self):
        super().setUp()
        self.client = Client(self.account, 'local_test_token')
        self.http = self.startPatcher(patch.object(self.client.http_client, 'request'))
        self.startPatcher(patch.object(type(self.settings), 'get_client', return_value=self.client))
        self.startPatcher(patch.object(type(self.env['connect.twilio.queue.entry']), '_after_commit',
                                      lambda rec, method, *args: method(rec, *args)))

    def _app(self, text):
        return self.apps.create({'name': text, 'twiml': '<Response><Say>%s</Say></Response>' % text})

    def test_inventory_and_link_never_change_twilio(self):
        self.http.side_effect = [response({'queues': [self.row]}), response(self.row)]
        self.settings.action_twilio_list_queues()
        self.assertIn(self.sid, self.settings.twilio_queue_inventory)
        self.assertFalse(self.queue.sid)
        self.queue.twilio_queue_lookup = self.sid
        self.queue.action_twilio_refresh_queue()
        self.assertEqual(self.queue.sid, self.sid)
        self.assertEqual(self.queue.twilio_queue_limit, 1000)
        self.assertEqual(self.queue.twilio_queue_average, 12)
        self.assertEqual([x.args[0] for x in self.http.call_args_list], ['GET', 'GET'])
        self.queue.action_twilio_detach_queue()
        self.assertFalse(self.queue.sid)
        self.assertEqual(self.http.call_count, 2)

    def test_no_incomplete_create_or_wrong_account(self):
        self.settings.twilio_queue_management = True
        self.http.side_effect = [
            response({'queues': [self.row]}),
            response({'queues': [], 'next_page_uri': '/2010-04-01/Accounts/%s/Queues.json?Page=1' % self.account}),
            TimeoutError('example token'), response(dict(self.row, account_sid='AC' + uuid4().hex)),
            response(dict(self.row, friendly_name='Someone else'))]
        for _ in range(2):
            with self.assertRaises(UserError):
                self.queue.action_twilio_create_queue()
        self.queue.twilio_queue_lookup = self.sid
        for _ in range(2):
            with self.assertRaises(UserError):
                self.queue.action_twilio_refresh_queue()
        self.assertFalse(self.queue.sid)
        self.assertTrue(all(x.args[0] == 'GET' for x in self.http.call_args_list))

    def test_create_update_delete_and_preserve_local_journal(self):
        with self.assertRaises(AccessError):
            self.queue.action_twilio_create_queue()
        self.settings.twilio_queue_management = True
        self.queue.twilio_queue_capacity = 10
        created = dict(self.row, max_size=10)
        updated = dict(created, max_size=12, friendly_name='Support')
        self.http.side_effect = [response({'queues': []}), response(created, 201),
                                 response(created), response(updated), response(updated), response(status=204)]
        self.queue.action_twilio_create_queue()
        self.assertEqual(self.http.call_args.kwargs['data']['MaxSize'], 10)
        self.assertEqual(self.queue.twilio_queue_limit, 10)
        with self.assertRaises(ValidationError):
            self.queue.name = 'Skip remote validation'
        self.queue.write({'twilio_queue_rename': 'Support', 'twilio_queue_capacity': 12})
        self.queue.action_twilio_update_queue()
        self.assertEqual(self.queue.name, 'Support')
        self.assertEqual(self.queue.twilio_queue_limit, 12)
        self.queue._finish(dict(self.data, QueueResult='hangup'))
        self.queue.action_twilio_delete_queue()
        self.assertEqual(self.http.call_args.args[0], 'DELETE')
        self.assertFalse(self.queue.sid)
        self.assertEqual(self.queue.entry_ids.result, 'hangup')

    def test_empty_and_route_guards(self):
        self.settings.twilio_queue_management = True
        self.queue._wait(self.data)
        self.http.return_value = response(self.row)
        with self.assertRaises(UserError):
            self.queue.action_twilio_delete_queue()
        with self.assertRaises(UserError):
            self.queue.action_twilio_detach_queue()
        self.queue._finish(dict(self.data, QueueResult='hangup'))
        self.http.return_value = response(dict(self.row, current_size=4))
        self.queue.twilio_queue_capacity = 3
        with self.assertRaises(UserError):
            self.queue.action_twilio_update_queue()
        self.http.return_value = response(self.row)
        self.env['connect.twilio.number'].create({
            'phone_number': '+12025550129', 'destination': 'queue', 'queue': self.queue.id})
        with self.assertRaises(UserError):
            self.queue.action_twilio_delete_queue()
        self.assertTrue(all(x.args[0] == 'GET' for x in self.http.call_args_list))

    def test_queue_and_member_bindings(self):
        entry = self.queue._entry(self.data)
        with self.assertRaises(AccessError):
            self.queue._wait(dict(self.data, QueueSid='QU' + uuid4().hex))
        self.http.side_effect = [
            response(self.row), response({'queue_members': [self.member]}), response(self.row),
            response(dict(self.member, call_sid='CA' + uuid4().hex)), response(self.row), response(self.member)]
        self.queue.action_twilio_members()
        self.assertIn(self.caller, self.queue.twilio_queue_members)
        with self.assertRaises(UserError):
            entry.action_twilio_check_member()
        entry.action_twilio_check_member()
        self.assertEqual((entry.position, entry.wait_seconds), (2, 7))
        self.settings.account_sid = 'AC' + uuid4().hex
        self.assertIn('Hangup', self.queue.render())
        with self.assertRaises(ValidationError):
            self.queue.action_twilio_refresh_queue()
        self.assertEqual(self.http.call_count, 6)

    def test_keypad_exit_and_late_answer(self):
        self.queue.write({'exit_digit': '0', 'exit_app': self._app('Keypad exit').id})
        gather = ElementTree.fromstring(self.queue._wait(self.data)).find('Gather')
        self.assertEqual(gather.get('numDigits'), '1')
        entry = self.queue._entry(self.data)
        self.assertTrue(gather.get('action').endswith('/digit/%s' % entry.id))
        self.assertNotIn('Leave', entry._digit(dict(self.data, Digits='9')))
        self.assertIn('Leave', entry._digit(dict(self.data, Digits='0')))
        self.assertIn('Leave', self.queue._wait(dict(self.data, QueuePosition='1')))
        leg = self.env['connect.channel'].create({'twilio_queue_entry_id': entry.id, 'status': 'ringing'})
        self.assertIn('Hangup', entry._answer(dict(CallSid='CA' + uuid4().hex), leg))
        self.assertIn('Keypad exit', self.queue._finish(dict(self.data, QueueResult='leave')))
        self.assertEqual(entry.exit_reason, 'digit')
        self.http.assert_not_called()

    def test_timeout_and_full_queue_have_independent_routes(self):
        self.queue.write({'wait_limit': 20, 'timeout_app': self._app('Wait expired').id,
                          'overflow_app': self._app('Full queue').id})
        xml = self.queue._wait(dict(self.data, QueueTime='18'))
        self.assertEqual(ElementTree.fromstring(xml).find('Pause').get('length'), '2')
        self.assertIn('Leave', self.queue._wait(dict(self.data, QueueTime='20', QueuePosition='1')))
        self.assertIn('Wait expired', self.queue._finish(dict(self.data, QueueResult='leave')))
        entry = self.queue._entry(self.data)
        self.assertEqual((entry.wait_seconds, entry.exit_reason, entry.result), (20, 'timeout', 'leave'))
        self.assertIn('Full queue', self.queue._finish({
            'AccountSid': self.account, 'CallSid': 'CA' + uuid4().hex, 'QueueResult': 'queue-full'}))
        self.assertEqual(len(self.queue.entry_ids), 2)
        self.http.assert_not_called()

    def test_remote_exit_always_uses_the_original_member(self):
        self.queue.exit_app = self._app('Manual exit')
        self.settings.twilio_queue_management = True
        entry = self.queue._entry(self.data)
        self.http.side_effect = [response(self.row), response(self.member), response(self.row), response(self.member)]
        entry.action_twilio_redirect_member()
        self.assertEqual(self.http.call_args.args[0], 'POST')
        self.assertTrue(self.http.call_args.args[1].endswith('/Members/%s.json' % self.caller))
        url = self.http.call_args.kwargs['data']['Url']
        self.assertIn('/queue/%s/redirect/%s' % (self.queue.id, entry.id), url)
        self.assertIn('Hangup', entry._redirect(dict(self.data, CallSid='CA' + uuid4().hex)))
        with self.assertRaises(UserError):
            entry.action_twilio_redirect_member()
        self.queue._finish(dict(self.data, QueueResult='redirected'))
        self.assertIn('Manual exit', entry._redirect(self.data))
        self.assertEqual(self.http.call_count, 4)

    def test_redirect_timeout_uses_following_wait_not_a_second_post(self):
        self.queue.exit_app = self._app('Fallback')
        self.settings.twilio_queue_management = True
        entry = self.queue._entry(self.data)
        self.http.side_effect = [response(self.row), response(self.member), response(self.row), TimeoutError()]
        entry.action_twilio_redirect_member()
        self.assertTrue(entry.dispatch_error)
        self.assertIn('Leave', self.queue._wait(self.data))
        self.assertIn('Fallback', self.queue._finish(dict(self.data, QueueResult='leave')))
        self.assertEqual(self.http.call_count, 4)

    def test_operator_reads_only_the_journal(self):
        self.settings.twilio_queue_management = True
        queue = self.queue.with_user(self.operator.user)
        entry = self.queue._entry(self.data).with_user(self.operator.user)
        for action in (queue.action_twilio_members, queue.action_twilio_create_queue,
                       queue.action_twilio_update_queue, queue.action_twilio_delete_queue,
                       queue.action_twilio_detach_queue, queue.action_twilio_refresh_queue,
                       entry.action_twilio_check_member, entry.action_twilio_redirect_member):
            with self.assertRaises(AccessError):
                action()
        with self.assertRaises(AccessError):
            queue.read(['twilio_queue_members'])
        with self.assertRaises(AccessError):
            self.queue.sid = self.sid
        self.http.assert_not_called()
