from odoo.addons.connect import compat
import base64
from datetime import timedelta
from unittest.mock import patch
from xml.etree import ElementTree as ET

from odoo import fields
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import tagged

from .common import TelnyxTestCommon
from .test_sound import wav_data
from ..models.queue_agent import SIGNED_DOMAIN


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
        xml = str(self.ext._render({'CallSid': sid, 'From': call.caller}))
        return call, xml

    def advance(self, step, status=None, sid='queue-a', parent='in-progress'):
        return str(self.queue.with_user(self.webhook)._on_call_action(self.queue.id, {
            'CallSid': sid, 'CallStatus': parent, 'DialCallStatus': status, 'step': str(step)}))

    def callback_wait(self, sid='queue-opt', signed=True, caller='+12025550129', **changes):
        self.queue.write({'callback_employee': self.first.id, 'callback_minutes': 45,
                          'paused': [(6, 0, (self.first | self.second).ids)]})
        call = self.env['connect.call'].create(dict({
            'caller': caller, 'direction': 'incoming', 'status': 'in-progress',
            'routing_company_id': self.env.company.id}, **changes))
        self.env['connect.channel'].create({
            'call': call.id, 'status': 'in-progress', 'sid': sid, 'caller': caller})
        target = self.ext.with_user(self.webhook).sudo()
        if signed:
            target = target.with_context(telnyx_signed_domain=SIGNED_DOMAIN)
        return call, str(target._render({'CallSid': sid, 'From': caller}))

    def choose_callback(self, sid='queue-opt', step=0, digit='1', signed=True, **extra):
        target = self.queue.with_user(self.webhook)
        if signed:
            target = target.with_context(telnyx_signed_domain=SIGNED_DOMAIN)
        return str(target._on_call_action(self.queue.id, dict({
            'CallSid': sid, 'step': str(step), 'Digits': digit, 'CallStatus': 'in-progress'}, **extra)))

    def test_queue_callback_signed_choice_creates_one_assigned_activity(self):
        call, xml = self.callback_wait()
        gather = ET.fromstring(xml).find('Gather')
        self.assertEqual(gather.get('numDigits'), '1')
        self.assertEqual(gather.get('action'), ET.fromstring(xml).findtext('Redirect'))
        self.assertIn('45 minutes', gather.findtext('Say'))
        before = fields.Datetime.now()
        reply = self.choose_callback(From='+12025550008', user_id=self.outside.user.id)
        self.assertIn(self.queue.callback_confirmation, reply)
        self.assertIn('<Hangup', reply)
        self.assertEqual(self.choose_callback(), reply)
        self.assertNotIn(self.queue.callback_confirmation, self.choose_callback(digit='9'))
        self.assertNotIn(self.queue.callback_confirmation, self.choose_callback(CallStatus='completed'))
        self.assertEqual(call.telnyx_queue_state, 'callback')
        self.assertFalse(self.queue._waiting(fields.Datetime.now()))
        requests = self.env['connect.telnyx.callback']
        record = requests.search([('source_call_id', '=', call.id)])
        self.assertEqual(len(record), 1)
        self.assertEqual((record.phone, record.queue_id, record.user_id),
                         (call.caller, self.queue, self.first.user))
        self.assertEqual(len(record.activity_ids), 1)
        self.assertEqual(record.activity_ids.user_id, self.first.user)
        self.assertGreaterEqual(record.queue_due_at, before + timedelta(minutes=45))
        self.assertFalse(record.queue_overdue)
        self.assertTrue(compat.has_access(record.with_user(self.first.user), 'read'))
        self.assertFalse(compat.has_access(record.with_user(self.second.user), 'read'))
        self.assertNotIn('queue_id', record.with_user(self.first.user).fields_get())
        with self.assertRaises(AccessError):
            record.with_user(self.first.user).write({'queue_due_at': False})
        self.assertEqual(self.queue.action_open_callbacks()['domain'], [('queue_id', '=', self.queue.id)])
        with self.assertRaises(AccessError):
            self.queue.with_user(self.first.user).action_open_callbacks()
        report = call._queue_summary([('id', '=', call.id)])['summary']
        self.assertEqual((report['callback'], report['lost'], report['open'], report['finished']), (1, 0, 0, 1))
        record.queue_due_at = before - timedelta(minutes=2)
        mine = requests.with_user(self.first.user)
        overdue = [('queue_overdue', '=', True)]
        self.assertIn(record, mine.search(overdue))
        self.assertNotIn(record, mine.search([('queue_overdue', '=', False)]))
        record.with_user(self.first.user).write({'deadline': before.date() + timedelta(days=1)})
        self.assertTrue(record.queue_overdue)
        record.with_user(self.first.user).resolution = 'Booked'
        record.with_user(self.first.user).action_finish()
        self.assertNotIn(record, mine.search(overdue))

    def test_queue_callback_silence_replay_and_untrusted_digits_keep_place(self):
        for i, params in enumerate([{'digit': ''}, {'digit': '9'}, {'digit': '11'},
                                    {'signed': False}, {'DialCallStatus': 'busy'}]):
            sid = 'q-no-opt-%s' % i
            call, xml = self.callback_wait(sid)
            self.assertIn('<Gather', xml)
            deadline = call.telnyx_queue_deadline
            result = self.choose_callback(sid, **params)
            self.assertNotIn('<Gather', result)
            self.assertIn('step=1', result)
            self.assertEqual(self.choose_callback(sid), result)
            self.assertNotIn('<Gather', self.choose_callback(sid, step=1))
            self.assertEqual(call.telnyx_queue_deadline, deadline)
            self.assertEqual(call.telnyx_queue_state, 'waiting')
        self.assertFalse(self.env['connect.telnyx.callback'].search([('queue_id', '=', self.queue.id)]))

    def test_queue_callback_revalidates_route_and_offered_terms(self):
        company = self.env['res.company'].create({'name': 'Different queue company'})
        for i, values in enumerate([{'caller': 'anonymous'}, {'direction': 'outgoing'}, {'signed': False},
                                    {'routing_company_id': False}, {'routing_company_id': company.id}]):
            sid = 'q-bad-%s' % i
            call, xml = self.callback_wait(sid, **values)
            self.assertNotIn('<Gather', xml)
            self.choose_callback(sid)
            self.assertEqual(call.telnyx_queue_state, 'waiting')
        call, _ = self.callback_wait()
        self.queue.callback_employee = self.second
        self.choose_callback()
        self.assertEqual(call.telnyx_queue_state, 'waiting')
        ended, _ = self.callback_wait('q-expired')
        ended.telnyx_queue_deadline = fields.Datetime.now()
        self.choose_callback('q-expired')
        self.assertEqual(ended.telnyx_queue_state, 'timeout')
        self.assertFalse(self.env['connect.telnyx.callback'].search([('queue_id', '=', self.queue.id)]))

    def test_queue_callback_releases_pending_dispatch_and_rejects_invalid_settings(self):
        self.assertEqual(self.queue.callback_candidates, self.first | self.second)
        self.assertNotIn('callback_candidates', self.queue.with_user(self.first.user).fields_get())
        self.queue.direct_agents = self.outside
        self.assertIn(self.outside, self.queue.callback_candidates)
        self.queue.direct_agents = False
        self.assertNotIn(self.outside, self.queue.callback_candidates)
        for vals in [{'callback_employee': self.outside.id}, {'callback_minutes': 0},
                     {'callback_minutes': 1441}, {'callback_prompt': '  '}, {'callback_confirmation': False}]:
            with self.assertRaises(ValidationError):
                self.queue.write(dict({'callback_employee': self.first.id}, **vals))
        call, _ = self.callback_wait()
        self.queue.paused = False
        self.queue.offer_waiting_call(call.id, 0, self.second.id)
        self.assertEqual(self.second.telnyx_reserved_call, call)
        # The offer outlives the spoken callback prompt of this turn.
        self.assertGreater(self.second.telnyx_reserved_until,
                           fields.Datetime.now() + timedelta(seconds=self.queue.retry + 15))
        self.choose_callback()
        self.assertEqual(call.telnyx_queue_state, 'callback')
        self.assertFalse(self.second.telnyx_reserved_call)

    def test_scoped_queue_and_extension(self):
        for rec in (self.queue, self.ext):
            self.assertTrue(compat.has_access(rec.with_user(self.first.user), 'read'))
            self.assertFalse(compat.has_access(rec.with_user(self.first.user), 'write'))
            self.assertFalse(compat.has_access(rec.with_user(self.outside.user), 'read'))
        self.assertNotIn('paused', self.queue.with_user(self.first.user).fields_get())
        with self.assertRaises(AccessError):
            self.queue.with_user(self.first.user)._render({})
        with self.assertRaises(AccessError):
            self.queue.with_user(self.first.user)._on_call_action(self.queue.id, {})

    def test_hidden_extension_cannot_become_an_external_call(self):
        digits = '12025550144'
        self.ext.number = digits
        member = self.first.with_user(self.first.user)
        other = self.outside.with_user(self.outside.user)
        self.assertEqual(member.telnyx_dial_destination(digits), digits)
        self.assertFalse(other.telnyx_mobile_dial_allowed(digits))
        with self.assertRaisesRegex(ValidationError, 'Check the destination'):
            other.telnyx_dial_destination(digits)
        with self.assertRaisesRegex(ValidationError, 'Check the destination'):
            self.env['connect.settings'].with_user(self.outside.user)._originate_telnyx(
                digits, False, False, self.outside.user, {})
        self.assertEqual(other.telnyx_normal_number('+' + digits), '+' + digits)

    def test_live_roster_filters_company_in_queue_group_and_menu(self):
        company = self.env['res.company'].create({'name': 'Second company'})
        self.second.user.write({'company_ids': [(4, company.id)]})
        self.queue.strategy = 'all'
        call = self.env['connect.call'].create({'caller': '+12025550129', 'status': 'in-progress',
                                                'routing_company_id': company.id})
        self.env['connect.channel'].create({
            'call': call.id, 'status': 'in-progress', 'sid': 'mixed-roster', 'caller': call.caller})
        request = {'CallSid': 'mixed-roster', 'From': call.caller}
        menu = self.env['connect.telnyx.callflow'].create({
            'name': 'Mixed roster', 'ring_users': [(6, 0, (self.first | self.second).ids)]})
        for destination in (menu, self.queue.ring_group, self.queue):
            xml = str(destination._render(request))
            self.assertNotIn(self.first.telnyx_client_username, xml)
            self.assertIn(self.second.telnyx_client_username, xml)
        self.assertNotIn('<Dial', self.first._telnyx_render(request))
        self.assertEqual(call.telnyx_queue_step['agents'], [self.second.id])
        self.second.user.write({'company_ids': [(3, company.id)]})
        self.assertNotIn('<Dial', str(self.queue._render(request)))

    def _check_recording_change_while_waiting(self, initial, changed):
        settings = self.env['connect.settings'].sudo()
        settings.set_param('telnyx_recording_policy', initial)
        self.queue.paused = self.first | self.second
        call, wait = self.enter()
        self.assertIn('<Redirect', wait)
        parent = call.channels.ensure_one()
        parent._telnyx_capture_leg({'CallStatus': 'in-progress'})
        self.assertEqual(parent.telnyx_capture_policy, initial)
        settings.set_param('telnyx_recording_policy', changed)
        self.queue.paused = False
        dial = ET.fromstring(self.advance(0)).find('Dial')
        self.assertIsNotNone(dial)
        self.assertEqual(bool(dial.get('record')), initial == 'mandatory')
        leg = self.env['connect.channel'].create({
            'call': call.id, 'parent_channel': parent.id, 'sid': 'queue-answer',
            'status': 'in-progress', 'called_pbx_user': self.first.id, 'called_user': self.first.user.id})
        leg._telnyx_capture_leg({'CallStatus': 'in-progress'})
        self.assertEqual(leg._telnyx_capture_snapshot()['state'], 'automatic' if dial.get('record') else 'off')

    def test_mandatory_recording_survives_policy_change_in_queue(self):
        self._check_recording_change_while_waiting('mandatory', 'off')

    def test_recording_stays_off_for_existing_queued_caller(self):
        self._check_recording_change_while_waiting('off', 'mandatory')

    def test_retry_replay_and_reloaded_state(self):
        call, xml = self.enter()
        self.assertIn(self.first.telnyx_client_username, xml)
        self.assertIn('timeout="7"', xml)
        wait = self.advance(0, 'busy')
        self.assertIn('<Redirect', wait)
        self.assertEqual(wait, self.advance(0, 'busy'))
        self.env.cache.invalidate()
        self.assertEqual(call.telnyx_queue_state, 'waiting')
        second = self.advance(1)
        self.assertIn(self.second.telnyx_client_username, second)
        self.assertEqual(second, self.advance(1))
        self.assertIn('<Hangup', self.advance(7))
        self.assertEqual(self.second.telnyx_reserved_call, call)
        self.assertIn('<Hangup', self.advance(2, 'no-answer', parent='completed'))
        self.assertFalse(self.second.telnyx_reserved_call)

    def test_stale_action_after_failed_parent_releases_agents(self):
        call, xml = self.enter()
        self.assertIn('<Dial', xml)
        call.channels.status = 'failed'
        self.assertIn('<Hangup', self.advance(0, 'busy'))
        self.assertEqual(call.telnyx_queue_state, 'ended')
        self.assertFalse(self.queue._roster().telnyx_reserved_call)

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

    def test_queue_does_not_offer_the_originator_their_own_call(self):
        call = self.env['connect.call'].create({
            'status': 'in-progress', 'caller_pbx_user': self.first.id, 'caller': '+12025550129'})
        self.env['connect.channel'].create({
            'sid': 'queue-a', 'call': call.id, 'status': 'in-progress',
            'caller_pbx_user': self.first.id, 'caller': call.caller})
        xml = str(self.ext._render({'CallSid': 'queue-a', 'From': call.caller}))
        self.assertIn(self.second.telnyx_client_username, xml)
        self.assertFalse(self.first.telnyx_reserved_call)
        self.assertEqual(self.second.telnyx_reserved_call, call)
        self.advance(0, 'busy')
        self.queue.paused = self.second
        self.assertIn('<Pause', self.advance(1))
        self.assertFalse(self.first.telnyx_reserved_call)

    def test_replay_cannot_reclaim_a_new_offer_in_another_queue(self):
        self.queue.write({'timeout': 60, 'paused': [(4, self.second.id)]})
        first, xml = self.enter()
        self.assertIn('<Dial', xml)
        other = self.env['connect.telnyx.queue'].create({
            'name': 'Another queue', 'direct_agents': [(4, self.first.id)]})
        second = self.env['connect.call'].create({'status': 'in-progress', 'caller': '+12025550130'})
        self.env['connect.channel'].create({
            'call': second.id, 'status': 'in-progress', 'sid': 'another', 'caller': second.caller})
        with patch.object(fields.Datetime, 'now', return_value=first.telnyx_queue_start + timedelta(seconds=13)):
            self.assertIn('<Dial', str(other._render({'CallSid': 'another', 'From': second.caller})))
            self.assertNotIn('<Dial', str(self.ext._render({'CallSid': 'queue-a', 'From': first.caller})))
            self.assertEqual(self.first.telnyx_reserved_call, second)

    def test_overflow_replay_keeps_the_same_exit(self):
        prompt = self.env['connect.telnyx.texml'].with_context(install_mode=True).create({
            'name': 'Outside', 'code_type': 'texml', 'texml': '<Response><Say>Outside</Say></Response>'})
        target = self.env['connect.telnyx.exten'].create({
            'number': '8766', 'dst': f'connect.telnyx.texml,{prompt.id}'})
        self.queue.write({'capacity': 1, 'overflow_exten': target.id})
        self.enter()
        call, xml = self.enter('overflow')
        self.assertIn('Outside', xml)
        request = {'CallSid': 'overflow', 'From': call.caller}
        self.assertEqual(str(self.ext._render(request)), xml)
        self.assertIn('<Hangup', str(self.ext._render(dict(request, CallStatus='completed'))))
        self.assertEqual(call.telnyx_queue_state, 'overflow')

    def test_timeout_replays_group_fallback_when_nobody_could_ring(self):
        prompt = self.env['connect.telnyx.texml'].with_context(install_mode=True).create({
            'name': 'Outside', 'texml': '<Response><Say>Outside</Say></Response>'})
        group = self.queue.ring_group
        group.fallback_exten = self.env['connect.telnyx.exten'].create({
            'number': '8766', 'dst': f'connect.telnyx.texml,{prompt.id}'})
        self.queue.timeout_exten = self.env['connect.telnyx.exten'].create({
            'number': '8767', 'dst': f'connect.telnyx.ring_group,{group.id}'})
        users = self.first | self.second
        users.write({'telnyx_dnd_until': fields.Datetime.now() + timedelta(hours=1)})
        call, _xml = self.enter()
        call.telnyx_queue_deadline = fields.Datetime.now()
        request = {'CallSid': 'queue-a', 'From': call.caller, 'CallStatus': 'in-progress', 'step': '0'}
        action = self.queue.with_user(self.webhook)._on_call_action
        result = str(action(self.queue.id, request))
        self.assertIn('Outside', result)
        users.write({'telnyx_dnd_until': False})
        self.assertEqual(str(action(self.queue.id, request)), result)
        self.assertFalse(users.mapped('telnyx_reserved_call'))
        call.channels.status = 'completed'
        self.assertIn('<Hangup', str(action(self.queue.id, request)))

    def test_music_and_deadline(self):
        sound = self.env['connect.telnyx.sound'].create({
            'name': 'Short', 'audio': base64.b64encode(wav_data())})
        self.queue.playlist = self.env['connect.telnyx.playlist'].create({
            'name': 'Wait', 'lines': [(0, 0, {'sound': sound.id})]})
        self.queue.paused = self.first | self.second
        call, xml = self.enter()
        self.assertIn('<Play', xml)
        self.assertIn('step=0', xml)
        prompt = self.env['connect.telnyx.texml'].with_context(install_mode=True).create({
            'name': 'Outside', 'code_type': 'texml', 'texml': '<Response><Say>Outside</Say></Response>'})
        self.queue.timeout_exten = self.env['connect.telnyx.exten'].create({
            'number': '8766', 'dst': f'connect.telnyx.texml,{prompt.id}'})
        call.telnyx_queue_deadline = fields.Datetime.now()
        result = self.advance(0)
        self.assertIn('Outside', result)
        self.assertEqual(self.advance(0), result)
        self.assertIn('<Hangup', self.advance(0, 'busy'))
        self.assertEqual(call.telnyx_queue_state, 'timeout')
        call.channels.status = 'completed'
        self.assertIn('<Hangup', self.advance(0))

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

    def test_completed_action_before_leg_and_later_reservation(self):
        self.queue.strategy = 'all'
        call, _ = self.enter()
        parent = call.channels
        data = {'CallSid': parent.sid, 'CallStatus': 'completed', 'DialCallStatus': 'completed',
                'DialCallSid': 'actual-winner', 'step': '0'}
        self.assertIn('<Hangup', str(self.queue._on_call_action(self.queue.id, data)))
        self.assertEqual(call.telnyx_queue_state, 'answered')
        self.assertFalse(call.telnyx_queue_agent)
        wait = call.telnyx_queue_seconds
        next_call, _ = self.enter('queue-b')
        for employee, sid in ((self.first, 'another-leg'), (self.outside, 'outside')):
            other = self.env['connect.channel'].create({
                'parent_channel': parent.id, 'call': call.id, 'called_pbx_user': employee.id,
                'status': 'completed', 'sid': sid})
            call._queue_channel_update(other)
            self.assertFalse(call.telnyx_queue_agent)
        winner = self.env['connect.channel'].create({
            'parent_channel': parent.id, 'call': call.id, 'called_pbx_user': self.second.id,
            'status': 'completed', 'sid': 'actual-winner'})
        for _ in range(2):
            call._queue_channel_update(winner)
            self.queue._on_call_action(self.queue.id, dict(data, DialCallSid='another-leg'))
        self.assertEqual(call.telnyx_queue_agent, self.second)
        self.assertEqual(call.telnyx_queue_seconds, wait)
        self.assertEqual(self.second.telnyx_reserved_call, next_call)
        self.assertEqual(call.telnyx_queue_step['answer_sid'], winner.sid)

    def test_parent_ends_first_and_failed_legs_do_not_win(self):
        call, _ = self.enter()
        parent = call.channels
        parent.status = 'completed'
        call._queue_channel_update(parent)
        leg = self.env['connect.channel'].create({
            'parent_channel': parent.id, 'call': call.id, 'called_pbx_user': self.first.id,
            'status': 'no-answer', 'sid': 'late-child'})
        for state in ('no-answer', 'in-progress'):
            leg.status = state
            call._queue_channel_update(leg)
            self.assertEqual(call.telnyx_queue_state, 'ended')
            self.assertFalse(call.telnyx_queue_agent)
            self.assertFalse(self.first._queue_busy(fields.Datetime.now()))
        leg.status = 'completed'
        call._queue_channel_update(leg)
        self.assertEqual(call.telnyx_queue_state, 'answered')
        self.assertEqual(call.telnyx_queue_agent, self.first)
        self.assertFalse(self.first.telnyx_reserved_call)

    def test_late_dial_confirms_existing_progress_only_for_exact_winner(self):
        call, _ = self.enter()
        parent = call.channels
        parent.status = 'completed'
        call._queue_channel_update(parent)
        leg = self.env['connect.channel'].create({
            'parent_channel': parent.id, 'call': call.id, 'called_pbx_user': self.first.id,
            'status': 'in-progress', 'sid': 'late-progress'})
        call._queue_channel_update(leg)
        self.assertFalse(call.telnyx_queue_agent)
        self.queue._on_call_action(self.queue.id, {
            'CallSid': parent.sid, 'CallStatus': 'completed', 'DialCallStatus': 'completed',
            'DialCallSid': leg.sid, 'step': '0'})
        self.assertEqual(call.telnyx_queue_agent, self.first)
        self.assertFalse(self.first.telnyx_reserved_call)

    def test_late_action_cannot_steal_an_exit(self):
        call, _ = self.enter()
        parent = call.channels
        call._finish_queue('timeout')
        leg = self.env['connect.channel'].create({
            'parent_channel': parent.id, 'call': call.id, 'called_pbx_user': self.first.id,
            'status': 'completed', 'sid': 'fallback-employee'})
        call._queue_channel_update(leg)
        self.assertIn('<Hangup', self.advance(0, 'completed', parent='completed'))
        self.assertEqual(call.telnyx_queue_state, 'timeout')
        self.assertFalse(call.telnyx_queue_agent)

    def test_missed_parent_and_action_before_winning_leg(self):
        call, _ = self.enter()
        parent = call.channels
        parent.status = 'completed'
        call._queue_channel_update(parent)
        self.assertIn('<Hangup', self.advance(0, 'completed', parent='completed'))
        self.assertEqual(call.telnyx_queue_state, 'answered')
        self.assertFalse(call.telnyx_queue_agent)
        leg = self.env['connect.channel'].create({
            'parent_channel': parent.id, 'call': call.id, 'called_pbx_user': self.first.id,
            'status': 'completed', 'sid': 'agent-answered'})
        call._queue_channel_update(leg)
        self.assertEqual(call.telnyx_queue_agent, self.first)

    def test_dispatch_one_waiting_call_to_selected_employee(self):
        clock = patch.object(fields.Datetime, 'now', return_value=fields.Datetime.now())
        clock.start()
        self.addCleanup(clock.stop)
        self.queue.write({'strategy': 'all', 'paused': [(6, 0, (self.first | self.second).ids)]})
        first, _ = self.enter('queue-a')
        second, _ = self.enter('queue-b')
        self.queue.paused = False
        board = self.queue.dispatch_board()
        self.assertEqual([r['id'] for r in board['rows']], [first.id, second.id])
        self.assertEqual({a['id'] for a in board['rows'][1]['agents']}, {self.first.id, self.second.id})
        self.assertTrue(self.queue.offer_waiting_call(second.id, 0, self.second.id))
        self.assertEqual(self.second.telnyx_reserved_call, second)
        self.assertEqual(self.queue.dispatch_board()['rows'][1]['state'], 'requested')
        with self.assertRaises(UserError):
            self.queue.offer_waiting_call(second.id, 0, self.first.id)
        with self.assertRaises(UserError):
            self.queue.offer_waiting_call(first.id, 0, self.second.id)
        offer = self.advance(0, sid='queue-b')
        self.assertIn(self.second.telnyx_client_username, offer)
        self.assertNotIn(self.first.telnyx_client_username, offer)
        self.assertEqual(second.telnyx_queue_step['agents'], [self.second.id])
        self.assertNotIn('offer', second.telnyx_queue_step)
        self.assertEqual(self.advance(0, sid='queue-b'), offer)
        self.assertEqual(first.telnyx_queue_state, 'waiting')
        next_offer = self.advance(0)
        self.assertIn(self.first.telnyx_client_username, next_offer)
        self.assertNotIn(self.second.telnyx_client_username, next_offer)
        self.assertEqual(self.first.telnyx_reserved_call, first)
        self.assertEqual(self.second.telnyx_reserved_call, second)
        with self.assertRaises(UserError):
            self.queue.offer_waiting_call(first.id, 1, self.second.id)

    def test_expired_offer_yields_to_fifo_and_a_new_reservation(self):
        self.queue.paused = self.first | self.second
        first, _ = self.enter('queue-a')
        second, _ = self.enter('queue-b')
        self.queue.paused = self.first
        now = fields.Datetime.now()
        with patch.object(fields.Datetime, 'now', return_value=now):
            self.queue.offer_waiting_call(second.id, 0, self.second.id)
            self.assertEqual(self.second.telnyx_reserved_until, now + timedelta(seconds=self.queue.retry + 5))
        after = now + timedelta(seconds=self.queue.retry + 6)
        with patch.object(fields.Datetime, 'now', return_value=after):
            self.assertIn(self.second.telnyx_client_username, self.advance(0))
            self.assertEqual(self.second.telnyx_reserved_call, first)
            self.assertIn('<Pause', self.advance(0, sid='queue-b'))
            self.assertNotIn('offer', second.telnyx_queue_step)
            self.assertEqual(self.second.telnyx_reserved_call, first)

    def test_dispatch_can_retry_an_available_agent_outside_rotation(self):
        self.queue.strategy = 'rotate'
        call, xml = self.enter()
        self.assertIn(self.first.telnyx_client_username, xml)
        self.assertIn('<Redirect', self.advance(0, 'no-answer'))
        self.assertEqual(call.telnyx_queue_step['tried'], [self.first.id])
        with patch.object(fields.Datetime, 'now', return_value=fields.Datetime.now()):
            self.queue.offer_waiting_call(call.id, 1, self.first.id)
            self.assertIn(self.first.telnyx_client_username, self.advance(1))
        self.assertEqual(call.telnyx_queue_step['agents'], [self.first.id])
        self.assertEqual(self.queue.last_offered, self.first)
        self.assertIn('<Redirect', self.advance(2, 'no-answer'))
        self.assertIn(self.second.telnyx_client_username, self.advance(3))

    def test_dispatch_respects_absence_timeout_and_cancel(self):
        self.queue.write({'strategy': 'rotate', 'paused': [(6, 0, (self.first | self.second).ids)]})
        call, _ = self.enter()
        self.queue.paused = False
        self.queue.offer_waiting_call(call.id, 0, self.second.id)
        self.queue.paused = self.second
        self.assertIn(self.first.telnyx_client_username, self.advance(0))
        self.assertFalse(self.second.telnyx_reserved_call)
        self.assertEqual(self.queue.last_offered, self.first)
        self.assertIn('<Redirect', self.advance(1, 'busy'))
        self.queue.paused = False
        self.queue.offer_waiting_call(call.id, 2, self.second.id)
        self.assertIn(self.second.telnyx_client_username, self.advance(2))
        self.assertEqual(self.queue.last_offered, self.first)
        self.assertIn('<Redirect', self.advance(3, 'no-answer'))
        self.queue.offer_waiting_call(call.id, 4, self.second.id)
        call.channels.status = 'canceled'
        call._queue_channel_update(call.channels)
        self.assertFalse(self.second.telnyx_reserved_call)
        self.assertFalse(self.queue.dispatch_board()['rows'])
        self.assertIn('<Hangup', self.advance(4))

    def test_dispatch_access_and_stale_board(self):
        self.queue.paused = self.first | self.second
        call, _ = self.enter()
        for user in (self.first.user, self.outside.user, self.webhook):
            desk = self.queue.with_user(user)
            for operation in (desk.dispatch_board, desk.action_dispatch_board,
                              lambda: desk.offer_waiting_call(call.id, 0, self.first.id)):
                with self.assertRaises(AccessError):
                    operation()
        self.assertIn('<Redirect', self.advance(0))
        self.queue.paused = self.first
        for index, employee in ((0, self.second), (1, self.first), (1, self.outside)):
            with self.assertRaises(UserError):
                self.queue.offer_waiting_call(call.id, index, employee.id)
        with self.assertRaises(ValidationError):
            self.queue.offer_waiting_call(call.id, True, self.second.id)
        another = self.env['connect.telnyx.queue'].create({
            'name': 'Different queue', 'direct_agents': [(4, self.second.id)]})
        with self.assertRaises(AccessError):
            another.offer_waiting_call(call.id, 1, self.second.id)
        call.telnyx_queue_deadline = fields.Datetime.now() + timedelta(seconds=3)
        with self.assertRaises(UserError):
            self.queue.offer_waiting_call(call.id, 1, self.second.id)
        self.assertFalse(self.second.telnyx_reserved_call)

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

    def test_offline_untried_agent_does_not_block_next_round(self):
        call, xml = self.enter()
        self.assertIn(self.first.telnyx_client_username, xml)
        self.assertIn('<Redirect', self.advance(0, 'no-answer'))
        self.registration.side_effect = [{'registered': False}, {'registered': True}]
        self.assertIn(self.first.telnyx_client_username, self.advance(1))
        self.assertEqual(call.telnyx_queue_step['agents'], [self.first.id])
        self.assertFalse(self.second.telnyx_reserved_call)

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

    def test_self_service_is_scoped_and_revision_checked(self):
        desk = self.queue.with_user(self.first.user)
        self.queue.require_login = True
        row = desk.my_queues(check_devices=True)['queues'][0]
        self.assertEqual(row['state'], 'out')
        self.assertFalse(compat.has_access(desk, 'write'))
        self.assertNotIn('telnyx_queue_presence', self.first.with_user(self.first.user).fields_get())
        self.assertFalse(self.queue.with_user(self.outside.user).my_queues()['queues'])
        with self.assertRaises(AccessError):
            self.queue.with_user(self.outside.user).set_my_queue_status(self.queue.id, 'ready', 0)
        with self.assertRaises(AccessError):
            self.queue.with_user(self.webhook).my_queues()
        self.assertIn('<Pause', self.enter()[1])
        result = desk.set_my_queue_status(self.queue.id, 'ready', 0)
        self.assertEqual(result['queues'][0]['revision'], 1)
        with self.assertRaises(UserError):
            desk.set_my_queue_status(self.queue.id, 'out', 0)
        with self.assertRaises(ValidationError):
            desk.set_my_queue_status(self.queue.id, 'paused', 1, ' ')
        with self.assertRaises(ValidationError):
            desk.set_my_queue_status(self.queue.id, 'paused', 1, 'x' * 101)
        with self.assertRaises(AccessError):
            desk.set_my_queue_status(self.queue.id, 'ready', None)
        self.assertIn(self.first.telnyx_client_username, self.advance(0))
        paused = desk.set_my_queue_status(self.queue.id, 'paused', 1, '  After   call  ')
        self.assertEqual(paused['queues'][0]['reason'], 'After call')
        self.assertFalse(self.queue.with_user(self.second.user).my_queues()['queues'][0]['reason'])
        self.assertTrue(self.first.telnyx_reserved_call)
        self.assertIn('<Pause', self.advance(1, 'busy'))
        self.assertNotIn('<Dial', self.advance(2))
        desk.set_my_queue_status(self.queue.id, 'out', 2)
        with self.assertRaises(UserError):
            desk.set_my_queue_status(self.queue.id, 'paused', 3, 'Break')

    def test_extra_group_and_direct_membership(self):
        direct = self.env['connect.telnyx.queue'].create({
            'name': 'Direct', 'direct_agents': [(4, self.outside.id)]})
        extension = self.env['connect.telnyx.exten'].create({
            'number': '8789', 'dst': f'connect.telnyx.queue,{direct.id}'})
        self.assertEqual(direct._roster(), self.outside)
        self.assertTrue(compat.has_access(extension.with_user(self.outside.user), 'read'))
        self.assertFalse(compat.has_access(extension.with_user(self.first.user), 'read'))
        direct.extra_groups = self.queue.ring_group
        self.assertEqual(direct._roster(), self.first | self.second | self.outside)
        self.assertTrue(compat.has_access(extension.with_user(self.first.user), 'read'))
        direct.direct_agents |= self.first
        self.assertEqual(len(direct._roster()), 3)
        seen = direct.with_user(self.outside.user).my_queues()['queues']
        self.assertEqual([r['id'] for r in seen], [direct.id])
        direct.direct_agents = self.first
        with self.assertRaises(AccessError):
            direct.with_user(self.outside.user).set_my_queue_status(direct.id, 'out', 0)

    def test_admin_pause_and_dnd_take_priority(self):
        self.queue.paused = self.first
        self.second.telnyx_dnd_until = fields.Datetime.now() + timedelta(minutes=10)
        desk = self.queue.with_user(self.first.user)
        row = desk.set_my_queue_status(self.queue.id, 'ready', 0)['queues'][0]
        self.assertTrue(row['admin_paused'])
        self.assertTrue(self.queue.with_user(self.second.user).my_queues()['dnd'])
        self.assertIn('<Pause', self.enter()[1])
        self.assertFalse(self.first.telnyx_reserved_call)

    def test_device_status_does_not_expose_credentials(self):
        desk = self.queue.with_user(self.first.user)
        self.assertEqual(desk.my_queues(True)['devices'], {'client': 'online'})
        for registered in (True, False):
            self.registration.return_value = {'registered': registered, 'errors': ['request failed']}
            self.assertEqual(desk.my_queues(True)['devices'], {'client': 'unknown'})
        self.registration.return_value = {'registered': False, 'sip_username': 'private'}
        self.assertEqual(desk.my_queues(True)['devices'], {'client': 'offline'})
        self.registration.side_effect = ValidationError('Unavailable')
        self.assertEqual(desk.my_queues(True)['devices'], {'client': 'unknown'})
        self.assertNotIn('devices', desk.my_queues())

    def test_agents_see_the_extension_of_a_colleague_also_on_replay(self):
        self.env['connect.telnyx.outgoing_callerid'].create({
            'number': '+12025550158', 'friendly_name': 'Office', 'is_default': True})
        self.env['connect.telnyx.exten'].create({'number': '8770', 'dst': f'connect.user,{self.outside.id}'})
        call = self.env['connect.call'].create({'caller': '8770', 'status': 'in-progress'})
        self.env['connect.channel'].create({
            'call': call.id, 'status': 'in-progress', 'sid': 'queue-internal', 'caller': '8770'})
        request = {'CallSid': 'queue-internal',
                   'Caller': self.outside._telnyx_credential_uri(self.outside.telnyx_client_username)}
        first = str(self.ext._render(request))
        dial = ET.fromstring(first).find('Dial')
        self.assertEqual((dial.get('callerId'), dial.get('fromDisplayName')), ('+12025550158', 'Ext 8770'))
        self.assertTrue(dial.findtext('Sip').endswith('?X-From=8770'))
        self.assertEqual(str(self.ext._render(request)), first)
