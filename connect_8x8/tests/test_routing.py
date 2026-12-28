# -*- coding: utf-8 -*-
from unittest.mock import patch

from psycopg2.errors import DivisionByZero

from odoo.exceptions import AccessError, ValidationError
from odoo.tests import tagged
from odoo.tools import mute_logger

from odoo.addons.connect import compat

from .common import EightX8TestCommon


@tagged('post_install', '-at_install')
class TestEightX8Routing(EightX8TestCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.sales = cls._create_phone_user('eightx8_sales', phone='+15550100001')
        cls.support = cls._create_phone_user('eightx8_support', phone='+15550100002')
        cls.exten_sales = cls.env['connect.8x8.exten'].create({
            'number': '101', 'dst': 'connect.user,{}'.format(cls.sales.id)})
        cls.callflow = cls.env['connect.8x8.callflow'].create({
            'name': 'Main IVR',
            'prompt_message': 'Press one for sales.',
            'invalid_input_message': 'Wrong input.',
            'gather_input': True,
            'gather_digits': 1,
            'ring_users': [(6, 0, [cls.sales.id, cls.support.id])],
        })
        cls.env['connect.8x8.callflow_choice'].create({
            'callflow': cls.callflow.id, 'choice_digits': '1',
            'exten': cls.exten_sales.id})
        cls.number = cls.env['connect.8x8.number'].create({
            'phone_number': '+15550001234', 'destination': 'callflow',
            'callflow': cls.callflow.id})
        cls.user_number = cls.env['connect.8x8.number'].create({
            'phone_number': '+15550001235', 'destination': 'user',
            'user': cls.support.id})

    def _actions(self, flow):
        return [a['action'] for a in flow.actions]

    def test_inbound_call_creates_the_ledger_and_answers_with_the_menu(self):
        event = self._vca_event()['payload']
        flow = self._as_webhook('connect.call')._eightx8_on_call_action(event)
        self.assertEqual(self._actions(flow), ['sayAndCapture'])
        self.assertEqual(flow.client_action_id,
                         'callflow:{}:gather:0'.format(self.callflow.id))
        params = flow.actions[0]['params']
        self.assertEqual(params['promptMessage'], 'Press one for sales.')
        self.assertEqual(params['maxDigits'], 1)
        channel = self.env['connect.channel'].search([('sid', '=', 'call-1')])
        self.assertEqual(channel.technical_direction, 'inbound')
        self.assertEqual(channel.status, 'ringing')
        self.assertEqual(channel.call.direction, 'incoming')
        self.assertEqual(channel.eightx8_session_id, 'session-1')

    def test_number_routed_to_a_user_bridges_to_the_phone(self):
        event = self._vca_event(destination='+15550001235')['payload']
        flow = self._as_webhook('connect.call')._eightx8_on_call_action(event)
        self.assertEqual(self._actions(flow), ['makeCall'])
        self.assertEqual(flow.client_action_id,
                         'user:{}:dial'.format(self.support.id))
        params = flow.actions[0]['params']
        self.assertEqual(params['destination'], '+15550100002')
        # Default: the dialled virtual number is the caller ID.
        self.assertEqual(params['source'], '+15550001235')

    def test_bridge_callerid_can_pass_the_caller_number(self):
        self.env['connect.settings'].sudo().set_param(
            'eightx8_bridge_callerid', 'caller')
        event = self._vca_event(destination='+15550001235')['payload']
        flow = self._as_webhook('connect.call')._eightx8_on_call_action(event)
        self.assertEqual(flow.actions[0]['params']['source'], '+15550009999')

    def test_unknown_number_is_rejected_politely(self):
        event = self._vca_event(destination='+15550000000')['payload']
        flow = self._as_webhook('connect.call')._eightx8_on_call_action(event)
        self.assertEqual(self._actions(flow), ['say', 'hangup'])
        self.assertIn('not found', flow.actions[0]['params']['text'])

    def test_gather_routes_the_choice(self):
        event = self._vca_event(
            callStatus='ACTION_COMPLETED',
            clientActionId='callflow:{}:gather:0'.format(self.callflow.id),
            eventData={'dtmf': '1'})['payload']
        flow = self._as_webhook('connect.call')._eightx8_on_call_action(event)
        self.assertEqual(self._actions(flow), ['makeCall'])
        self.assertEqual(flow.actions[0]['params']['destination'], '+15550100001')
        self.assertEqual(flow.client_action_id,
                         'user:{}:dial'.format(self.sales.id))

    def test_gather_replays_the_menu_on_wrong_input(self):
        event = self._vca_event(
            callStatus='ACTION_COMPLETED',
            clientActionId='callflow:{}:gather:0'.format(self.callflow.id),
            dtmf='9')['payload']
        flow = self._as_webhook('connect.call')._eightx8_on_call_action(event)
        self.assertEqual(self._actions(flow), ['say', 'sayAndCapture'])
        self.assertEqual(flow.actions[0]['params']['text'], 'Wrong input.')
        self.assertEqual(flow.client_action_id,
                         'callflow:{}:gather:1'.format(self.callflow.id))

    def test_gather_gives_up_after_three_wrong_inputs(self):
        event = self._vca_event(
            callStatus='ACTION_COMPLETED',
            clientActionId='callflow:{}:gather:2'.format(self.callflow.id),
            eventData={'dtmf': '9'})['payload']
        flow = self._as_webhook('connect.call')._eightx8_on_call_action(event)
        # Falls through to ringing the first user.
        self.assertEqual(self._actions(flow), ['say', 'makeCall'])
        self.assertEqual(flow.client_action_id,
                         'callflow:{}:ring:0'.format(self.callflow.id))

    def test_gather_timeout_rings_the_users(self):
        event = self._vca_event(
            callStatus='ACTION_COMPLETED',
            clientActionId='callflow:{}:gather:0'.format(self.callflow.id),
            eventData={'dtmf': None})['payload']
        flow = self._as_webhook('connect.call')._eightx8_on_call_action(event)
        self.assertEqual(self._actions(flow), ['makeCall'])
        self.assertEqual(flow.actions[0]['params']['destination'], '+15550100001')

    def test_ring_sequence_moves_on_when_nobody_answered(self):
        Call = self._as_webhook('connect.call')
        # Caller leg plus an unanswered leg to the first user.
        Call._on_eightx8_call_status(self._vca_event()['payload'])
        Call._on_eightx8_call_status({
            'callId': 'call-2', 'sessionId': 'session-1',
            'callStatus': 'CALL_DISCONNECTED', 'callDirection': 'OUTBOUND',
            'source': '+15550001234', 'destination': '+15550100001'})
        leg = self.env['connect.channel'].search([('sid', '=', 'call-2')])
        self.assertEqual(leg.status, 'no-answer')
        self.assertEqual(leg.called_pbx_user, self.sales)
        event = self._vca_event(
            callStatus='ACTION_COMPLETED',
            clientActionId='callflow:{}:ring:0'.format(self.callflow.id))['payload']
        flow = Call._eightx8_on_call_action(event)
        self.assertEqual(self._actions(flow), ['makeCall'])
        self.assertEqual(flow.actions[0]['params']['destination'], '+15550100002')
        self.assertEqual(flow.client_action_id,
                         'callflow:{}:ring:1'.format(self.callflow.id))
        # Second user did not answer either: the flow ends.
        event = self._vca_event(
            callStatus='ACTION_COMPLETED',
            clientActionId='callflow:{}:ring:1'.format(self.callflow.id))['payload']
        flow = Call._eightx8_on_call_action(event)
        self.assertEqual(self._actions(flow), ['say', 'hangup'])

    def test_ring_sequence_hangs_up_after_an_answered_leg(self):
        Call = self._as_webhook('connect.call')
        Call._on_eightx8_call_status(self._vca_event()['payload'])
        Call._on_eightx8_call_status({
            'callId': 'call-2', 'sessionId': 'session-1',
            'callStatus': 'CALL_CONNECTED', 'callDirection': 'OUTBOUND',
            'source': '+15550001234', 'destination': '+15550100001'})
        event = self._vca_event(
            callStatus='ACTION_COMPLETED',
            clientActionId='callflow:{}:ring:0'.format(self.callflow.id))['payload']
        flow = Call._eightx8_on_call_action(event)
        self.assertEqual(self._actions(flow), ['hangup'])

    def test_ring_sequence_moves_on_after_an_event_of_the_bridged_leg(self):
        Call = self._as_webhook('connect.call')
        caller = self._vca_event()['payload']
        bridged = {
            'callId': 'call-2', 'sessionId': 'session-1', 'callDirection': 'OUTBOUND',
            'source': '+15550001234', 'destination': '+15550100001'}
        Call._on_eightx8_call_status(caller)
        Call._on_eightx8_call_status(dict(caller, callStatus='CALL_CONNECTED'))
        Call._on_eightx8_call_status(dict(bridged, callStatus='CALL_DISCONNECTED'))
        event = dict(
            bridged, callStatus='ACTION_COMPLETED',
            clientActionId='callflow:{}:ring:0'.format(self.callflow.id))
        flow = Call._eightx8_on_call_action(event)
        self.assertEqual(self._actions(flow), ['makeCall'])
        self.assertEqual(flow.actions[0]['params']['destination'], '+15550100002')
        # Our number, not the phone of the first user.
        self.assertEqual(flow.actions[0]['params']['source'], '+15550001234')
        flow = Call._eightx8_on_call_action(dict(
            event, clientActionId='user:{}:dial'.format(self.sales.id)))
        self.assertEqual(self._actions(flow), ['say', 'hangup'])

    def test_user_dial_action_reports_an_unanswered_call(self):
        Call = self._as_webhook('connect.call')
        Call._on_eightx8_call_status(self._vca_event()['payload'])
        event = self._vca_event(
            callStatus='ACTION_COMPLETED',
            clientActionId='user:{}:dial'.format(self.support.id))['payload']
        flow = Call._eightx8_on_call_action(event)
        self.assertEqual(self._actions(flow), ['say', 'hangup'])

    def test_disabled_phone_ends_the_call(self):
        self.support.with_context(no_clear_cache=True).write({
            'eightx8_phone_enabled': False})
        flow = self.support._eightx8_render({'source': '+1', 'destination': '+2'})
        self.assertEqual(self._actions(flow), ['say', 'hangup'])

    def test_greeting_is_spoken_before_bridging(self):
        self.support.with_context(no_clear_cache=True).write({
            'greeting_message': 'Hi there'})
        flow = self.support._eightx8_render(
            {'source': '+15550009999', 'destination': '+15550001235'})
        self.assertEqual(self._actions(flow), ['say', 'makeCall'])
        self.assertEqual(flow.actions[0]['params']['text'], 'Hi there')

    def test_session_summary_alone_builds_the_ledger(self):
        """With only the VSS webhook configured the call history is still
        complete."""
        self._as_webhook('connect.call')._on_eightx8_session_summary({
            'sessionId': 'session-9', 'sessionStatus': 'NO_ANSWER',
            'lastAction': 'MAKE_CALL',
            'details': {
                'CallA': {'CallId': 'call-9a', 'CallDirection': 'INBOUND',
                          'InitiatedTimestamp': '2026-10-20T10:00:00Z',
                          'Source': '+15550009999',
                          'Destination': '+15550001235',
                          'CallStatus': 'COMPLETED', 'CallDuration': 15},
                'CallB': {'CallId': 'call-9b', 'CallDirection': 'OUTBOUND',
                          'InitiatedTimestamp': '2026-10-20T10:00:03Z',
                          'Source': '+15550001235',
                          'Destination': '+15550100002',
                          'CallStatus': 'NO_ANSWER', 'CallDuration': 0},
            },
        })
        call = self.env['connect.call'].search(
            [('eightx8_session_id', '=', 'session-9')])
        self.assertEqual(len(call), 1)
        self.assertEqual(call.direction, 'incoming')
        self.assertEqual(call.status, 'no-answer')
        self.assertEqual(call.duration, 15)
        self.assertIn(self.support, call.called_pbx_users)
        self.assertEqual(len(call.channels), 2)

    def test_script_renders_json_with_request_values(self):
        script = self.env['connect.8x8.script'].create({
            'name': 'Echo', 'code_type': 'json',
            'callflow_json': '[{"action": "say", "params": {"text": "Hello {{ source }}"}}, {"action": "hangup"}]',
        })
        self.user_number.write({'destination': 'script', 'script': script.id})
        event = self._vca_event(destination='+15550001235')['payload']
        flow = self._as_webhook('connect.call')._eightx8_on_call_action(event)
        self.assertEqual(self._actions(flow), ['say', 'hangup'])
        self.assertEqual(flow.actions[0]['params']['text'], 'Hello +15550009999')
        self.assertEqual(flow.client_action_id, 'script:{}'.format(script.id))

    def test_script_python_builds_a_callflow(self):
        script = self.env['connect.8x8.script'].create({
            'name': 'Py', 'code_type': 'python',
            'python_code': "flow = Callflow()\nflow.say('Py')\nflow.hangup()\nself.callflow = flow\n",
        })
        flow = script._render({}, {})
        self.assertEqual(self._actions(flow), ['say', 'hangup'])

    def test_exten_preview_renders(self):
        self.assertIn('makeCall', self.exten_sales.dialplan)
        self.assertEqual(self.sales.eightx8_exten, self.exten_sales)
        self.assertEqual(self.sales.get_pbx_number(), '101')

    def test_late_events_keep_the_outcome(self):
        Call = self._as_webhook('connect.call')
        event = self._vca_event()['payload']
        Call._on_eightx8_call_status(dict(event, callStatus='CALL_CONNECTED'))
        Call._on_eightx8_call_status(event)
        leg = self.env['connect.channel'].search([('sid', '=', 'call-1')])
        self.assertEqual(leg.status, 'in-progress')
        leg.status = 'busy'
        Call._on_eightx8_call_status(dict(event, callStatus='CALL_DISCONNECTED'))
        self.assertEqual(leg.status, 'busy')

    def test_notification_names_the_real_caller(self):
        partner = self.env['res.partner'].create({
            'name': 'Real Caller', 'phone': '+15550009999'})
        Call = self._as_webhook('connect.call')
        Call._on_eightx8_call_status(self._vca_event()['payload'])
        with patch.object(
                type(self.env['bus.bus']), '_sendone', autospec=True) as send:
            Call._on_eightx8_call_status({
                'callId': 'call-2', 'sessionId': 'session-1',
                'callStatus': 'CALL_INITIATED', 'callDirection': 'OUTBOUND',
                'source': '+15550001234', 'destination': '+15550100001'})
        messages = [c.args[3]['message'] for c in send.call_args_list
                    if c.args[2] == 'connect_notify']
        self.assertEqual(len(messages), 1)
        self.assertIn(partner.name, messages[0])

    def test_voice_of_another_provider_is_not_sent(self):
        self.support.with_context(no_clear_cache=True).write({
            'greeting_message': 'Hi', 'voice': 'Polly.Joanna'})
        flow = self.support._eightx8_render({'destination': '+15550001235'})
        self.assertEqual(flow.actions[0]['params']['voiceProfile'],
                         self.env['connect.settings'].eightx8_get_system_voice())
        self.support.with_context(no_clear_cache=True).write({'voice': 'en-GB-Emma'})
        flow = self.support._eightx8_render({'destination': '+15550001235'})
        self.assertEqual(flow.actions[0]['params']['voiceProfile'], 'en-GB-Emma')

    def test_script_function_sees_the_script_names(self):
        script = self.env['connect.8x8.script'].create({
            'name': 'Function', 'code_type': 'python',
            'python_code': "flow = Callflow()\ndef build():\n    flow.say(request['source'])\n"
                           "build()\nself.callflow = flow\n",
        })
        flow = script._render({'source': '+15550009999'})
        self.assertEqual(flow.actions[0]['params']['text'], '+15550009999')

    def test_deleted_callflow_ends_the_call(self):
        self.number.destination = False
        flow_id = self.callflow.id
        self.callflow.unlink()
        flow = self._as_webhook('connect.call')._eightx8_on_call_action(
            self._vca_event(
                callStatus='ACTION_COMPLETED', eventData={'dtmf': '1'},
                clientActionId='callflow:{}:gather:0'.format(flow_id))['payload'])
        self.assertEqual(self._actions(flow), ['say', 'hangup'])

    def test_routing_error_keeps_the_logged_call(self):
        def fail(_self, *args, **kwargs):
            _self.env.cr.execute('SELECT 1/0')

        with patch.object(type(self.number), '_route_call', autospec=True,
                          side_effect=fail), mute_logger('odoo.sql_db'):
            try:
                self._as_webhook('connect.call')._eightx8_on_call_action(
                    self._vca_event()['payload'])
            except DivisionByZero:
                pass
        self.assertTrue(self.env['connect.channel'].search(
            [('sid', '=', 'call-1')]).call)

    def test_saving_a_script_does_not_run_it(self):
        Script = self.env['connect.8x8.script']
        Script.create({
            'name': 'Needs a call', 'code_type': 'python',
            'python_code': "raise ValueError(request['source'])"})
        with self.assertRaises(ValidationError):
            Script.create({
                'name': 'Broken', 'code_type': 'python', 'python_code': 'def ('})

    def test_script_source_is_for_administrators(self):
        script = self.env['connect.8x8.script'].create({
            'name': 'Private', 'code_type': 'python', 'python_code': 'pass'})
        self._grant_group(self.sales.user, 'connect.group_user')
        compat.invalidate_recordset(script)
        employee_script = script.with_user(self.sales.user)
        self.assertEqual(employee_script.name, 'Private')
        with self.assertRaises(AccessError):
            employee_script.read(['python_code'])

    def test_number_needs_the_international_form(self):
        with self.assertRaises(ValidationError):
            self.env['connect.8x8.number'].create({'phone_number': '15550001236'})

    def test_failed_step_leaves_the_transaction_usable(self):
        def fail(_self, *args, **kwargs):
            _self.env.cr.execute('SELECT 1/0')

        event = self._vca_event(
            callStatus='ACTION_COMPLETED', eventData={'dtmf': '1'},
            clientActionId='callflow:{}:gather:0'.format(self.callflow.id))['payload']
        with patch.object(type(self.callflow), '_gather_action', autospec=True,
                          side_effect=fail), mute_logger('odoo.sql_db'):
            try:
                self._as_webhook('connect.call')._eightx8_on_call_action(event)
            except DivisionByZero:
                pass
        self.env.cr.execute('SELECT 1')

    def test_session_summary_registers_the_call_once(self):
        payload = {
            'sessionId': 'session-once', 'sessionStatus': 'NO_ANSWER',
            'details': {
                'callA': {'callId': 'once-a', 'callDirection': 'INBOUND',
                          'initiatedTimestamp': '2026-10-20T10:00:00Z',
                          'source': '+15550009999', 'destination': '+15550001235',
                          'callStatus': 'COMPLETED', 'callDuration': 15},
                'callB': {'callId': 'once-b', 'callDirection': 'OUTBOUND',
                          'initiatedTimestamp': '2026-10-20T10:00:03Z',
                          'source': '+15550001235', 'destination': '+15550100002',
                          'callStatus': 'NO_ANSWER', 'callDuration': 0}}}
        Call = self._as_webhook('connect.call')
        statuses = []
        with patch.object(
                type(self.env['connect.call']), 'register_call', autospec=True,
                side_effect=lambda _self, channel, params: statuses.append(
                    channel.call.status)):
            Call._on_eightx8_session_summary(payload)
            Call._on_eightx8_session_summary(payload)
        self.assertEqual(statuses, ['no-answer'])

    def test_summary_after_the_status_events_registers_nothing_new(self):
        Call = self._as_webhook('connect.call')
        caller = self._vca_event(destination='+15550001235')['payload']
        bridged = {
            'callId': 'call-2', 'sessionId': 'session-1', 'callDirection': 'OUTBOUND',
            'source': '+15550001235', 'destination': '+15550100002'}
        statuses = []
        with patch.object(
                type(self.env['connect.call']), 'register_call', autospec=True,
                side_effect=lambda _self, channel, params: statuses.append(
                    channel.call.status)):
            Call._on_eightx8_call_status(caller)
            Call._on_eightx8_call_status(dict(bridged, callStatus='CALL_INITIATED'))
            Call._on_eightx8_call_status(dict(bridged, callStatus='CALL_DISCONNECTED'))
            Call._on_eightx8_call_status(dict(caller, callStatus='CALL_DISCONNECTED'))
            Call._on_eightx8_session_summary({
                'sessionId': 'session-1', 'sessionStatus': 'BUSY',
                'details': {
                    'callA': dict(caller, callStatus='COMPLETED', callDuration=3,
                                  initiatedTimestamp='2026-10-20T10:00:00Z'),
                    'callB': dict(bridged, callStatus='BUSY', callDuration=0,
                                  initiatedTimestamp='2026-10-20T10:00:03Z')}})
        self.assertEqual(statuses, ['no-answer'])
        call = self.env['connect.call'].search([('eightx8_session_id', '=', 'session-1')])
        self.assertEqual(call.channels.filtered('parent_channel').status, 'busy')

    def test_own_number_is_not_the_contact_of_the_call(self):
        self.env['res.partner'].create({'name': 'Own company', 'phone': '+15550001235'})
        Call = self._as_webhook('connect.call')
        Call._on_eightx8_call_status(
            self._vca_event(source='+15550007771', destination='+15550001235')['payload'])
        Call._on_eightx8_call_status({
            'callId': 'call-2', 'sessionId': 'session-1',
            'callStatus': 'CALL_INITIATED', 'callDirection': 'OUTBOUND',
            'source': '+15550001235', 'destination': '+15550100002'})
        leg = self.env['connect.channel'].search([('sid', '=', 'call-2')])
        self.assertEqual(leg.called_pbx_user, self.support)
        self.assertFalse(leg.partner)
        self.assertFalse(leg.call.partner)

    def test_archived_user_is_not_called(self):
        self.support.with_context(no_clear_cache=True).write({'active': False})
        flow = self._as_webhook('connect.call')._eightx8_on_call_action(
            self._vca_event(destination='+15550001235')['payload'])
        self.assertEqual(self._actions(flow), ['say', 'hangup'])

    def test_copies_do_not_take_the_extension(self):
        exten = self.env['connect.8x8.exten'].create({
            'number': '191', 'dst': 'connect.8x8.callflow,{}'.format(self.callflow.id)})
        self.assertEqual(self.callflow.exten, exten)
        self.assertFalse(self.callflow.copy().exten)
        script = self.env['connect.8x8.script'].create({'name': 'Copied'})
        self.env['connect.8x8.exten'].create({
            'number': '192', 'dst': 'connect.8x8.script,{}'.format(script.id)})
        self.assertTrue(script.exten)
        self.assertFalse(script.copy().exten)

    def test_full_number_extension_works_without_the_plus(self):
        self.env['connect.8x8.exten'].create({
            'number': '15550001299', 'dst': 'connect.user,{}'.format(self.support.id)})
        flow = self._as_webhook('connect.call')._eightx8_on_call_action(
            self._vca_event(destination='+15550001299')['payload'])
        self.assertEqual(self._actions(flow), ['makeCall'])

    def test_menu_without_ring_users_ends_politely(self):
        self.callflow.ring_users = False
        flow = self._as_webhook('connect.call')._eightx8_on_call_action(
            self._vca_event(
                callStatus='ACTION_COMPLETED', eventData={'dtmf': None},
                clientActionId='callflow:{}:gather:0'.format(self.callflow.id))['payload'])
        self.assertIn('could not connect', flow.actions[0]['params']['text'])

    def test_script_preview_does_not_run_the_code(self):
        script = self.env['connect.8x8.script'].create({
            'name': 'Side effect', 'code_type': 'python',
            'python_code': "self.description = 'ran'"})
        exten = self.env['connect.8x8.exten'].create({
            'number': '190', 'dst': 'connect.8x8.script,{}'.format(script.id)})
        self.assertIn('only during a call', exten.dialplan)
        self.assertFalse(script.description)

    def test_copied_menu_keeps_its_choices(self):
        copied = self.callflow.copy()
        self.assertEqual(
            copied.choices.mapped('choice_digits'),
            self.callflow.choices.mapped('choice_digits'))
        self.assertTrue(copied.choices)

    def test_script_debug_log_hides_signed_links(self):
        self.env['connect.settings'].sudo().set_param('debug_mode', True)
        script = self.env['connect.8x8.script'].create({
            'name': 'Signed', 'callflow_json':
            '[{"action": "playFile", "params": '
            '{"fileUrl": "https://media.example.test/a?signature=hidden"}}]'})
        flow = script._render({}, {})
        self.assertIn('hidden', flow.actions[0]['params']['fileUrl'])
        logs = self.env['connect.debug'].sudo().search(
            [('message', 'like', 'Callflow render result')], order='id desc', limit=1)
        self.assertTrue(logs)
        self.assertNotIn('hidden', logs.message)
