"""Replay sanitized per-channel events from the Odoo 19 acceptance lab."""
from odoo.addons.connect import compat
import json
from pathlib import Path
from unittest.mock import patch

from odoo import fields
from odoo.tests import tagged
from odoo.addons.connect.models.call import Call as CoreCall

from .common import TelnyxTestCommon


@tagged('post_install', '-at_install')
class TestTelnyxVoiceEvents(TelnyxTestCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env['connect.settings'].sudo().set_param('telnyx_fetch_call_prices', False)
        cls.agents = {i: cls._create_web_phone_user(f'trace_agent_{i}') for i in range(1, 6)}
        cls.traces = json.loads((Path(__file__).parent / 'fixtures' / 'voice_events.json').read_text())
        cls.calls = cls.env['connect.call']

    @staticmethod
    def address(employee):
        return f'sip:{employee.telnyx_client_username}@example.test'

    def replay(self, trace, parent_first, partner=None):
        expected = trace['expected']
        root = f"v3:lab-{trace['name']}-{int(parent_first)}"
        channels = trace['channels']
        caller = '+12025550101'
        number = '+12025550102'

        def send(index, event):
            status, seconds = event
            leg = channels[index]
            request = {
                'CallSid': root if not index else f'{root}-{index}',
                'Direction': leg['direction'], 'From': caller, 'To': number,
                'CallStatus': status, 'CallDuration': str(seconds)}
            if index:
                request.update(ParentCallSid=root, To=self.address(self.agents[leg['agent']]))
            elif expected['direction'] == 'internal':
                request.update(From=self.address(self.agents[5]))
            result = self.calls._on_telnyx_call_status(request)
            # Carrier retries do not duplicate either the channel or the event.
            self.assertEqual(self.calls._on_telnyx_call_status(request), result)
            return self.calls.browse(result)

        parent = channels[0]['events']
        call = send(0, parent[0])
        if partner:
            call.partner = partner
        if 'queue' in expected:
            roster = {self.agents[leg['agent']].id for leg in channels[1:]}
            target = trace.get('offered_agent')
            if target:
                roster.add(self.agents[4].id)
            queue = self.env['connect.telnyx.queue'].create({
                'name': root, 'direct_agents': [(6, 0, sorted(roster))], 'strategy': 'all'})
            if target:
                queue.paused = queue._roster()
                self.assertIn('<Pause', str(queue._render({'CallSid': root, 'From': caller})))
                queue.paused = False
                with patch.object(fields.Datetime, 'now', return_value=fields.Datetime.now()):
                    queue.offer_waiting_call(call.id, 0, self.agents[target].id)
                    result = queue._on_call_action(queue.id, {
                        'CallSid': root, 'CallStatus': 'in-progress', 'step': '0'})
                self.assertIn('<Dial', str(result))
                self.assertEqual(call.telnyx_queue_step['agents'], [self.agents[target].id])
            else:
                self.assertIn('<Dial', str(queue._render({'CallSid': root, 'From': caller})))
        if trace.get('route_reason'):
            # This input is recorded by the personal router, independently
            # from carrier progress. The offline case has no child channel.
            call.telnyx_route_reason = trace['route_reason']
        if parent_first:
            for event in parent[1:]:
                send(0, event)
        for index, leg in enumerate(channels[1:], 1):
            for event in leg['events']:
                self.assertEqual(send(index, event), call)
        if not parent_first:
            for event in parent[1:]:
                send(0, event)
        self.assertEqual(len(call.channels), len(channels))
        self.assertEqual(call.direction, expected['direction'])
        self.assertEqual(call.status, expected['status'])
        self.assertEqual(call.duration, expected['duration'])
        self.assertEqual(call.telnyx_result, expected['result'])
        self.assertTrue(call._telnyx_dial_ended(root))
        if trace.get('route_reason'):
            self.assertEqual(call.telnyx_route_reason, trace['route_reason'])
            self.assertFalse(call.handled_call)
        for index, leg in enumerate(channels):
            key = root if not index else f'{root}-{index}'
            stored = call.channels.filtered(lambda row: row.sid == key)
            self.assertEqual([[e['status'], e['seconds']] for e in stored.telnyx_events], leg['events'])
            if index:
                self.assertEqual(stored.parent_channel.sid, root)
        winners = [leg for leg in channels[1:] if any(e[0] == 'completed' for e in leg['events'])]
        self.assertLessEqual(len(winners), 1)
        if winners:
            self.assertEqual(call.answered_pbx_user, self.agents[winners[0]['agent']])
        else:
            self.assertFalse(call.answered_user)
        if 'queue' in expected:
            self.assertEqual(call.telnyx_queue_state, expected['queue'])
            self.assertEqual(call.telnyx_queue_agent, call.answered_pbx_user)
            self.assertFalse(queue._roster().telnyx_reserved_call)

    def test_abandoned_queue_notifies_each_missed_recipient_once(self):
        for index in (1, 2):
            self.agents[index].missed_calls_notify = True
        trace = next(case for case in self.traces if case['name'] == 'abandoned_queue')
        partner = self.env['res.partner'].create({'name': 'Known caller', 'company_id': self.env.company.id})
        for parent_first in (True, False):
            with patch.object(CoreCall, 'register_call_post_message', autospec=True) as post, \
                    patch.object(type(self.agents[1]), '_telnyx_registration_status',
                                 return_value={'registered': True}):
                self.replay(trace, parent_first, partner)
            recipients = [target for message in post.call_args_list
                          for target in message.kwargs.get('partner_ids', [])]
            self.assertCountEqual(recipients, [self.agents[i].user.partner_id.id for i in (1, 2)])
            self.assertEqual(len([msg for msg in post.call_args_list if msg.args[1] == partner]), 1)

    def test_answered_queue_does_not_report_losing_phone_as_missed(self):
        first, second = self.agents[1], self.agents[2]
        second.missed_calls_notify = True
        queue = self.env['connect.telnyx.queue'].create({
            'name': 'Parallel call', 'direct_agents': [(6, 0, (first | second).ids)], 'strategy': 'all'})
        send = self.calls._on_telnyx_call_status
        root = {'CallSid': 'v3:parallel-root', 'Direction': 'inbound', 'From': '+12025550101',
                'To': '+12025550102', 'CallStatus': 'in-progress'}
        call = self.calls.browse(send(root))
        with patch.object(type(first), '_telnyx_registration_status', return_value={'registered': True}):
            self.assertIn('<Dial', str(queue._render(root)))
        partner = self.env['res.partner'].create({'name': 'Queue caller', 'company_id': self.env.company.id})
        call.partner = partner
        queue._on_call_action(queue.id, dict(root, step='0', DialCallStatus='completed',
                                            DialCallSid='v3:winner'))
        with patch.object(CoreCall, 'register_call_post_message', autospec=True) as post:
            send(dict(root, CallStatus='completed', CallDuration='13'))
            send(dict(root, CallSid='v3:loser', ParentCallSid=root['CallSid'],
                      To=self.address(second), CallStatus='no-answer'))
            self.assertEqual(call.status, 'completed')
            self.assertFalse(call.answered_user)
            self.assertFalse(any(msg.kwargs.get('partner_ids') for msg in post.call_args_list))
            send(dict(root, CallSid='v3:winner', ParentCallSid=root['CallSid'],
                      To=self.address(first), CallStatus='completed', CallDuration='8'))
        notes = [msg for msg in post.call_args_list if msg.args[1] == partner]
        self.assertEqual(len(notes), 1)
        self.assertIn('answered by: ' + first.user.name, notes[0].kwargs['body'])
        self.assertEqual(call.answered_user, first.user)
        self.assertEqual(call.telnyx_queue_agent, first)
        self.assertEqual(call.duration, 13)

    def _check_late_parallel_answer(self, route, winner_first=False):
        first, second = self.agents[1], self.agents[2]
        (first | second).write({'missed_calls_notify': True})
        send = self.calls._on_telnyx_call_status
        root = {'CallSid': 'v3:late-root', 'Direction': 'inbound', 'From': '+12025550101',
                'To': '+12025550102', 'CallStatus': 'in-progress'}
        call = self.calls.browse(send(root))
        with patch.object(type(first), '_telnyx_registration_status', return_value={'registered': True}):
            self.assertIn('<Dial', str(route._render(root)))
        partner = self.env['res.partner'].create({'name': 'Late result', 'company_id': self.env.company.id})
        call.partner = partner
        with patch.object(CoreCall, 'register_call_post_message', autospec=True) as post:
            loser = dict(root, CallSid='v3:loser', ParentCallSid=root['CallSid'],
                         To=self.address(second), CallStatus='no-answer')
            winner = dict(root, CallSid='v3:winner', ParentCallSid=root['CallSid'],
                          To=self.address(first), CallStatus='completed', CallDuration='8')
            if not winner_first:
                send(loser)
            send(dict(root, CallStatus='completed', CallDuration='13'))
            if winner_first:
                send(winner)
            route._on_call_action(route.id, dict(root, step='0', DialCallStatus='completed', DialCallSid='v3:winner'))
            send(loser if winner_first else winner)
        self.assertFalse(any(msg.kwargs.get('partner_ids') for msg in post.call_args_list))
        notes = [msg for msg in post.call_args_list if msg.args[1] == partner]
        self.assertEqual(len(notes), 1)
        self.assertIn('answered by: ' + first.user.name, notes[0].kwargs['body'])
        self.assertEqual(call.answered_user, first.user)

    def test_late_queue_answer_after_losing_leg_and_parent_end(self):
        self._check_late_parallel_answer(self.env['connect.telnyx.queue'].create({
            'name': 'Queue', 'strategy': 'all', 'direct_agents': [(6, 0, [self.agents[i].id for i in (1, 2)])]}))

    def test_late_group_answer_after_losing_leg_and_parent_end(self):
        self._check_late_parallel_answer(self.env['connect.telnyx.ring_group'].create({
            'name': 'Group', 'strategy': 'all',
            'members': [(0, 0, {'employee': self.agents[i].id}) for i in (1, 2)]}))

    def _parallel_flow(self):
        return self.env['connect.telnyx.callflow'].create({
            'name': 'Ring users', 'ring_users': [(6, 0, [self.agents[i].id for i in (1, 2)])]})

    def test_personal_and_salesperson_parallel_devices_wait_for_the_winner(self):
        self._check_personal_devices('parallel')

    def test_personal_sequential_devices_wait_for_the_winner(self):
        self._check_personal_devices('sequence')

    def _check_personal_devices(self, strategy):
        owner = self.agents[1]
        owner.with_context(no_telnyx_create=True).write({
            'telnyx_sip_enabled': True, 'telnyx_sip_username': 'second-device',
            'telnyx_ring_strategy': strategy, 'missed_calls_notify': True})
        caller = self.env['res.partner'].create({
            'name': 'Known caller', 'phone': '+12025550117', 'company_id': self.env.company.id,
            'user_id': owner.user.id})
        flow = self.env['connect.telnyx.callflow'].create({'name': 'Owner', 'route_to_salesperson': True})
        send = self.calls._on_telnyx_call_status
        routes = (owner._telnyx_render, flow._render) if strategy == 'parallel' else (owner._telnyx_render,)
        for index, render in enumerate(routes):
            for winner_first in (True, False):
                sid = f'v3:personal-{index}-{int(winner_first)}'
                root = {'CallSid': sid, 'Direction': 'inbound', 'From': caller.phone,
                        'To': '+12025550102', 'CallStatus': 'in-progress'}
                call = self.calls.browse(send(root))
                call.partner = caller
                with patch.object(type(owner), '_telnyx_registration_status', return_value={'registered': True}):
                    if strategy == 'parallel':
                        self.assertEqual(str(render(root)).count('<Sip '), 2)
                    else:
                        self.assertIn(owner.telnyx_client_username, render(root))
                        action = dict(root, DialCallSid=sid + '-web', DialCallStatus='no-answer')
                        self.assertIn('sip:second-device@', owner._telnyx_on_call_action(owner.id, action))
                loser = dict(root, CallSid=sid + '-web', ParentCallSid=sid,
                             To=self.address(owner), CallStatus='no-answer')
                winner = dict(root, CallSid=sid + '-sip', ParentCallSid=sid,
                              To='sip:second-device@example.test', CallStatus='completed', CallDuration='8')
                with patch.object(CoreCall, 'register_call_post_message', autospec=True) as post:
                    send(winner if winner_first else loser)
                    send(dict(root, CallStatus='completed', CallDuration='13'))
                    send(loser if winner_first else winner)
                self.assertFalse(any(msg.kwargs.get('partner_ids') for msg in post.call_args_list))
                notes = [msg for msg in post.call_args_list if msg.args[1] == caller]
                self.assertEqual(len(notes), 1)
                self.assertIn('answered by: ' + owner.user.name, notes[0].kwargs['body'])

    def _check_late_missed_recipient(self, route, finished=False):
        first, second = self.agents[1], self.agents[2]
        (first | second).write({'missed_calls_notify': True})
        send = self.calls._on_telnyx_call_status
        root = {'CallSid': 'v3:missed', 'Direction': 'inbound', 'From': '+12025550101',
                'To': '+12025550102', 'CallStatus': 'in-progress'}
        call = self.calls.browse(send(root))
        caller = self.env['res.partner'].create({'name': 'No answer', 'company_id': self.env.company.id})
        call.partner = caller
        with patch.object(type(first), '_telnyx_registration_status', return_value={'registered': True}):
            self.assertIn('<Dial', str(route._render(root)))
        with patch.object(CoreCall, 'register_call_post_message', autospec=True) as post:
            if finished:
                response = route._on_call_action(route.id, dict(root, step='0', DialCallStatus='no-answer'))
                if route.strategy == 'ordered':
                    self.assertIn('<Dial', str(response))
                    route._on_call_action(route.id, dict(root, step='1', DialCallStatus='no-answer'))
                send(dict(root, CallStatus='completed'))
            send(dict(root, CallSid='v3:early', ParentCallSid=root['CallSid'],
                      To=self.address(first), CallStatus='no-answer'))
            if not finished:
                send(dict(root, CallStatus='completed'))
            self.assertTrue(call.telnyx_registration_due)
            late = dict(root, CallSid='v3:late', ParentCallSid=root['CallSid'],
                        To=self.address(second), CallStatus='no-answer')
            if finished:
                send(late)
            call.telnyx_registration_due = fields.Datetime.now()
            self.calls._expire_telnyx_queues()
            self.assertFalse(call.telnyx_registration_due)
            if not finished:
                send(late)
            self.calls._expire_telnyx_queues()
        recipients = [partner for msg in post.call_args_list for partner in msg.kwargs.get('partner_ids', [])]
        self.assertCountEqual(recipients, (first | second).user.partner_id.ids)
        notes = [msg for msg in post.call_args_list if msg.args[1] == caller]
        self.assertEqual(len(notes), 1)
        self.assertIn('No-answer', notes[0].kwargs['body'])

    def test_queue_parent_completed_after_unsuccessful_dial_before_missed_children(self):
        self._check_late_missed_recipient(self.env['connect.telnyx.queue'].create({
            'name': 'Queue', 'strategy': 'all',
            'direct_agents': [(6, 0, [self.agents[i].id for i in (1, 2)])]}), finished=True)

    def test_group_parent_completed_after_unsuccessful_dial_before_missed_children(self):
        self._check_late_missed_recipient(self.env['connect.telnyx.ring_group'].create({
            'name': 'Group', 'strategy': 'all',
            'members': [(0, 0, {'employee': self.agents[i].id}) for i in (1, 2)]}), finished=True)

    def test_ordered_group_parent_completed_before_missed_children(self):
        self._check_late_missed_recipient(self.env['connect.telnyx.ring_group'].create({
            'name': 'Group', 'strategy': 'ordered',
            'members': [(0, 0, {'employee': self.agents[i].id}) for i in (1, 2)]}), finished=True)

    def test_late_missed_flow_recipient_after_registration_timeout(self):
        self._check_late_missed_recipient(self._parallel_flow())

    def test_late_missed_queue_recipient_after_registration_timeout(self):
        self._check_late_missed_recipient(self.env['connect.telnyx.queue'].create({
            'name': 'No answer', 'strategy': 'all',
            'direct_agents': [(6, 0, [self.agents[i].id for i in (1, 2)])]}))

    def test_late_flow_answer_after_losing_leg_and_parent_end(self):
        self._check_late_parallel_answer(self._parallel_flow())

    def test_flow_completed_winner_before_dial_and_losing_leg_registers_once(self):
        self._check_late_parallel_answer(self._parallel_flow(), winner_first=True)

    def test_queue_completed_winner_before_dial_and_losing_leg_registers_once(self):
        self._check_late_parallel_answer(self.env['connect.telnyx.queue'].create({
            'name': 'Queue', 'strategy': 'all', 'direct_agents': [(6, 0, [self.agents[i].id for i in (1, 2)])]}),
            winner_first=True)

    def test_group_completed_winner_before_dial_and_losing_leg_registers_once(self):
        self._check_late_parallel_answer(self.env['connect.telnyx.ring_group'].create({
            'name': 'Group', 'strategy': 'all',
            'members': [(0, 0, {'employee': self.agents[i].id}) for i in (1, 2)]}), winner_first=True)

    def test_queue_answer_before_dial_registers_only_once(self):
        first, second = self.agents[1], self.agents[2]
        queue = self.env['connect.telnyx.queue'].create({
            'name': 'Parallel', 'direct_agents': [(6, 0, (first | second).ids)], 'strategy': 'all'})
        send = self.calls._on_telnyx_call_status
        root = {'CallSid': 'v3:root', 'Direction': 'inbound', 'From': '+12025550101',
                'To': '+12025550102', 'CallStatus': 'in-progress'}
        call = self.calls.browse(send(root))
        with patch.object(type(first), '_telnyx_registration_status', return_value={'registered': True}):
            self.assertIn('<Dial', str(queue._render(root)))
        partner = self.env['res.partner'].create({'name': 'Queue caller', 'company_id': self.env.company.id})
        call.partner = partner
        leg = dict(root, CallSid='v3:first', ParentCallSid=root['CallSid'], To=self.address(first))
        send(leg)
        queue._on_call_action(queue.id, dict(root, step='0', DialCallStatus='completed', DialCallSid=leg['CallSid']))
        with patch.object(CoreCall, 'register_call_post_message', autospec=True) as post:
            send(dict(leg, CallStatus='completed', CallDuration='8'))
            send(dict(root, CallStatus='completed', CallDuration='13'))
            send(dict(leg, CallSid='v3:second', To=self.address(second), CallStatus='no-answer'))
        notes = [msg for msg in post.call_args_list if msg.args[1] == partner]
        self.assertEqual(len(notes), 1)
        self.assertIn('answered by: ' + first.user.name, notes[0].kwargs['body'])

    def _check_group_dial_before_legs(self, **dial):
        first, second = self.agents[1], self.agents[2]
        second.missed_calls_notify = True
        group = self.env['connect.telnyx.ring_group'].create({
            'name': 'Parallel group', 'strategy': 'all',
            'members': [(0, 0, {'employee': agent.id}) for agent in (first, second)]})
        send = self.calls._on_telnyx_call_status
        root = {'CallSid': 'v3:group-root', 'Direction': 'inbound', 'From': '+12025550101',
                'To': '+12025550102', 'CallStatus': 'in-progress'}
        call = self.calls.browse(send(root))
        self.assertIn('<Dial', str(group._render(root)))
        partner = self.env['res.partner'].create({'name': 'Group caller', 'company_id': self.env.company.id})
        call.partner = partner
        group._on_call_action(group.id, dict(root, step='0', DialCallStatus='completed', **dial))
        with patch.object(CoreCall, 'register_call_post_message', autospec=True) as post:
            send(dict(root, CallStatus='completed', CallDuration='13'))
            send(dict(root, CallSid='v3:group-loser', ParentCallSid=root['CallSid'],
                      To=self.address(second), CallStatus='no-answer'))
            self.assertEqual(call.status, 'completed')
            self.assertFalse(call.answered_user)
            self.assertFalse(any(msg.kwargs.get('partner_ids') for msg in post.call_args_list))
            send(dict(root, CallSid='v3:group-winner', ParentCallSid=root['CallSid'],
                      To=self.address(first), CallStatus='completed', CallDuration='8'))
        self.assertEqual(call.answered_user, first.user)
        notes = [msg for msg in post.call_args_list if msg.args[1] == partner]
        self.assertEqual(len(notes), 1)
        self.assertIn('answered by: ' + first.user.name, notes[0].kwargs['body'])
        self.assertEqual(call.telnyx_result, 'answered')
        self.assertTrue(call.handled_call)
        self.assertEqual(call.duration, 13)

    def test_group_dial_answer_before_losing_phone_does_not_notify_missed(self):
        self._check_group_dial_before_legs(DialCallSid='v3:group-winner')

    def test_group_dial_without_sid_waits_for_the_winner(self):
        self._check_group_dial_before_legs()

    def test_parent_recording_before_answer_on_two_live_calls(self):
        first, second = self.agents[1], self.agents[2]
        send = self.calls._on_telnyx_call_status
        recordings = self.env['connect.recording']
        roots = [{'CallSid': f'v3:line-{i}', 'Direction': 'inbound', 'From': '+12025550101',
                  'To': '+12025550102', 'CallStatus': 'in-progress'} for i in (1, 2)]
        calls = [self.calls.browse(send(root)) for root in roots]
        with patch.object(type(self.calls), 'register_call'), \
                patch.object(type(recordings), '_queue_telnyx_archive') as archive:
            for root, call in zip(roots, calls):
                sid = root['CallSid']
                send(dict(root, CallSid=sid + '-miss', ParentCallSid=sid,
                          To=self.address(second), CallStatus='no-answer'))
                recordings._on_telnyx_recording_status({
                    'CallSid': sid, 'RecordingSid': sid + '-rec', 'RecordingStatus': 'completed'})
                self.assertFalse(call.recording_ids.called_user)
            for root, call in zip(reversed(roots), reversed(calls)):
                sid = root['CallSid']
                send(dict(root, CallStatus='completed'))
                send(dict(root, CallSid=sid + '-answer', ParentCallSid=sid,
                          To=self.address(first), CallStatus='completed'))
                self.assertEqual(call.recording_ids.called_user, first.user)
                self.assertTrue(compat.has_access(call.recording_ids.with_user(first.user), 'read'))
                self.assertFalse(compat.has_access(call.recording_ids.with_user(second.user), 'read'))
                self.assertEqual(call.recording_ids.call_sid, sid)
                if call == calls[1]:
                    self.assertFalse(calls[0].recording_ids.called_user)
            self.assertEqual(archive.call_count, 2)

    def test_incoming_alert_only_for_a_new_live_offer(self):
        root = {'CallSid': 'v3:alerts', 'Direction': 'inbound', 'From': '+12025550101',
                'To': '+12025550102', 'CallStatus': 'in-progress'}
        child = dict(root, CallSid='v3:first', ParentCallSid=root['CallSid'],
                     To=self.address(self.agents[1]), CallStatus='initiated')
        send = self.calls._on_telnyx_call_status
        with patch.object(type(self.env['connect.channel']), '_telnyx_connect_notify') as alert, \
                patch.object(type(self.calls), 'register_call'):
            send(root)
            send(child)
            send(child)
            parallel = dict(child, CallSid='v3:parallel')
            send(parallel)
            alert.assert_called_once()
            send(dict(child, CallStatus='busy'))
            send(dict(parallel, CallStatus='no-answer'))
            send(dict(child, CallSid='v3:retry'))
            self.assertEqual(alert.call_count, 2)
            send(dict(root, CallStatus='completed'))
            send(dict(child, CallSid='v3:late', To=self.address(self.agents[2])))
            self.assertEqual(alert.call_count, 2)

    def test_delayed_offer_does_not_alert_after_a_colleague_answers(self):
        root = {'CallSid': 'v3:delayed', 'Direction': 'inbound', 'From': '+12025550101',
                'To': '+12025550102', 'CallStatus': 'in-progress'}
        first, second, third = [
            dict(root, CallSid=f'v3:delayed-{index}', ParentCallSid=root['CallSid'],
                 To=self.address(self.agents[index]), CallStatus='initiated') for index in (1, 2, 3)]
        send = self.calls._on_telnyx_call_status
        with patch.object(type(self.env['connect.channel']), '_telnyx_connect_notify') as alert:
            send(root)
            send(first)
            alert.assert_called_once()
            call = self.calls.browse(send(dict(first, CallStatus='in-progress')))
            send(second)
            alert.assert_called_once()
            self.assertEqual(call.status, 'in-progress')
            # A transfer rings its recipient before the operator's leg ends.
            call.channels.filtered(lambda leg: leg.sid == first['CallSid']).telnyx_forward_status = 'requested'
            send(third)
            self.assertEqual(alert.call_count, 2)

    def test_incoming_sip_offer_alerts_once_with_or_without_scheme(self):
        send = self.calls._on_telnyx_call_status
        for index, prefixes in enumerate((('', 'sip:'), ('sip:', ''))):
            root = {'CallSid': f'v3:sip-{index}', 'Direction': 'inbound', 'From': '+12025550101',
                    'To': '+12025550102', 'CallStatus': 'in-progress'}
            send(root)
            with patch.object(type(self.env['connect.channel']), '_telnyx_connect_notify',
                              autospec=True) as alert:
                for prefix in prefixes:
                    send(dict(root, CallSid=f'v3:alert-{index}', ParentCallSid=root['CallSid'],
                              To=f'{prefix}{self.agents[1].telnyx_client_username}@sip.telnyx.com',
                              CallStatus='initiated'))
                    alert.assert_called_once()
                self.assertEqual(alert.call_args.args[0].called_user, self.agents[1].user)

    def test_outgoing_completed_duration_correction_registers_once(self):
        event = {'CallSid': 'v3:duration-root', 'Direction': 'outbound-api',
                 'From': '+12025550101', 'To': '+12025550102', 'CallStatus': 'completed'}
        with patch.object(type(self.calls), 'register_call') as register:
            call = self.calls.browse(self.calls._on_telnyx_call_status(dict(event, CallDuration='3')))
            self.assertEqual(call.direction, 'outgoing')
            self.assertEqual(call.duration, 3)
            register.assert_called_once()
            for seconds in ('7', '7', '3'):
                self.assertEqual(self.calls._on_telnyx_call_status(dict(event, CallDuration=seconds)), call.id)
                self.assertEqual(call.duration, 7)
                self.assertEqual(call.channels.duration, 7)
                register.assert_called_once()
            self.assertEqual(call.channels.telnyx_events, [
                {'status': 'completed', 'seconds': 3}, {'status': 'completed', 'seconds': 7}])

    def test_child_duration_correction_preserves_parent_and_outcome_changes(self):
        root = {'CallSid': 'v3:duration-parent', 'Direction': 'outbound-api',
                'From': '+12025550101', 'To': '+12025550102'}
        child = dict(root, CallSid='v3:duration-child', ParentCallSid=root['CallSid'], Direction='outbound-dial')
        with patch.object(type(self.calls), 'register_call') as register:
            call = self.calls.browse(self.calls._on_telnyx_call_status(dict(root, CallStatus='in-progress')))
            self.calls._on_telnyx_call_status(dict(child, CallStatus='busy'))
            self.calls._on_telnyx_call_status(dict(child, CallStatus='completed', CallDuration='3'))
            self.assertEqual(call.status, 'completed')
            self.calls._on_telnyx_call_status(dict(child, CallStatus='completed', CallDuration='5'))
            self.assertEqual(call.channels.filtered('parent_channel').duration, 5)
            self.assertEqual(call.duration, 0)
            register.assert_not_called()
            self.calls._on_telnyx_call_status(dict(root, CallStatus='completed', CallDuration='15'))
            register.assert_called_once()
            self.calls._on_telnyx_call_status(dict(child, CallStatus='completed', CallDuration='7'))
            self.assertEqual(call.channels.filtered('parent_channel').duration, 7)
            self.assertEqual(call.duration, 15)
            register.assert_called_once()

    def test_ai_api_origin_resolves_destination_once_in_wizard_company(self):
        office = self.env['res.company'].create({'name': 'AI outbound office'})
        partners = self.env['res.partner']
        sender = partners.create({'name': 'Office line', 'company_id': office.id, 'phone': '+12025550183'})
        customer = partners.create({'name': 'Callee', 'company_id': office.id, 'phone': '+12025550184'})
        customer.copy({'name': 'Other office', 'company_id': self.env.company.id, 'phone': customer.phone})
        # Match the channel persisted by ai_call_wizard before the first status.
        channel = self.env['connect.channel'].create({
            'sid': 'v3:ai-origin', 'technical_direction': 'outbound-api', 'status': 'initiated',
            'telnyx_origin_company_id': office.id, 'caller': sender.phone, 'called': customer.phone})
        with patch.object(type(self.calls), 'register_call'):
            call = self.calls.browse(self.calls._on_telnyx_call_status({
                'CallSid': channel.sid, 'CallStatus': 'ringing'}))
            self.assertEqual(call.direction, 'outgoing')
            self.assertEqual(call.routing_company_id, office)
            self.assertEqual(call.company_id, office)
            self.assertEqual(channel.partner, customer)
            self.assertEqual(call.partner, customer)
            customer.phone = False
            with patch.object(type(self.calls), '_telnyx_scoped_partner') as lookup:
                result = self.calls._on_telnyx_call_status({
                    'CallSid': channel.sid, 'CallStatus': 'completed', 'CallDuration': '12'})
                lookup.assert_not_called()
            self.assertEqual(result, call.id)
            self.assertEqual(call.partner, customer)
            self.assertEqual(call.routing_company_id, office)

    def test_ai_api_origin_keeps_explicit_contact_on_shared_number(self):
        selected = self.env['res.partner'].create({
            'name': 'Selected AI callee', 'company_id': False, 'phone': '+12025550185'})
        selected.copy({'name': 'Same phone', 'phone': selected.phone})
        channel = self.env['connect.channel'].create({
            'sid': 'v3:ai-selected', 'technical_direction': 'outbound-api', 'status': 'initiated',
            'telnyx_origin_company_id': self.env.company.id, 'partner': selected.id,
            'caller': '+12025550186', 'called': selected.phone})
        call = self.calls.browse(self.calls._on_telnyx_call_status({
            'CallSid': channel.sid, 'Direction': 'outbound-api', 'CallStatus': 'in-progress',
            'From': channel.caller, 'To': channel.called}))
        self.assertEqual(call.routing_company_id, self.env.company)
        self.assertEqual(call.partner, selected)
        self.assertEqual(channel.partner, selected)

    def test_captured_progress_and_reordered_end(self):
        with patch.object(type(self.calls), 'register_call'), \
                patch.object(type(self.env['connect.channel']), '_telnyx_connect_notify'), \
                patch.object(type(self.agents[1]), '_telnyx_registration_status',
                             return_value={'registered': True}):
            for trace in self.traces:
                for parent_first in (False, True):
                    with self.subTest(case=trace['name'], parent_first=parent_first):
                        self.replay(trace, parent_first)
