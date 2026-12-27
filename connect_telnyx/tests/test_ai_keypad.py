from odoo.addons.connect import compat
from datetime import timedelta
from unittest.mock import patch
from xml.etree import ElementTree

from odoo import fields
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import Form, new_test_user, tagged

from ..models.ai_keypad import REFUSED, SPOKEN_CODES, TOOL, invitation_reply
from ..models.queue_agent import SIGNED_DOMAIN
from .test_ai_assistant import TelnyxAssistantCommon


@tagged('post_install', '-at_install')
class TestTelnyxKeypad(TelnyxAssistantCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.settings = cls.env['connect.settings'].sudo()
        cls.settings.set_param('telnyx_verify_requests', True)
        cls.settings.set_param('telnyx_account_sid', 'account')
        cls.env['connect.telnyx.texml'].with_context(install_mode=True).create({
            'name': 'Keypad invitation', 'model': 'connect.telnyx.number', 'method': 'route_call',
            'code_type': 'model_method', 'sid': 'keypad-app'})
        cls.employee = cls._create_web_phone_user('keypad-agent')
        cls._grant_group(cls.employee.user, 'connect.group_user')
        cls.assistant.write({
            'manager': cls.employee.id, 'transfer_enabled': True, 'version_id': 'keypad-version',
            'transfer_tool_sid': 'detached-native', 'require_transfer_acceptance': True,
            'keypad_acceptance': True,
        })
        cls.number = cls.env['connect.telnyx.number'].with_context(skip_telnyx_sync=True).create({
            'phone_number': '+12025550180', 'destination': 'ai_assistant',
            'routing_company_id': cls.env.company.id, 'ai_assistant': cls.assistant.id})
        cls.call = cls.env['connect.call'].create({
            'caller': '+12025550185', 'called': cls.number.phone_number, 'status': 'in-progress',
            'direction': 'incoming', 'telnyx_ai_assistant': cls.assistant.id,
            'routing_company_id': cls.env.company.id, 'telnyx_ai_conversation_id': 'keypad-conversation',
            'telnyx_call_sid': 'v3:caller', 'telnyx_logged': True,
        })
        cls.leg = cls.env['connect.channel'].create({
            'sid': 'v3:caller', 'call': cls.call.id, 'technical_direction': 'inbound',
            'status': 'in-progress', 'telnyx_capture_verified': True})
        cls.signed = cls.call.with_user(cls.env.ref('connect.user_connect_webhook')).with_context(
            telnyx_signed_domain=SIGNED_DOMAIN).sudo()
        cls.agent = cls.assistant.with_env(cls.signed.env)

    def setUp(self):
        super().setUp()
        self.remote = dict(self.assistant._remote_payload(), id=self.assistant.sid,
                           version_id=self.assistant.version_id)
        self.registered = True
        self.commands = []
        self.parties = []
        self.peer_status = 'in-progress'
        self.api = self.startPatcher(patch.object(type(self.settings), '_telnyx_api_request',
                                                  side_effect=self._request))

    def _request(self, method, path, **kw):
        if method == 'GET':
            if path == 'sip_registration_status':
                return {'registered': self.registered}
            if path.endswith('/canary-deploys'):
                return None
            if path.endswith('/Participants'):
                return {'participants': self.parties}
            if path == 'texml/Accounts/account/Calls/v3%3Aemployee':
                return {'sid': 'v3:employee', 'status': self.peer_status}
            self.assertEqual(path, 'ai/assistants/' + self.assistant.sid)
            return self.remote
        self.assertEqual(method, 'POST')
        self.commands.append((path, kw['payload']))
        if path == 'texml/Accounts/account/Calls':
            return {'sid': 'v3:employee', 'account_sid': 'account', 'to': kw['payload']['To']}
        return {'data': {'result': 'ok'}}

    def offer(self):
        return self.signed._offer_telnyx_keypad(self.leg.sid)

    def invite(self, **args):
        return self.agent._execute_tool(TOOL, dict({'choice': '1'}, **args), self.leg.sid)

    def callback(self, stage, **kw):
        params = dict({'AccountSid': 'account', 'CallSid': 'v3:employee'}, **kw)
        return self.signed._on_keypad_event(stage, params)

    def conference(self, **kw):
        return self.callback('conference', **dict({
            'FriendlyName': self.call._keypad_room(), 'ConferenceSid': 'room-1',
            'StatusCallbackEvent': 'participant-join',
        }, **kw))

    def accepted(self):
        self.assertTrue(self.offer())
        self.assertEqual(self.invite()['status'], 'asking')
        answer = self.callback('decision', Digits='1')
        self.assertEqual(self.call.telnyx_keypad_state, 'waiting')
        return ElementTree.fromstring(answer).find('Dial/Conference')

    def _voice_invitation(self):
        self.assistant.keypad_voice_reply = True
        self.assertTrue(self.offer())
        self.assertTrue(self.invite()['ok'])
        return self.call.telnyx_keypad_data['speech_code']

    def test_spoken_invitation_binds_a_fresh_code_to_the_employee_only(self):
        code = self._voice_invitation()
        payload = self.commands[0][1]
        tree = ElementTree.fromstring(payload['Texml'])
        self.assertEqual([item.tag for item in tree], ['Say', 'Gather', 'Redirect'])
        self.assertIn('Your code is %s.' % SPOKEN_CODES[code], tree.find('Say').text)
        gather = tree.find('Gather')
        self.assertEqual(gather.get('input'), 'dtmf speech')
        self.assertEqual(gather.get('language'), 'en-US')
        self.assertIsNone(gather.get('partialResultCallback'))
        self.assertNotIn(self.call.caller, str(payload))
        params = dict(SpeechResult='Connect line %s.' % SPOKEN_CODES[code], Confidence='0.95')
        self.assertFalse(self.callback('decision', CallSid='v3:caller', **params))
        self.assertFalse(self.callback('decision', AccountSid='other', **params))
        self.assertEqual(self.call.telnyx_keypad_state, 'inviting')
        answer = self.callback('decision', **params)
        self.assertEqual(self.callback('decision', **params), answer)
        self.assertEqual(self.call.telnyx_keypad_state, 'waiting')
        self.assertFalse(self.call.answered_user)
        self.assertNotIn('SpeechResult', str(self.call.telnyx_keypad_data))
        self.assertIn('Conference', answer)

    def test_spoken_reply_parser_rejects_mixed_incomplete_and_uncertain_input(self):
        valid = dict(SpeechResult='Connect line 7.', Confidence='0.96')
        self.assertEqual(invitation_reply(valid, '7'), '1')
        self.assertEqual(invitation_reply(dict(Digits='1'), '7'), '1')
        self.assertEqual(invitation_reply(dict(Digits='2'), '7'), '2')
        self.assertFalse(invitation_reply(valid, None))
        for value in ('yes', 'accept', 'except for', 'connect line eight', 'connect line 7?',
                      'connect line 7 and decline', 'do not connect line 7',
                      'connect line ７', 'seven', 'call me', 7, ['accept 7'], None):
            with self.subTest(value=value):
                self.assertFalse(invitation_reply(dict(valid, SpeechResult=value), '7'))
        for value in (None, '', '0', '0.849', '1.1', '-1', 'NaN', 'Infinity', ['0.98']):
            with self.subTest(value=value):
                self.assertFalse(invitation_reply(dict(valid, Confidence=value), '7'))
        for extra in (dict(Digits='1'), dict(Digits='2'), dict(UnstableSpeechResult='connect line seven'),
                      dict(PartialResult='true')):
            self.assertFalse(invitation_reply(dict(valid, **extra), '7'))

    def test_spoken_decline_stays_private_and_never_joins(self):
        self._voice_invitation()
        self.assertFalse(self.callback('decision', SpeechResult='Decline.', Confidence='0.98'))
        self.assertEqual(self.call.telnyx_keypad_state, 'declined')
        self.assertFalse(self.call.telnyx_keypad_data)
        self.assertFalse(self.callback('decision', Digits='1'))
        self.assertTrue(self.commands[-1][0].endswith('/ai_assistant_add_messages'))
        self.assertNotIn('Decline.', str(self.commands[-1]))

    def test_revoking_speech_during_invitation_rejects_even_the_right_code(self):
        code = self._voice_invitation()
        self.assistant.keypad_voice_reply = False
        self.assertFalse(self.callback('decision', SpeechResult='connect line ' + code, Confidence='1'))
        self.assertEqual(self.call.telnyx_keypad_state, 'unanswered')

    def test_keypad_only_cannot_be_upgraded_to_speech_after_the_offer(self):
        self.assertFalse(self.assistant.keypad_voice_reply)
        self.assertTrue(self.offer())
        self.assistant.keypad_voice_reply = True
        self.invite()
        self.assertNotIn('speech', self.commands[0][1]['Texml'])
        self.assertFalse(self.callback('decision', SpeechResult='connect line four', Confidence='1'))
        self.assertEqual(self.call.telnyx_keypad_state, 'unanswered')
        with self.assertRaises(ValidationError):
            self.assistant.keypad_acceptance = False

    def test_published_keypad_strategy_never_attaches_native_transfer(self):
        self.assertFalse(self.assistant._sync_transfer_tool())
        self.assertEqual(self.remote['tool_ids'], [])
        self.assertEqual(self.assistant._transfer_targets(self.call), ([], []))
        self.assertNotIn('Use the Transfer tool', self.remote['instructions'])
        self.assertIn(TOOL, self.remote['instructions'])
        self.assertNotIn('Retry a transfer only', self.remote['instructions'])
        self.assertIn('{{odoo_keypad_choices}}', self.remote['instructions'])
        self.assertEqual(self.remote['dynamic_variables']['odoo_keypad_choices'], 'none')
        self.assertFalse(self.assistant._transfer_check_problem())
        self.remote['tools'].append({'type': 'transfer'})
        self.assertFalse(self.offer())
        self.remote['tools'].pop()
        self.remote['version_id'] = 'another'
        self.assertFalse(self.offer())
        self.assertFalse(self.call.telnyx_keypad_data)
        with self.assertRaises(ValidationError):
            self.assistant.require_transfer_acceptance = False

    def test_no_invitation_on_a_model_without_forced_responses(self):
        self.remote['model'] = 'openai/gpt-live-1'
        self.assertIn('GPT Live', self.assistant._transfer_check_problem())
        self.assertFalse(self.offer())
        with self.assertRaises(ValidationError):
            self.assistant.model = 'openai/gpt-live-1'

    def test_offer_is_private_and_bound_to_signed_company_call(self):
        self.assertFalse(self.call._offer_telnyx_keypad(self.leg.sid))
        self.assertFalse(self.signed._offer_telnyx_keypad('unknown'))
        self.call.direction = 'outgoing'
        self.assertFalse(self.offer())
        self.call.direction = 'incoming'
        self.call.telnyx_ai_fallback_user = self.employee
        self.assertFalse(self.offer())
        self.call.telnyx_ai_fallback_user = False
        self.call.routing_company_id = self.env['res.company'].create({'name': 'Other'})
        self.assertFalse(self.offer())
        self.call.routing_company_id = self.env.company
        labels = self.offer()
        self.assertIn(self.employee.name, labels)
        self.assertNotIn(self.employee.telnyx_client_username, labels)
        self.assertNotIn(self.number.phone_number, labels)
        self.assertFalse(self.invite(choice='sip:someone@example.org')['ok'])
        self.assertFalse(self.invite(to=self.call.caller)['ok'])
        self.assertFalse(self.assistant._execute_tool(TOOL, {'choice': '1'}, self.leg.sid)['ok'])
        self.leg.telnyx_capture_verified = False
        self.assertFalse(self.invite()['ok'])
        self.leg.telnyx_capture_verified = True
        self.employee.telnyx_client_username = 'reassigned'
        self.assertFalse(self.invite()['ok'])
        self.assertFalse(self.commands)

    def test_only_one_private_unrecorded_invitation_and_no_forged_decision(self):
        self.assertTrue(self.offer())
        self.assertTrue(self.invite()['ok'])
        self.assertFalse(self.invite(choice='2')['ok'])
        self.assertTrue(self.invite()['ok'])
        self.assertEqual(len(self.commands), 1)
        path, payload = self.commands[0]
        self.assertEqual(path, 'texml/Accounts/account/Calls')
        self.assertEqual(payload['From'], self.call.called)
        self.assertEqual(payload['To'], 'sip:client-keypad-agent@sip.telnyx.com')
        self.assertNotIn(self.call.caller, str(payload))
        self.assertNotIn('Record', str(payload))
        tree = ElementTree.fromstring(payload['Texml'])
        self.assertEqual(tree.find('Gather').get('numDigits'), '1')
        self.assertEqual(tree.findtext('Redirect'), tree.find('Gather').get('action'))
        self.assertEqual(tree.findtext('Redirect'), self.call._keypad_url('decision'))
        self.assertFalse(self.callback('decision', Digits='1', CallSid='v3:caller'))
        self.assertFalse(self.callback('decision', Digits='1', AccountSid='wrong'))
        self.assertFalse(self.callback('decision', Digits='1', CallStatus='completed'))
        self.conference()
        self.assertEqual(self.call.telnyx_keypad_state, 'inviting')
        self.assertEqual(len(self.commands), 1)
        with self.assertRaises(AccessError):
            self.call.write({'telnyx_keypad_state': 'connected'})
        with self.assertRaises(AccessError):
            self.call.write({'telnyx_keypad_charge_ref': {'started': False}})
        with self.assertRaises(AccessError):
            self.call.with_context(default_telnyx_keypad_data={}).create({})

    def test_no_registration_means_no_call_or_dial_fallback(self):
        self.assertTrue(self.offer())
        self.registered = False
        self.assertFalse(self.invite()['ok'])
        self.assertEqual(self.call.telnyx_keypad_state, 'unavailable')
        self.assertFalse(self.call.telnyx_keypad_data)
        self.assertEqual(self.call.telnyx_keypad_charge_ref, {'started': False})
        self.assertFalse(self.commands)

    def test_decline_injects_one_safe_message_without_bridging(self):
        self.assertTrue(self.offer())
        self.assertTrue(self.invite()['ok'])
        self.assertFalse(self.callback('decision', Digits='2'))
        self.assertFalse(self.callback('decision', Digits='1'))
        self.callback('status', CallStatus='completed')
        self.conference()
        self.assertFalse(self.invite()['ok'])
        self.assertEqual(self.call.telnyx_keypad_state, 'declined')
        self.assertFalse(compat.has_access(self.call.with_user(self.employee.user), 'read'))
        self.assertEqual(self.agent._voice_tool_call(self.leg.sid), self.call)
        self.assertEqual(set(self.call.telnyx_keypad_charge_ref), {'account', 'company', 'root', 'peer'})
        self.assertFalse(self.call.telnyx_keypad_data)
        self.assertFalse(self.call.telnyx_keypad_deadline)
        self.assertEqual(len(self.commands), 2)
        path, payload = self.commands[-1]
        self.assertEqual(path, 'calls/v3%3Acaller/actions/ai_assistant_add_messages')
        self.assertIs(payload['trigger_response'], True)
        self.assertEqual(payload['messages'][0]['role'], 'system')
        self.assertIn('Final result of request_employee: unavailable', payload['messages'][0]['content'])
        self.assertNotIn(self.employee.name, str(payload))
        self.assertNotIn(self.employee.telnyx_client_username, str(payload))

    def test_employee_busy_is_private_and_never_prompts_a_retry(self):
        self.assertTrue(self.offer())
        self.invite()
        self.callback('status', CallStatus='busy')
        self.callback('status', CallStatus='completed')
        self.assertEqual(self.call.telnyx_keypad_state, 'busy')
        self.assertEqual(len(self.commands), 2)
        self.assertNotIn('busy', str(self.commands[-1][1]))
        self.assertFalse(self.invite()['ok'])

    def test_employee_line_failure_is_unavailable(self):
        self.assertTrue(self.offer())
        self.invite()
        self.callback('status', CallStatus='failed')
        self.assertEqual(self.call.telnyx_keypad_state, 'unavailable')
        self.assertEqual(len(self.commands), 2)
        self.assertTrue(self.commands[-1][0].endswith('/ai_assistant_add_messages'))

    def test_no_digit_or_timeout_is_not_consent(self):
        self.assertTrue(self.offer())
        self.invite()
        self.assertFalse(self.callback('decision'))
        self.assertEqual(self.call.telnyx_keypad_state, 'unanswered')
        self.assertTrue(self.commands[-1][0].endswith('/ai_assistant_add_messages'))

    def test_expired_consent_and_revoked_configuration_cannot_redirect(self):
        self.assertTrue(self.offer())
        self.invite()
        self.call._store_voice_state(telnyx_keypad_deadline=fields.Datetime.now() - timedelta(seconds=1))
        self.assertFalse(self.callback('decision', Digits='1'))
        self.assertEqual(self.call.telnyx_keypad_state, 'unavailable')
        self.assertNotIn('Texml', self.commands[-1][1])

    def test_gather_retry_returns_the_same_room_without_renewing_acceptance(self):
        conf = self.accepted()
        deadline = fields.Datetime.now() + timedelta(seconds=8)
        self.call._store_voice_state(telnyx_keypad_deadline=deadline)
        replay = self.callback('decision', Digits='1')
        self.assertEqual(ElementTree.fromstring(replay).find('Dial/Conference').text, conf.text)
        self.assertEqual(self.call.telnyx_keypad_deadline, deadline)
        self.assertFalse(self.callback('decision', Digits='2'))
        self.assertEqual(self.call.telnyx_keypad_state, 'waiting')
        self.assertEqual(len(self.commands), 1)

    def test_customer_is_redirected_once_after_exact_employee_join(self):
        conf = self.accepted()
        own = self.call.with_user(self.employee.user)
        self.assertFalse(compat.has_access(own, 'read'))
        self.assertEqual(conf.get('startConferenceOnEnter'), 'false')
        self.assertEqual(conf.get('maxParticipants'), '2')
        self.conference(FriendlyName='other')
        self.conference(CallSid='v3:caller')
        self.assertEqual(len(self.commands), 1)
        self.conference()
        self.conference()
        self.assertEqual(self.call.telnyx_keypad_state, 'joining')
        self.assertFalse(compat.has_access(own, 'read'))
        self.assertFalse(self.agent._voice_tool_call(self.leg.sid))
        self.assertFalse(self.call._telnyx_link_ai_conversation({
            'call_control_id': self.leg.sid, 'assistant_id': self.assistant.sid,
            'conversation_id': self.call.telnyx_ai_conversation_id}))
        self.assertEqual(len(self.commands), 2)
        path, payload = self.commands[-1]
        self.assertEqual(path, 'texml/Accounts/account/Calls/v3%3Acaller')
        customer = ElementTree.fromstring(payload['Texml']).find('Dial/Conference')
        self.assertEqual(customer.get('startConferenceOnEnter'), 'true')
        self.assertEqual(customer.text, conf.text)
        self.assertEqual(customer.get('endConferenceOnExit'), 'true')
        self.conference(CallSid='v3:caller', ConferenceSid='other')
        self.assertEqual(self.call.telnyx_keypad_state, 'joining')
        self.conference(CallSid='v3:caller')
        self.assertEqual(self.call.telnyx_keypad_state, 'connected')
        self.assertTrue(compat.has_access(own, 'read'))
        self.assertEqual(own.answered_user, self.employee.user)
        self.assertEqual(own.answered_pbx_user, self.employee)
        self.assertIn(self.employee.user, own.called_users)
        self.assertIn(self.employee, own.called_pbx_users)
        self.assertFalse(self.leg.called_user)
        with self.assertRaises(AccessError):
            own.read(['telnyx_keypad_charge_ref'])
        self.assertTrue(self.call.telnyx_ai_ended_at)
        self.assertFalse(self.agent._voice_tool_call(self.leg.sid))
        self.conference(StatusCallbackEvent='participant-leave')
        self.call.status = 'completed'
        self.assertEqual(self.call.telnyx_keypad_state, 'ended')
        self.assertEqual(self.call.telnyx_result, 'transferred')
        self.assertFalse(self.call.telnyx_keypad_data)

    def test_reassigned_browser_cannot_gain_history_from_a_delayed_join(self):
        self.accepted()
        self.conference()
        self.employee.telnyx_client_username = 'reassigned'
        self.conference(CallSid='v3:caller')
        self.assertEqual(self.call.telnyx_keypad_state, 'connected')
        self.assertFalse(self.call.answered_user)
        self.assertFalse(compat.has_access(self.call.with_user(self.employee.user), 'read'))

    def test_do_not_disturb_between_consent_and_join_releases_only_invitee(self):
        self.accepted()
        self.employee.telnyx_dnd_until = fields.Datetime.now() + timedelta(minutes=5)
        self.conference()
        self.assertEqual(self.call.telnyx_keypad_state, 'unavailable')
        self.assertEqual(self.commands[1], ('texml/Accounts/account/Calls/v3%3Aemployee',
                                            {'Status': 'completed'}))
        self.assertTrue(self.commands[-1][0].endswith('/ai_assistant_add_messages'))

    def test_closed_conversation_cancels_the_invitation_without_ai_turn(self):
        self.assertTrue(self.offer())
        self.invite()
        self.signed._on_telnyx_call_status({
            'CallSid': self.leg.sid, 'CallStatus': 'conversation_ended',
            'ConversationId': self.call.telnyx_ai_conversation_id, 'Reason': 'user_hangup'})
        self.assertEqual(self.call.telnyx_keypad_state, 'canceled')
        self.assertEqual(len(self.commands), 2)
        self.assertEqual(self.commands[1][1], {'Status': 'completed'})
        self.assertFalse(self.callback('decision', Digits='1'))

    def _assert_caller_released(self):
        self.assertEqual(self.call.telnyx_keypad_state, 'unavailable')
        self.assertFalse(self.call.telnyx_keypad_data)
        self.assertFalse(self.call.telnyx_keypad_deadline)
        self.assertTrue(self.call.telnyx_ai_ended_at)
        self.assertFalse(self.agent._voice_tool_call(self.leg.sid))
        self.assertFalse(self.call.answered_user)
        self.assertEqual(len(self.commands), 3)
        path, payload = self.commands[-1]
        self.assertEqual(path, 'texml/Accounts/account/Calls/v3%3Acaller')
        tree = ElementTree.fromstring(payload['Texml'])
        self.assertEqual([item.tag for item in tree], ['Say', 'Pause', 'Hangup'])

    def test_employee_leaving_before_the_caller_joins_releases_the_caller(self):
        self.accepted()
        self.conference()
        self.conference(StatusCallbackEvent='participant-leave')
        self._assert_caller_released()
        # Replayed and late events must not repeat the message or credit the employee.
        self.conference(StatusCallbackEvent='participant-leave')
        self.conference(StatusCallbackEvent='conference-end', CallSid='')
        self.callback('status', CallStatus='completed')
        self.conference(CallSid='v3:caller')
        self.conference()
        self._assert_caller_released()

    def test_employee_hangup_status_releases_the_caller(self):
        self.accepted()
        self.conference()
        self.callback('status', CallStatus='completed')
        self.conference(StatusCallbackEvent='participant-leave')
        self._assert_caller_released()

    def test_room_end_releases_the_caller(self):
        self.accepted()
        self.conference()
        self.conference(StatusCallbackEvent='conference-end', CallSid='')
        self._assert_caller_released()

    def test_employee_leave_before_the_join_event_keeps_the_assistant(self):
        self.accepted()
        self.conference(StatusCallbackEvent='participant-leave')
        self.conference()
        self.assertEqual(self.call.telnyx_keypad_state, 'unavailable')
        self.assertFalse(self.call.telnyx_ai_ended_at)
        self.assertEqual(len(self.commands), 2)
        self.assertTrue(self.commands[-1][0].endswith('/ai_assistant_add_messages'))

    def test_caller_leaving_first_is_not_called_back_into_a_message(self):
        self.accepted()
        self.conference()
        self.conference(CallSid='v3:caller', StatusCallbackEvent='participant-leave')
        self.assertEqual(self.call.telnyx_keypad_state, 'unavailable')
        self.assertEqual(len(self.commands), 2)

    def test_missed_events_never_leave_the_caller_alone(self):
        self.accepted()
        self.conference()
        expired = fields.Datetime.now() - timedelta(seconds=3)
        self.call._store_voice_state(telnyx_keypad_deadline=expired)
        self.call._expire_telnyx_keypad()
        self.assertEqual(self.call.telnyx_keypad_state, 'unknown')
        self.peer_status = 'completed'
        self.call._store_voice_state(telnyx_keypad_deadline=expired)
        self.call._expire_telnyx_keypad()
        self._assert_caller_released()

    def test_lone_caller_in_the_roster_is_released(self):
        self.accepted()
        self.conference()
        self.parties = [{'call_sid': 'v3:caller', 'status': 'connected', 'conference_sid': 'room-1'}]
        self.call._store_voice_state(telnyx_keypad_deadline=fields.Datetime.now() - timedelta(seconds=3))
        self.call._expire_telnyx_keypad()
        self._assert_caller_released()

    def test_partial_roster_never_disconnects_a_potentially_bridged_employee(self):
        self.accepted()
        self.conference()
        employee = {'call_sid': 'v3:employee', 'status': 'connected', 'conference_sid': 'room-1'}
        self.api.side_effect = None
        self.api.return_value = {'participants': [employee], 'next_page_uri': '/more'}
        self.api.reset_mock()
        self.call._store_voice_state(telnyx_keypad_deadline=fields.Datetime.now() - timedelta(seconds=3))
        self.call._expire_telnyx_keypad()
        self.assertEqual(self.call.telnyx_keypad_state, 'unknown')
        self.assertEqual([req.args[0] for req in self.api.call_args_list], ['GET'])

    def test_form_saves_acceptance_options_enabled_together(self):
        admin = new_test_user(self.env, login='keypad_admin', groups='base.group_user,connect.group_admin')
        assistant = self.Assistant.create({
            'name': 'Keypad draft', 'manager': self.employee.id, 'transfer_enabled': True})
        with Form(assistant.with_user(admin)) as form:
            form.require_transfer_acceptance = True
            form.keypad_acceptance = True
            form.keypad_voice_reply = True
        self.assertTrue(assistant.require_transfer_acceptance)
        self.assertTrue(assistant.keypad_acceptance)
        self.assertTrue(assistant.keypad_voice_reply)

    def test_malformed_participant_keeps_bridge_unconfirmed(self):
        self.accepted()
        self.conference()
        self.parties = [{'call_sid': [], 'status': 'connected', 'conference_sid': 'room-1'}]
        self.call._store_voice_state(telnyx_keypad_deadline=fields.Datetime.now() - timedelta(seconds=3))
        self.call._expire_telnyx_keypad()
        self.assertEqual(self.call.telnyx_keypad_state, 'unknown')
        self.assertFalse(compat.has_access(self.call.with_user(self.employee.user), 'read'))
        self.assertEqual(len(self.commands), 2)

    def _failed_join(self, message):
        self.accepted()

        def request(method, path, **kw):
            result = self._request(method, path, **kw)
            if path == 'texml/Accounts/account/Calls/v3%3Acaller':
                raise ValidationError(message)
            return result
        self.api.side_effect = request
        self.conference()

    def test_refused_join_returns_the_caller_to_the_assistant(self):
        self._failed_join('Telnyx API returned HTTP 422: invalid instruction')
        self.assertEqual(self.call.telnyx_keypad_state, 'unavailable')
        self.assertFalse(self.call.telnyx_ai_ended_at)
        self.assertTrue(self.agent._voice_tool_call(self.leg.sid))
        self.assertEqual(self.commands[-2][1], {'Status': 'completed'})
        self.assertTrue(self.commands[-1][0].endswith('/ai_assistant_add_messages'))
        # The employee leaving afterwards must not end the caller's conversation.
        count = len(self.commands)
        self.conference(StatusCallbackEvent='participant-leave')
        self.callback('status', CallStatus='completed')
        self.assertEqual(len(self.commands), count)

    def test_uncertain_join_error_keeps_waiting_for_confirmation(self):
        for message in ('Telnyx API request failed: ReadTimeout', 'Telnyx API returned HTTP 409: in progress',
                        'Telnyx API returned HTTP 500'):
            self.assertFalse(REFUSED.search(message))
        self._failed_join('Telnyx API request failed: ReadTimeout')
        self.assertEqual(self.call.telnyx_keypad_state, 'joining')
        self.assertEqual(len(self.commands), 2)

    def test_lost_join_never_ends_an_ambiguous_pair(self):
        self.accepted()
        self.conference()
        expired = fields.Datetime.now() - timedelta(seconds=3)
        self.call._store_voice_state(telnyx_keypad_deadline=expired)
        self.call._expire_telnyx_keypad()
        self.assertEqual(self.call.telnyx_keypad_state, 'unknown')
        self.assertFalse(self.agent._voice_tool_call(self.leg.sid))
        self.assertFalse(compat.has_access(self.call.with_user(self.employee.user), 'read'))
        self.assertEqual(len(self.commands), 2)
        self.parties = [{'call_sid': sid, 'status': 'connected', 'conference_sid': 'room-1'}
                        for sid in ('v3:caller', 'v3:employee')]
        self.call._store_voice_state(telnyx_keypad_deadline=expired)
        self.call._expire_telnyx_keypad()
        self.assertEqual(self.call.telnyx_keypad_state, 'connected')
        self.assertTrue(compat.has_access(self.call.with_user(self.employee.user), 'read'))
        self.assertEqual(len(self.commands), 2)
