from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from uuid import uuid4
from xml.etree import ElementTree

from odoo import fields, release
from odoo.exceptions import AccessError
from odoo.tests import tagged
from odoo.tools import mute_logger
from twilio.rest import Client

from .common import TwilioTestCommon, response


@tagged('at_install', '-post_install')
class TestQueue(TwilioTestCommon):
    def setUp(self):
        super().setUp()
        self.client = MagicMock()
        self.account = 'AC' + uuid4().hex
        self.sids = ['CA' + uuid4().hex for _ in range(10)]
        self.env['connect.settings'].sudo().set_param('account_sid', self.account)
        self.env['connect.settings'].sudo().set_param('twilio_verify_requests', True)
        self.startPatcher(patch.object(type(self.env['connect.settings']), 'get_client', return_value=self.client))
        self.domain = self.env['connect.twilio.domain'].with_context(no_twilio_create=True).create({
            'friendly_name': 'Queue test', 'subdomain': 'queuetest'})
        self.alice = self._create_connect_user('queue_alice', username='aliceq', domain=self.domain.id,
                                               client_enabled=True)
        self.bob = self._create_connect_user('queue_bob', username='bobq', domain=self.domain.id,
                                             client_enabled=True)
        self.queue = self.env['connect.twilio.queue'].create({
            'name': 'Sales & Service', 'agents': [(6, 0, (self.alice | self.bob).ids)], 'record_calls': True})
        self.data = {'AccountSid': self.account, 'CallSid': 'CAcaller', 'QueueSid': 'QUtest', 'QueuePosition': '1',
                     'From': '+12025550129'}
        self.client.queues.return_value.members.return_value.fetch.return_value = SimpleNamespace(
            queue_sid='QUtest', call_sid='CAcaller', position=1, wait_time=2)
        self.client.calls.create.side_effect = [
            SimpleNamespace(sid=sid, account_sid=self.account) for sid in self.sids]
        # TransactionCase does not commit. Run each reserved operation inline.
        self.startPatcher(patch.object(type(self.env['connect.twilio.queue.entry']), '_after_commit',
                                      lambda rec, method, *args: method(rec, *args)))

    def test_sdk_agent_call_uses_the_reserved_callback_urls(self):
        self.queue.agents = self.alice
        client = Client(self.account, 'fixture')
        with patch.object(type(self.env['connect.settings']), 'get_client', return_value=client), \
                patch.object(client.http_client, 'request', return_value=response({
                    'account_sid': self.account, 'sid': self.sids[0], 'status': 'queued'}, 201)) as http:
            self.queue._wait(self.data)
        leg = self.queue._entry(self.data).channel_ids
        self.assertEqual(leg.sid, self.sids[0])
        http.assert_called_once()
        data = http.call_args.kwargs['data']
        self.assertEqual(data['Url'], self.queue._url('answer/%s' % leg.id))
        self.assertEqual(data['StatusCallback'], self.queue._url('leg_status/%s' % leg.id))
        self.assertEqual(int(data['Timeout']), self.queue.ring_timeout)
        self.assertNotIn('Twiml', data)

    def test_browser_agent_without_signing_key_during_setup(self):
        self.env['connect.settings'].sudo().set_param('twilio_api_secret', False)
        with patch('odoo.addons.connect_twilio.models.user.AccessToken') as token:
            self.assertEqual(self.alice.with_user(self.alice.user).get_client_token(), {'token': False})
            token.assert_not_called()

    def test_number_extension_and_fifo(self):
        number = self.env['connect.twilio.number'].create({
            'phone_number': '+12025550120', 'destination': 'queue', 'queue': self.queue.id})
        exten = self.env['connect.twilio.exten'].create({
            'number': '7373', 'model': self.queue._name, 'res_id': self.queue.id})
        self.assertEqual(self.queue.exten, exten)
        for xml in (number.render(), exten.render()):
            enqueue = ElementTree.fromstring(xml).find('Enqueue')
            self.assertEqual(enqueue.text, self.queue.name)
            self.assertEqual(enqueue.get('waitUrl'), self.queue.wait_url)
            self.assertEqual(enqueue.get('action'), self.queue.action_url)
        self.queue._wait(dict(self.data, CallSid='CAsecond', QueuePosition='2'))
        self.client.calls.create.assert_not_called()
        for _ in range(2):
            self.assertIn('Pause', self.queue._wait(self.data))
        self.assertEqual(self.client.calls.create.call_count, 2)
        entry = self.queue._entry(self.data)
        self.assertEqual(entry.attempts, 1)
        self.assertEqual(len(entry.channel_ids), 2)
        self.assertEqual(set(entry.channel_ids.mapped('parent_sid')), {'CAcaller'})
        self.assertEqual(set(entry.channel_ids.mapped('to')), {
            'client:' + agent.get_client_identity() for agent in (self.alice, self.bob)})
        answer = entry._answer({'CallSid': self.sids[1]})
        dial = ElementTree.fromstring(answer).find('Dial')
        self.assertEqual(dial.get('record'), 'record-from-answer')
        self.assertTrue(dial.get('recordingStatusCallback').endswith('/recordingstatus#rp=ct,rt,5xx&rc=2'))
        self.assertEqual(dial.find('Queue').text, self.queue.name)
        self.assertIn('Hangup', entry._answer({'CallSid': self.sids[0]}))
        entry._bridge(dict(self.data, DequeingCallSid=self.sids[1], QueueTime='6'))
        self.assertEqual(entry.assigned_agent_id, self.bob)
        self.client.calls.assert_called_once_with(self.sids[0])
        self.client.calls.return_value.update.assert_called_once_with(status='canceled')
        self.queue._finish(dict(self.data, QueueResult='bridged', QueueTime='6'))
        self.queue._finish(dict(self.data, QueueResult='hangup'))
        self.assertEqual(entry.result, 'bridged')
        self.assertIn('Hangup', self.queue._wait(self.data))
        self.assertEqual(self.client.calls.create.call_count, 2)

    def test_agent_sees_the_extension_of_a_colleague(self):
        self.queue.agents = self.alice
        self.env['connect.twilio.exten'].create({'number': '7374'})
        self.queue._wait(dict(self.data, From='+7374'))
        self.assertEqual(self.queue._entry(self.data).channel_ids.caller, '7374')
        self.assertEqual(self.client.calls.create.call_args.kwargs['from_'], '7374')
        self.assertEqual(self.client.calls.create.call_args.kwargs['to'],
                         'client:%s?From=7374' % self.alice.get_client_identity())

    def test_whatsapp_caller_reaches_an_agent_over_a_voice_leg(self):
        self.queue.agents = self.alice
        self.queue._wait(dict(self.data, From='whatsapp:+12025550129'))
        options = self.client.calls.create.call_args.kwargs
        endpoint = 'client:' + self.alice.get_client_identity()
        self.assertEqual(options['from_'], '+12025550129')
        self.assertEqual(options['to'], endpoint + '?From=whatsapp%3A%2B12025550129')
        entry = self.queue._entry(self.data)
        leg = entry.channel_ids
        entry._leg_status(leg, {
            'AccountSid': self.account, 'CallSid': leg.sid, 'CallStatus': 'ringing', 'Direction': 'outbound-api',
            'Caller': '+12025550129', 'Called': options['to'], 'To': options['to']})
        self.assertEqual((leg.status, leg.to, leg.called), ('ringing', endpoint, endpoint))

    def _inbound(self, sid, status='ringing'):
        self.env['connect.call'].on_call_status(dict(
            self.data, CallSid=sid, Caller=self.data['From'], Called='+12025550120',
            To='+12025550120', Direction='inbound', CallStatus=status))

    def test_next_caller_takes_the_answering_agent(self):
        second = dict(self.data, CallSid='CAsecond', QueuePosition='2')
        for sid in ('CAcaller', 'CAsecond'):
            self._inbound(sid)
        self.queue._wait(second)
        self.queue._wait(self.data)
        first = self.queue._entry(self.data)
        leg = first.channel_ids.filtered(lambda c: c.sid == self.sids[1])
        self.assertIn('Queue', first._answer({'CallSid': self.sids[1]}))
        # The reserved caller hangs up before Twilio runs the dial, so the
        # agent dequeues the next caller through the first caller's URL.
        self._inbound('CAcaller', 'completed')
        xml = first._bridge(dict(second, DequeingCallSid=self.sids[1], QueueTime='9'))
        self.assertNotIn('Hangup', xml)
        entry = self.queue._entry(second)
        channels = self.env['connect.channel']
        self.assertFalse(first.connected_at)
        self.assertFalse(first.reserved_sid)
        self.assertEqual(entry.assigned_agent_id, self.bob)
        self.assertEqual(entry.reserved_sid, self.sids[1])
        self.assertEqual(entry.wait_seconds, 9)
        self.assertEqual(leg.twilio_queue_entry_id, entry)
        self.assertEqual(leg.parent_sid, 'CAsecond')
        self.assertEqual(leg.status, 'in-progress')
        self.assertEqual(leg.call, channels.search([('sid', '=', 'CAsecond')]).call)
        self.assertNotEqual(leg.call, channels.search([('sid', '=', 'CAcaller')]).call)
        self.assertNotIn(leg, first.channel_ids)
        # A repeated request must not move or reconnect anything.
        first._bridge(dict(second, DequeingCallSid=self.sids[1]))
        self.assertEqual(entry.wait_seconds, 9)

    def test_round_robin_and_unknown_outcome(self):
        self.queue.strategy = 'round_robin'
        self.queue._wait(self.data)
        entry = self.queue._entry(self.data)
        self.assertEqual(entry.channel_ids.called_pbx_user, self.alice)
        entry.channel_ids.status = 'busy'
        entry.last_attempt = fields.Datetime.now() - timedelta(minutes=1)
        self.queue._wait(self.data)
        self.assertEqual(entry.channel_ids.sorted('id')[-1].called_pbx_user, self.bob)
        entry.channel_ids.write({'status': 'failed'})
        self.client.calls.create.side_effect = TimeoutError()
        # The unconfirmed call can ring until the timeout. Do not repeat
        # it inside the margin that follows.
        for seconds in (60, 30):
            entry.last_attempt = fields.Datetime.now() - timedelta(seconds=seconds)
            self.queue._wait(self.data)
        lost = entry.channel_ids.sorted('id')[-1]
        self.assertEqual(entry.attempts, 3)
        self.assertEqual(entry.dispatch_error, 'unknown')
        self.assertEqual(lost.status, 'queued')
        # Past the margin the caller must not stay on hold forever.
        self.client.calls.create.side_effect = [SimpleNamespace(sid=self.sids[5], account_sid=self.account)]
        entry.last_attempt = fields.Datetime.now() - timedelta(minutes=1)
        self.queue._wait(self.data)
        self.assertEqual(lost.status, 'failed')
        self.assertEqual(entry.attempts, 4)
        self.assertFalse(entry.dispatch_error)
        self.assertEqual(entry.channel_ids.sorted('id')[-1].sid, self.sids[5])
        self.client.calls.return_value.update.assert_not_called()

    def test_lost_final_callback_does_not_hold_the_caller(self):
        self.queue.strategy = 'round_robin'
        self._inbound('CAcaller')
        self.queue._wait(self.data)
        entry = self.queue._entry(self.data)
        leg = entry.channel_ids
        entry._leg_status(leg, self._ringing(leg))
        self.assertEqual(leg.status, 'ringing')
        entry.last_attempt = fields.Datetime.now() - timedelta(seconds=30)
        self.queue._wait(self.data)
        self.assertEqual(entry.attempts, 1)
        entry.last_attempt = fields.Datetime.now() - timedelta(minutes=1)
        self.queue._wait(self.data)
        self.assertEqual(leg.status, 'no-answer')
        self.client.calls.assert_called_once_with(self.sids[0])
        self.client.calls.return_value.update.assert_called_once_with(status='canceled')
        self.assertEqual(entry.attempts, 2)
        self.assertEqual(entry.channel_ids.sorted('id')[-1].sid, self.sids[1])

    @mute_logger('odoo.addons.connect_twilio.models.queue')
    def test_duplicate_and_render_without_verification(self):
        duplicate = self.queue.copy()
        self.assertEqual(duplicate.name, 'Sales & Service (copy)')
        self.assertEqual(self.queue.copy().name, 'Sales & Service (copy 2)')
        self.assertEqual(duplicate.agents, self.queue.agents)
        self.assertFalse(duplicate.entry_ids)
        self.env['connect.settings'].sudo().set_param('twilio_verify_requests', False)
        xml = ElementTree.fromstring(self.queue.render())
        self.assertIsNone(xml.find('Enqueue'))
        self.assertIsNotNone(xml.find('Say'))
        self.assertIsNotNone(xml.find('Hangup'))

    def test_ivr_choice_renders_the_queue_as_the_webhook_user(self):
        exten = self.env['connect.twilio.exten'].create({
            'number': '7374', 'model': self.queue._name, 'res_id': self.queue.id})
        webhook = self.env.ref('connect.user_connect_webhook')
        with self.assertRaises(AccessError):
            self.queue.with_user(webhook).read(['name'])
        # A call flow choice renders its extension without elevation.
        enqueue = ElementTree.fromstring(exten.with_user(webhook).render()).find('Enqueue')
        self.assertEqual(enqueue.text, self.queue.name)
        self.assertEqual(enqueue.get('waitUrl'), self.queue.wait_url)

    def test_full_queue_and_longest_idle(self):
        self.queue.strategy = 'longest_idle'
        self.queue._finish(dict(self.data, QueueResult='queue-full'))
        self.assertEqual(self.queue.entry_ids.result, 'queue-full')
        self.client.calls.create.assert_not_called()
        self.queue.entry_ids.write({'assigned_agent_id': self.alice.id, 'connected_at': fields.Datetime.now()})
        self.queue._wait(dict(self.data, CallSid='CAsecond'))
        self.assertEqual(self.queue.entry_ids.channel_ids.called_pbx_user, self.bob)
        self.queue._finish(dict(self.data, CallSid='CAsecond', QueueResult='hangup'))
        self.client.calls.return_value.update.assert_called_once_with(status='canceled')

    def test_user_rules_and_admin(self):
        alice = self.alice.user
        field = 'group_ids' if release.version_info[0] >= 19 else 'groups_id'
        alice.write({field: [(4, self.env.ref('connect.group_user').id)]})
        other = self.env['connect.twilio.queue'].create({'name': 'Private', 'agents': [(4, self.bob.id)]})
        mine = self.queue._entry(self.data)
        theirs = other._entry(self.data)
        for allowed, denied in [(self.queue, other), (mine, theirs)]:
            records = allowed | denied
            self.assertEqual(records.with_user(alice).search([('id', 'in', records.ids)]), allowed)
            self.assertTrue(records.with_user(self.env.ref('base.user_admin')).has_access('write'))
            with self.assertRaises(AccessError):
                denied.with_user(alice).read()
            for op in ('write', 'create', 'unlink'):
                self.assertFalse(allowed.with_user(alice).has_access(op))
        for name in ('connect.twilio.message.event', 'connect.twilio.whatsapp.permission'):
            with self.assertRaises(AccessError):
                self.env[name].with_user(alice).search([])
        # Opening a journal row must not try to read the admin-only
        # channel back-link through the reverse one2many.
        row = mine.with_user(alice).read()[0]
        self.assertNotIn('channel_ids', row)
        self.assertEqual(row['caller_number'], self.data['From'])
        self.queue.agents = self.bob
        self.assertFalse(mine.with_user(alice).has_access('read'))
        self.assertFalse(self.queue.with_user(alice).has_access('read'))
        self.queue.agents = self.alice
        self.assertTrue(mine.with_user(alice).has_access('read'))
        self.assertTrue(self.queue.with_user(alice).has_access('read'))

    def test_sip_leg_status_before_rest_response_and_late_completion(self):
        agent = self._create_connect_user('queue_sip', username='sipq', domain=self.domain.id, sip_enabled=True)
        self.queue.agents = agent | self.alice
        self.env['connect.call'].on_call_status(dict(
            self.data, Caller=self.data['From'], Called='+12025550120', To='+12025550120',
            Direction='inbound', CallStatus='ringing'))
        with patch.object(type(self.env['connect.twilio.queue.entry']), '_after_commit'):
            self.queue._wait(self.data)
        entry = self.queue._entry(self.data)
        self.assertEqual(len(entry.channel_ids), 2)
        sip = entry.channel_ids.filtered(lambda leg: leg.to.startswith('sip:'))
        browser = entry.channel_ids - sip
        self.assertEqual(sip.to, 'sip:' + agent.uri)
        self.assertFalse(sip.sid)
        info = dict(CallSid=self.sids[2], Direction='outbound-api', To=sip.to,
                    Caller=self.data['From'], Called=sip.to, CallStatus='ringing', SequenceNumber='1')
        entry._leg_status(sip, info)
        entry._leg_status(sip, dict(info, SequenceNumber='0', CallStatus='initiated'))
        self.assertEqual(sip.sid, self.sids[2])
        self.assertEqual(sip.status, 'ringing')
        self.assertEqual(sip.call, sip.parent_channel.call)
        self.assertEqual(len(sip.call.channels), 3)
        self.assertIn('Queue', entry._answer(info, sip))
        self.assertIn('Hangup', entry._answer(dict(info, CallSid=self.sids[3]), browser))
        entry._bridge(dict(self.data, DequeingCallSid=self.sids[2]))
        entry._leg_status(sip, dict(info, SequenceNumber='2', CallStatus='completed'))
        entry._leg_status(browser, dict(info, CallSid=self.sids[3], Called=browser.to, To=browser.to,
                                        CallStatus='completed'))
        self.assertEqual(browser.status, 'canceled')
        self.assertEqual(sip.call.answered_user, agent.user)
        self.assertEqual(entry.assigned_agent_id, agent)

    def test_caller_left_before_answer(self):
        self.queue._wait(self.data)
        entry = self.queue._entry(self.data)
        self.client.queues.return_value.members.return_value.fetch.side_effect = Exception('Member gone')
        self.assertIn('Hangup', entry._answer({'CallSid': self.sids[0]}))
        self.client.queues.return_value.members.assert_called_once_with('CAcaller')
        self.assertFalse(entry.reserved_sid)

    def _ringing(self, leg):
        return dict(CallSid=self.sids[0], CallStatus='ringing', SequenceNumber='1', Called=leg.to, To=leg.to,
                    Direction='outbound-api', Caller=self.data['From'], AccountSid=self.account)

    def test_exit_during_create_cancels_once_even_without_final_callback(self):
        self.queue.agents = self.alice

        def abandon(**options):
            self.queue._finish(dict(self.data, QueueResult='hangup'))
            return SimpleNamespace(sid=self.sids[0], account_sid=self.account)

        self.client.calls.create.side_effect = abandon
        self.client.calls.return_value.update.return_value = SimpleNamespace(
            sid=self.sids[0], account_sid=self.account, status='canceled')
        self.queue._wait(self.data)
        entry = self.queue._entry(self.data)
        leg = entry.channel_ids
        self.assertEqual((entry.result, leg.sid, leg.status), ('hangup', self.sids[0], 'canceled'))
        self.assertTrue(leg.twilio_dispatched and leg.twilio_queue_cancel_requested)
        entry._dispatch(leg.id)
        entry._leg_status(leg, self._ringing(leg))
        entry._reconcile_legs()
        self.assertIn('Hangup', entry._answer(self._ringing(leg), leg))
        self.client.calls.create.assert_called_once()
        self.client.calls.assert_called_once_with(leg.sid)
        self.client.calls.return_value.update.assert_called_once_with(status='canceled')

    def test_timeout_then_exit_then_late_status_stops_ringing(self):
        self.queue.agents = self.alice
        self.client.calls.create.side_effect = TimeoutError()
        self.queue._wait(self.data)
        entry = self.queue._entry(self.data)
        leg = entry.channel_ids
        self.assertEqual(entry.dispatch_error, 'unknown')
        entry._dispatch(leg.id)
        self.queue._finish(dict(self.data, QueueResult='hangup'))
        self.client.calls.assert_not_called()
        for seq in ('1', '1', '2'):
            entry._leg_status(leg, dict(self._ringing(leg), SequenceNumber=seq))
        self.assertFalse(entry.dispatch_error)
        self.assertEqual(leg.sid, self.sids[0])
        self.client.calls.create.assert_called_once()
        self.client.calls.assert_called_once_with(leg.sid)
        self.client.calls.return_value.update.assert_called_once_with(status='canceled')

    def test_early_callback_resolves_lost_rest_response(self):
        self.queue.agents = self.alice

        def early_status(**options):
            entry = self.queue._entry(self.data)
            leg = entry.channel_ids
            entry._leg_status(leg, self._ringing(leg))
            raise TimeoutError()

        self.client.calls.create.side_effect = early_status
        self.queue._wait(self.data)
        entry = self.queue._entry(self.data)
        self.assertEqual(entry.channel_ids.sid, self.sids[0])
        self.assertFalse(entry.dispatch_error)
        self.queue._finish(dict(self.data, QueueResult='hangup'))
        self.client.calls.create.assert_called_once()
        self.client.calls.assert_called_once_with(self.sids[0])

    def test_late_sid_after_bridge_does_not_cancel_winner(self):
        def answer_first(**options):
            entry = self.queue._entry(self.data)
            if not entry.channel_ids.filtered('sid'):
                return SimpleNamespace(sid=self.sids[0], account_sid=self.account)
            self.assertIn('Queue', entry._answer({'CallSid': self.sids[0]}))
            entry._bridge(dict(self.data, DequeingCallSid=self.sids[0]))
            return SimpleNamespace(sid=self.sids[1], account_sid=self.account)

        self.client.calls.create.side_effect = answer_first
        self.queue._wait(self.data)
        entry = self.queue._entry(self.data)
        self.assertTrue(entry.connected_at)
        self.queue._finish(dict(self.data, QueueResult='bridged'))
        self.client.calls.assert_called_once_with(self.sids[1])
        self.assertEqual(entry.channel_ids.filtered('twilio_queue_cancel_requested').sid, self.sids[1])

    def test_dispatch_does_not_replace_first_sid_or_bind_another_account(self):
        self.queue.agents = self.alice
        self.client.calls.create.side_effect = [SimpleNamespace(sid=self.sids[1], account_sid='AC' + uuid4().hex)]
        self.queue._wait(self.data)
        entry = self.queue._entry(self.data)
        leg = entry.channel_ids
        self.assertFalse(leg.sid)
        self.assertEqual(entry.dispatch_error, 'unknown')
        entry._leg_status(leg, dict(self._ringing(leg), SequenceNumber='invalid'))
        entry._leg_status(leg, dict(self._ringing(leg), CallSid='invalid'))
        self.assertFalse(leg.sid)
        entry._leg_status(leg, self._ringing(leg))
        entry._confirm_leg(leg.id, self.sids[1], False)
        self.assertEqual(leg.sid, self.sids[0])
        self.assertEqual(entry.dispatch_error, 'SID conflict')
        entry.last_attempt = fields.Datetime.now() - timedelta(minutes=1)
        leg.status = 'busy'
        self.queue._wait(self.data)
        self.client.calls.create.assert_called_once()
        self.client.calls.assert_not_called()
