import base64
from datetime import timedelta
from unittest.mock import patch

from odoo import fields
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import tagged

from .common import TelnyxTestCommon
from .test_sound import wav_data


@tagged('post_install', '-at_install')
class TestTelnyxQueue(TelnyxTestCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.first = cls._create_web_phone_user('queue_first')
        cls.second = cls._create_web_phone_user('queue_second')
        cls.outside = cls._create_web_phone_user('queue_outside')
        group = cls.env['connect.telnyx.ring_group'].create({
            'name': 'Queue agents', 'members': [
                (0, 0, {'employee': cls.first.id}), (0, 0, {'employee': cls.second.id})]})
        cls.queue = cls.env['connect.telnyx.queue'].create({
            'name': 'Reception', 'ring_group': group.id, 'retry': 3, 'ring_time': 7})
        cls.ext = cls.env['connect.telnyx.exten'].create({
            'number': '8769', 'dst': f'connect.telnyx.queue,{cls.queue.id}'})
        cls.webhook = cls.env.ref('connect.user_connect_webhook')

    def setUp(self):
        super().setUp()
        check = patch.object(type(self.first), '_telnyx_registration_status',
                             return_value={'registered': True})
        self.registration = check.start()
        self.addCleanup(check.stop)

    def enter(self, sid='queue-a'):
        call = self.env['connect.call'].create({'caller': '+12025550129', 'status': 'in-progress'})
        self.env['connect.channel'].create({
            'call': call.id, 'status': 'in-progress', 'sid': sid, 'caller': call.caller})
        xml = str(self.ext.render({'CallSid': sid, 'From': call.caller}))
        return call, xml

    def advance(self, step, status=None, sid='queue-a', parent='in-progress'):
        return str(self.queue.with_user(self.webhook).on_call_action(self.queue.id, {
            'CallSid': sid, 'CallStatus': parent, 'DialCallStatus': status, 'step': str(step)}))

    def test_scoped_queue_and_extension(self):
        for rec in (self.queue, self.ext):
            self.assertTrue(rec.with_user(self.first.user).has_access('read'))
            self.assertFalse(rec.with_user(self.first.user).has_access('write'))
            self.assertFalse(rec.with_user(self.outside.user).has_access('read'))
        self.assertNotIn('paused', self.queue.with_user(self.first.user).fields_get())
        with self.assertRaises(AccessError):
            self.queue.with_user(self.first.user).render({})
        with self.assertRaises(AccessError):
            self.queue.with_user(self.first.user).on_call_action(self.queue.id, {})

    def test_retry_replay_and_reloaded_state(self):
        call, xml = self.enter()
        self.assertIn(self.first.telnyx_client_username, xml)
        self.assertIn('timeout="7"', xml)
        wait = self.advance(0, 'busy')
        self.assertIn('<Redirect', wait)
        self.assertEqual(wait, self.advance(0, 'busy'))
        self.env.invalidate_all()
        self.assertEqual(call.telnyx_queue_state, 'waiting')
        second = self.advance(1)
        self.assertIn(self.second.telnyx_client_username, second)
        self.assertEqual(second, self.advance(1))
        self.assertIn('<Hangup', self.advance(7))
        self.assertEqual(self.second.telnyx_reserved_call, call)
        self.assertIn('<Hangup', self.advance(2, 'no-answer', parent='completed'))
        self.assertFalse(self.second.telnyx_reserved_call)

    def test_fifo_reservation_overflow_and_cancel(self):
        self.queue.write({'capacity': 2, 'paused': [(4, self.second.id)]})
        first, xml = self.enter()
        self.assertIn('<Dial', xml)
        second, xml = self.enter('queue-b')
        self.assertIn('<Pause', xml)
        third, xml = self.enter('queue-c')
        self.assertIn('<Hangup', xml)
        self.assertEqual(third.telnyx_queue_state, 'overflow')
        self.assertEqual(self.first.telnyx_reserved_call, first)
        first.channels.status = 'completed'
        first._queue_channel_update(first.channels)
        self.assertEqual(first.telnyx_queue_state, 'ended')
        self.assertIn('<Dial', self.advance(0, sid='queue-b'))
        self.assertEqual(self.first.telnyx_reserved_call, second)

    def test_music_and_deadline(self):
        sound = self.env['connect.telnyx.sound'].create({
            'name': 'Short', 'audio': base64.b64encode(wav_data())})
        self.queue.playlist = self.env['connect.telnyx.playlist'].create({
            'name': 'Wait', 'lines': [(0, 0, {'sound': sound.id})]})
        self.queue.paused = self.first | self.second
        call, xml = self.enter()
        self.assertIn('<Play', xml)
        self.assertIn('step=0', xml)
        call.telnyx_queue_deadline = fields.Datetime.now()
        self.assertIn('<Hangup', self.advance(0))
        self.assertEqual(call.telnyx_queue_state, 'timeout')

    def test_answer_wins_once_and_stats(self):
        self.queue.strategy = 'all'
        call, xml = self.enter()
        self.assertEqual(xml.count('<Sip'), 2)
        parent = call.channels
        for user in [self.first, self.second]:
            channel = self.env['connect.channel'].create({
                'parent_channel': parent.id, 'call': call.id, 'called_pbx_user': user.id,
                'status': 'in-progress', 'sid': f'answer-{user.id}'})
            call._queue_channel_update(channel)
            channel.status = 'completed'
            call._queue_channel_update(channel)
        self.assertEqual(call.telnyx_queue_agent, self.first)
        self.assertFalse(self.second.telnyx_reserved_call)
        self.assertIn('<Hangup', self.advance(0, 'no-answer'))
        for strategy in ('idle', 'fewest'):
            self.queue.strategy = strategy
            other, xml = self.enter(strategy)
            self.assertIn(self.second.telnyx_client_username, xml)
            other._finish_queue('ended')

    def test_round_robin_random_and_stale(self):
        self.queue.strategy = 'rotate'
        call, xml = self.enter()
        self.assertIn(self.first.telnyx_client_username, xml)
        call.telnyx_queue_deadline = fields.Datetime.now() - timedelta(minutes=2)
        call._expire_telnyx_queues()
        self.assertEqual(call.telnyx_queue_state, 'timeout')
        other, xml = self.enter('rotated')
        self.assertIn(self.second.telnyx_client_username, xml)
        other._finish_queue('ended')
        self.queue.strategy = 'random'
        with patch('random.sample', side_effect=lambda ids, count: ids[::-1]):
            self.assertIn(self.second.telnyx_client_username, self.enter('random')[1])

    def test_bad_limits_and_loop(self):
        for vals in [{'retry': 0}, {'capacity': 0}, {'ring_time': 4}, {'timeout_exten': self.ext.id}]:
            with self.assertRaises(ValidationError), self.env.cr.savepoint():
                self.queue.write(vals)

    def test_skip_offline_without_group_writes(self):
        self.queue.strategy = 'all'
        self.registration.side_effect = [{'registered': False}, {'registered': True}]
        with patch.object(type(self.first), 'manage_group') as groups:
            call, xml = self.enter()
            self.assertNotIn(self.first.telnyx_client_username, xml)
            self.assertIn(self.second.telnyx_client_username, xml)
            self.assertEqual(call.telnyx_queue_step['agents'], [self.second.id])
            call._finish_queue('ended')
            groups.assert_not_called()
        self.assertFalse(self.second.telnyx_reserved_call)
