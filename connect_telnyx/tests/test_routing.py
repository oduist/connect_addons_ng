# -*- coding: utf-8 -*-
from odoo.addons.connect import compat
from contextlib import ExitStack
from datetime import timedelta
from unittest.mock import patch
from urllib.parse import parse_qs
from xml.etree import ElementTree

from odoo import fields
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import tagged

from odoo.addons.connect.models.settings import Settings as CoreSettings
from odoo.addons.connect_telnyx.models.settings import Settings

from .common import TelnyxTestCommon


@tagged('post_install', '-at_install')
class TestSalespersonRouting(TelnyxTestCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.salesperson = cls._create_web_phone_user('assigned_salesperson')
        cls.fallback = cls._create_web_phone_user('fallback_salesperson')
        cls.other_company = cls.env['res.company'].create({'name': 'Other sales company'})
        cls.number = '+12025550117'
        cls.partner = cls.env['res.partner'].create({
            'name': 'Telnyx sales contact',
            'phone': cls.number,
            'company_id': cls.salesperson.user.company_id.id,
            'user_id': cls.salesperson.user.id,
        })
        cls.flow = cls.env['connect.telnyx.callflow'].create({
            'name': 'Sales routing',
            'route_to_salesperson': True,
            'ring_users': [(4, cls.fallback.id)],
            'record_calls': True,
            'voicemail_enabled': True,
            'voicemail_prompt': 'Please leave a message.',
        })

    def _render(self, **request):
        return ElementTree.fromstring(str(self.flow._render(request=request)))

    def _assert_rings(self, response, user):
        targets = response.findall('Dial/Sip')
        self.assertEqual(len(targets), 1)
        uri, _, query = targets[0].text.partition('?')
        self.assertEqual(uri, user._telnyx_credential_uri(user.telnyx_client_username))
        return parse_qs(query)

    def test_routes_matching_caller_to_assigned_salesperson(self):
        self.flow.gather_input = True
        response = self._render(From=self.number)
        self.assertEqual(self._assert_rings(response, self.salesperson), {'X-From': [self.number]})
        self.assertEqual([element.tag for element in response], ['Dial'])
        dial = response.find('Dial')
        self.assertEqual(dial.get('record'), 'record-from-answer-dual')
        self.assertEqual(dial.get('answerOnBridge'), 'true')
        self.assertEqual(
            dial.get('action'),
            f'https://odoo.example.test/telnyx/webhook/callflow/{self.flow.id}/salesperson_action',
        )

    def test_failed_salesperson_dial_resumes_prompt_and_ring_users(self):
        self.flow.gather_input = True
        for status in ('busy', 'no-answer', 'failed', 'canceled'):
            with self.subTest(status=status):
                response = ElementTree.fromstring(str(self.flow._on_salesperson_call_action(
                    self.flow.id, {'DialCallStatus': status, 'CallStatus': 'in-progress', 'From': self.number},
                )))
                self.assertEqual(self._assert_rings(response, self.fallback), {'X-From': [self.number]})
                self.assertEqual([element.tag for element in response], ['Gather', 'Dial'])
                self.assertEqual(response.findtext('Gather/Say'), self.flow.prompt_message)
                self.assertEqual(response.find('Dial').get('callerId'), self.number)
                self.assertEqual(
                    response.find('Dial').get('action'),
                    'https://odoo.example.test/telnyx/webhook/connect.telnyx.callflow/'
                    f'call_action/{self.flow.id}',
                )

    def test_completed_salesperson_dial_hangs_up_silently(self):
        response = ElementTree.fromstring(str(self.flow._on_salesperson_call_action(
            self.flow.id, {'DialCallStatus': 'completed', 'CallStatus': 'in-progress'},
        )))
        self.assertEqual([element.tag for element in response], ['Hangup'])

    def test_caller_hangup_skips_fallback_after_an_unanswered_dial(self):
        self.flow.gather_input = True
        for parent_status in ('completed', 'canceled'):
            with self.subTest(parent_status=parent_status):
                response = ElementTree.fromstring(str(self.flow._on_salesperson_call_action(
                    self.flow.id, {
                        'CallStatus': parent_status,
                        'DialCallStatus': 'no-answer',
                        'From': self.number,
                    },
                )))
                self.assertEqual([element.tag for element in response], ['Hangup'])

    def test_invalid_ivr_input_does_not_retry_salesperson(self):
        self.flow.gather_input = True
        response = ElementTree.fromstring(str(self.flow._gather_action(
            self.flow.id, {'Digits': '9', 'Caller': self.number},
        )))
        self._assert_rings(response, self.fallback)
        self.assertEqual(response.findtext('Say'), self.flow.invalid_input_message)
        self.assertEqual(response.findtext('Gather/Say'), self.flow.prompt_message)

    def test_uses_ring_users_when_disabled_or_no_match(self):
        self._assert_rings(self._render(Caller='+12025550118'), self.fallback)
        self.assertEqual(self._assert_rings(self._render(Caller='anonymous'), self.fallback), {})
        self.flow.route_to_salesperson = False
        self._assert_rings(self._render(Caller=self.number), self.fallback)

    def test_uses_ring_users_when_two_companies_have_matching_contacts(self):
        self.partner.copy({
            'name': 'Second contact sharing this number',
            'company_id': self.other_company.id,
        })
        self._assert_rings(self._render(Caller=self.number), self.fallback)

    def test_uses_ring_users_when_salesperson_is_not_dialable(self):
        self.salesperson.with_context(no_telnyx_create=True).telnyx_client_username = False
        response = self._render(Caller=self.number)
        self._assert_rings(response, self.fallback)
        self.assertEqual([element.tag for element in response], ['Say', 'Dial'])
        self.assertEqual(response.findtext('Say'), self.flow.prompt_message)

    def test_routes_matching_contact_in_another_company(self):
        self.partner.company_id = self.other_company
        self._assert_rings(self._render(Caller=self.number), self.salesperson)

    def test_no_answer_keeps_callflow_voicemail(self):
        response = ElementTree.fromstring(str(self.flow._on_call_action(
            self.flow.id, {'DialCallStatus': 'no-answer'},
        )))
        self.assertIsNotNone(response.find('Record'))


@tagged('post_install', '-at_install')
class TestPersonalAssistantFallback(TelnyxTestCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.owner = cls._create_web_phone_user('personal_assistant_owner')
        cls._grant_group(cls.owner.user, 'connect.group_user')
        cls.assistant = cls.env['connect.telnyx.ai_assistant'].with_context(
            skip_telnyx_ai_sync=True).create({
                'name': 'Personal receptionist', 'manager': cls.owner.id,
                'sid': 'personal-assistant-test', 'record_calls': True,
            })
        cls.owner.write({
            'telnyx_unavailable_action': 'ai_assistant',
            'telnyx_fallback_assistant': cls.assistant.id,
        })
        cls.partner = cls.env['res.partner'].create({
            'name': 'Request caller', 'phone': '+12025550127',
            'user_id': cls.owner.user.id, 'company_id': cls.owner.user.company_id.id,
        })
        cls.call = cls.env['connect.call'].create({
            'caller': cls.partner.phone, 'called': '+12025550128',
            'partner': cls.partner.id, 'direction': 'incoming', 'status': 'in-progress',
        })
        cls.channel = cls.env['connect.channel'].create({
            'sid': 'personal-assistant-call', 'call': cls.call.id, 'caller': cls.call.caller,
            'called': cls.call.called, 'technical_direction': 'inbound',
        })

    def setUp(self):
        super().setUp()
        check = patch.object(type(self.owner), '_telnyx_registration_status',
                             autospec=True, return_value={'registered': True})
        self.registration = check.start()
        self.addCleanup(check.stop)

    def test_dnd_deadline_and_transfer(self):
        now = fields.Datetime.now()
        self.owner.write({'telnyx_dnd_until': now + timedelta(hours=1),
                          'telnyx_busy_action': 'voicemail'})
        self.assertIn('<Record', self.owner._telnyx_render(self._request()))
        self.assertEqual(self.call.telnyx_route_reason, 'busy')
        self.assertFalse(self.owner._telnyx_transfer_target())
        self.registration.assert_not_called()
        self.owner.telnyx_dnd_until = now
        self.assertIn('<Dial', self.owner._telnyx_render(self._request()))

    def test_dnd_salesperson_and_group(self):
        self.owner.write({'telnyx_dnd_until': fields.Datetime.now() + timedelta(days=1),
                          'telnyx_busy_action': 'voicemail'})
        flow = self.env['connect.telnyx.callflow'].create({
            'name': 'DND', 'route_to_salesperson': True, 'ring_users': [(4, self.owner.id)],
        })
        result = str(flow._render(self._request()))
        self.assertIn('<Record', result)
        self.assertNotIn('<Dial', result)
        self.assertFalse(flow._get_ring_uris(flow.ring_users, self.call.caller))
        self.registration.assert_not_called()

    def test_inline_assistant_requires_a_live_call_before_busy_or_unreachable(self):
        inline = self.owner.with_context(telnyx_inline_dial=True, no_telnyx_create=True)
        inline.telnyx_dnd_until = fields.Datetime.now() + timedelta(hours=1)
        with self.assertRaisesRegex(ValidationError, 'personal assistant'):
            inline._telnyx_render({})
        inline.write({'telnyx_client_enabled': False, 'telnyx_dnd_until': False})
        with self.assertRaisesRegex(ValidationError, 'personal assistant'):
            inline._telnyx_render({})

    def _check_parallel_replay_with_removed_device(self, first):
        self.owner.with_context(no_telnyx_create=True).write({
            'telnyx_sip_enabled': True, 'telnyx_sip_username': 'other-device',
            'telnyx_client_priority': '1' if first == 'client' else '2',
            'telnyx_sip_priority': '1' if first == 'sip' else '2',
            'telnyx_ring_strategy': 'parallel'})
        xml = ElementTree.fromstring(self.owner._telnyx_render(self._request()))
        self.assertEqual(len(xml.findall('Dial/Sip')), 2)
        attempt = self.call.telnyx_attempt_ids.ensure_one()
        self.assertEqual(attempt.callflow.callflow_type, first)
        remaining = 'other-device' if first == 'client' else self.owner.telnyx_client_username
        self.owner.with_context(no_telnyx_create=True).write({f'telnyx_{first}_enabled': False})
        replay = ElementTree.fromstring(self.owner._telnyx_render(self._request()))
        self.assertEqual(len(replay.findall('Dial/Sip')), 1)
        self.assertIn(remaining, replay.findtext('Dial/Sip'))
        self.assertEqual(self.call.telnyx_attempt_ids, attempt)

    def test_sequence_replay_after_removing_web(self):
        owner = self.owner.with_context(no_telnyx_create=True)
        owner.write({'telnyx_sip_enabled': True, 'telnyx_sip_username': 'desk',
                     'telnyx_client_priority': '1', 'telnyx_sip_priority': '2',
                     'telnyx_ring_strategy': 'sequence'})
        self.assertIn(owner.telnyx_client_username, owner._telnyx_render(self._request()))
        first = self.call.telnyx_attempt_ids.ensure_one()
        owner.telnyx_client_enabled = False
        replay = owner._telnyx_render(self._request())
        targets = ElementTree.fromstring(replay).findall('Dial/Sip')
        self.assertEqual(len(targets), 1)
        self.assertIn('sip:desk@', targets[0].text)
        self.assertEqual(first.outcome, 'offline')
        self.assertEqual(owner._telnyx_render(self._request()), replay)
        self.assertEqual(len(self.call.telnyx_attempt_ids), 2)

    def test_parallel_replay_after_removing_web(self):
        self._check_parallel_replay_with_removed_device('client')

    def test_parallel_replay_after_removing_sip(self):
        self._check_parallel_replay_with_removed_device('sip')

    def test_parallel_single_dial_and_no_redial(self):
        self.owner.with_context(no_telnyx_create=True).write({
            'telnyx_sip_enabled': True, 'telnyx_sip_username': 'other-device',
            'telnyx_ring_strategy': 'parallel', 'telnyx_parallel_timeout': 11,
            'telnyx_no_answer_action': 'voicemail', 'record_calls': True,
        })
        xml = self.owner._telnyx_render(self._request())
        root = ElementTree.fromstring(xml)
        self.assertEqual(len(root.findall('Dial')), 1)
        self.assertEqual(len(root.findall('Dial/Sip')), 2)
        self.assertEqual(root.find('Dial').get('timeout'), '11')
        self.assertEqual(root.find('Dial').get('record'), 'record-from-answer-dual')
        self.assertIn('X-Partner', xml)
        self.assertEqual(self.owner._telnyx_render(self._request()), xml)
        self.assertEqual(self.registration.call_count, 2)
        self.owner.telnyx_ring_strategy = 'sequence'
        request = self._request(DialCallSid='parallel-leg', DialCallStatus='no-answer')
        result = self.owner._telnyx_on_call_action(self.owner.id, request)
        self.assertIn('<Record', result)
        self.assertNotIn('<Dial', result)
        self.assertEqual(self.owner._telnyx_on_call_action(self.owner.id, request), result)

    def test_offline_parallel_retry_does_not_offer_a_newly_online_device(self):
        self.owner.with_context(no_telnyx_create=True).write({
            'telnyx_sip_enabled': True, 'telnyx_sip_username': 'newly-registered',
            'telnyx_ring_strategy': 'parallel', 'telnyx_unreachable_action': 'voicemail'})
        self.registration.side_effect = [{'registered': value} for value in (False, False, True)]
        for _ in range(2):
            xml = self.owner._telnyx_render(self._request())
            self.assertIn('<Record', xml)
            self.assertNotIn('<Dial', xml)
        self.assertEqual(self.registration.call_count, 2)

    def test_parallel_ignores_offline_device(self):
        self.owner.with_context(no_telnyx_create=True).write({
            'telnyx_sip_enabled': True, 'telnyx_sip_username': 'other-device',
            'telnyx_ring_strategy': 'parallel', 'telnyx_busy_action': 'hangup',
        })
        self.registration.side_effect = [{'registered': False}, {'registered': True}]
        xml = self.owner._telnyx_render(self._request())
        self.assertNotIn(self.owner.telnyx_client_username, xml)
        self.assertIn('other-device', xml)
        self.assertIn('<Hangup', self.owner._telnyx_on_call_action(
            self.owner.id, self._request(DialCallStatus='busy')))

    def test_backup_uses_only_configured_target_and_caller_id(self):
        cid = self.env['connect.telnyx.outgoing_callerid'].create({
            'number': '+12025550129', 'friendly_name': 'Outbound',
        })
        self.owner.write({
            'telnyx_busy_action': 'backup', 'telnyx_backup_number': '+12025550130',
            'telnyx_backup_timeout': 13, 'telnyx_outgoing_callerid': cid.id, 'record_calls': True,
        })
        self.owner._telnyx_render(self._request())
        request = self._request(DialCallStatus='busy', Digits='+12025550131')
        result = ElementTree.fromstring(self.owner._telnyx_on_call_action(self.owner.id, request))
        self.assertEqual([node.tag for node in result], ['Dial', 'Hangup'])
        self.assertEqual(result.findtext('Dial/Number'), self.owner.telnyx_backup_number)
        self.assertEqual(result.find('Dial').get('callerId'), cid.number)
        self.assertEqual(result.find('Dial').get('timeout'), '13')
        self.assertFalse(result.find('Dial').get('action'))
        self.assertTrue(result.find('Dial').get('recordingStatusCallback'))
        self.owner.telnyx_backup_number = self.call.caller
        self.assertNotIn('<Number', self.owner._telnyx_on_call_action(self.owner.id, request))

    def test_archived_incoming_number_is_never_an_external_backup(self):
        cid = self.env['connect.telnyx.outgoing_callerid'].create({
            'number': '+12025550129', 'friendly_name': 'Outbound'})
        phone = '+12025550166'
        self.owner.write({
            'telnyx_busy_action': 'backup', 'telnyx_backup_number': phone, 'telnyx_outgoing_callerid': cid.id,
            'telnyx_dnd_until': fields.Datetime.now() + timedelta(hours=1)})
        self.assertIn('<Number', self.owner._telnyx_render(self._request()))
        self.env['connect.telnyx.number'].with_context(skip_telnyx_sync=True).create({
            'phone_number': phone, 'active': False})
        self.assertNotIn('<Number', self.owner._telnyx_render(self._request()))
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            self.owner.write({'telnyx_backup_number': phone})

    def test_invalid_backup_and_timeouts(self):
        self.env['connect.telnyx.number'].with_context(skip_telnyx_sync=True).create({
            'phone_number': '+12025550166',
        })
        for values in [
            {'telnyx_busy_action': 'backup', 'telnyx_backup_number': '+12025550166'},
            {'telnyx_unreachable_action': 'backup', 'telnyx_backup_number': '123'},
            {'telnyx_no_answer_action': 'backup'},
            {'telnyx_parallel_timeout': 121}, {'telnyx_backup_timeout': 4},
        ]:
            with self.subTest(values=values), self.assertRaises(ValidationError), self.env.cr.savepoint():
                self.owner.write(values)

    def test_confirmed_offline_device_uses_unreachable_action_without_ringing(self):
        self.owner.write({'telnyx_unreachable_action': 'voicemail', 'telnyx_no_answer_action': 'hangup'})
        self.registration.return_value = {'registered': False}
        number = self.env['connect.telnyx.number'].with_context(skip_telnyx_sync=True).create({
            'phone_number': self.call.called, 'destination': 'user', 'user': self.owner.id})
        for _ in range(2):
            result = str(number._render(self._request()))
            self.assertIn('<Record', result)
            self.assertNotIn('<Dial', result)
        self.registration.assert_called_once()
        self.assertLessEqual(self.registration.call_args.kwargs['timeout'], 0.8)

    def test_offline_backup_repeats_only_before_dial_starts(self):
        cid = self.env['connect.telnyx.outgoing_callerid'].create({
            'number': '+12025550129', 'friendly_name': 'Outbound'})
        self.owner.write({
            'telnyx_unreachable_action': 'backup', 'telnyx_backup_number': '+12025550130',
            'telnyx_outgoing_callerid': cid.id})
        self.registration.return_value = {'registered': False}
        initial = self.owner._telnyx_render(self._request())
        self.assertEqual(ElementTree.fromstring(initial).findtext('Dial/Number'), self.owner.telnyx_backup_number)
        self.assertEqual(self.owner._telnyx_render(self._request()), initial)
        self.registration.assert_called_once()
        self.env['connect.channel'].create({
            'sid': 'backup-child', 'parent_channel': self.channel.id, 'call': self.call.id,
            'caller': cid.number, 'called': self.owner.telnyx_backup_number, 'status': 'ringing'})
        self.assertNotIn('<Dial', self.owner._telnyx_render(self._request()))
        self.channel.status = 'completed'
        self.assertNotIn('<Dial', self.owner._telnyx_render(self._request()))

    def test_replay_of_offline_forward_keeps_the_same_pending_attempt(self):
        other = self._create_web_phone_user('replay_employee')
        other.telnyx_unreachable_action = 'voicemail'
        target = self.env['connect.telnyx.exten'].create({
            'number': '4305', 'dst': f'connect.user,{other.id}'})
        self.owner.write({'telnyx_unreachable_action': 'extension', 'telnyx_unreachable_exten': target.id})
        self.registration.side_effect = [{'registered': False}, {'registered': True}]
        number = self.env['connect.telnyx.number'].with_context(skip_telnyx_sync=True).create({
            'phone_number': self.call.called, 'destination': 'user', 'user': self.owner.id})
        initial = str(number._render(self._request()))
        self.assertIn(other.telnyx_client_username, initial)
        self.assertIn('attempt_id=', initial)
        self.assertEqual(str(number._render(self._request())), initial)
        self.assertEqual(self.registration.call_count, 2)
        attempts = self.env['connect.telnyx.user_callflow_call'].search([
            ('call', '=', self.call.id), ('callflow.user', '=', other.id)])
        self.assertEqual(len(attempts), 1)
        self.assertFalse(attempts.outcome)

    def test_registration_lookup_failure_keeps_phone_dialable(self):
        self.owner.telnyx_unreachable_action = 'hangup'
        self.registration.side_effect = ValidationError('Registration endpoint unavailable')
        self.assertIn('<Dial', self.owner._telnyx_render(self._request()))

    def test_busy_replay_with_offline_second_device(self):
        self.owner.with_context(no_telnyx_create=True).write({
            'telnyx_sip_enabled': True, 'telnyx_sip_username': 'other-device',
            'telnyx_busy_action': 'voicemail', 'telnyx_unreachable_action': 'hangup',
        })
        self.registration.side_effect = [{'registered': True}, {'registered': False}]
        self.assertIn('<Dial', self.owner._telnyx_render(self._request()))
        request = self._request(DialCallStatus='busy', DialCallSid='busy-leg')
        first = self.owner._telnyx_on_call_action(self.owner.id, request)
        self.assertIn('<Record', first)
        self.assertEqual(self.owner._telnyx_on_call_action(self.owner.id, request), first)
        self.assertEqual(self.registration.call_count, 2)

    def test_salesperson_skips_only_confirmed_offline_phones(self):
        self.owner.with_context(no_telnyx_create=True).write({
            'telnyx_sip_enabled': True, 'telnyx_sip_username': 'other-device',
            'telnyx_unreachable_action': 'voicemail',
        })
        flow = self.env['connect.telnyx.callflow'].create({
            'name': 'Sales registration', 'route_to_salesperson': True,
        })
        self.registration.return_value = {'registered': False}
        self.assertIn('<Record', str(flow._render(self._request())))
        self.registration.side_effect = [{'registered': False}, {}]
        result = str(flow._render(self._request()))
        self.assertIn('other-device', result)
        self.assertNotIn(self.owner.telnyx_client_username, result)

    def _request(self, **extra):
        return {'CallSid': self.channel.sid, 'Caller': self.call.caller,
                'CallStatus': 'in-progress', **extra}

    def _assert_assistant(self, texml):
        response = ElementTree.fromstring(str(texml))
        self.assertEqual([element.tag for element in response], ['Connect'])
        self.assertEqual(response.find('Connect/AIAssistant').get('id'), self.assistant.sid)
        self.assertEqual(self.call.telnyx_ai_fallback_user, self.owner)
        self.assertIn(self.owner.user, self.call.called_users)
        self.assertFalse(self.call.answered_user)

    def test_direct_number_exhausts_phones_and_replays_duplicate_dial_result(self):
        self.owner.with_context(no_telnyx_create=True).write({
            'telnyx_sip_enabled': True, 'telnyx_sip_username': 'assistant-owner-sip',
        })
        number = self.env['connect.telnyx.number'].with_context(skip_telnyx_sync=True).create({
            'phone_number': self.call.called, 'destination': 'user', 'user': self.owner.id,
        })
        first = ElementTree.fromstring(str(number._render(self._request())))
        self.assertIn(self.owner.telnyx_client_username, first.findtext('Dial/Sip'))
        client_failure = self._request(DialCallStatus='busy', DialCallSid='client-leg')
        second = self.owner._telnyx_on_call_action(self.owner.id, client_failure)
        self.assertIn(self.owner.telnyx_sip_username, ElementTree.fromstring(second).findtext('Dial/Sip'))
        self.assertEqual(self.owner._telnyx_on_call_action(self.owner.id, client_failure), second)
        self.assertFalse(self.call.telnyx_ai_fallback_user)
        sip_failure = self._request(DialCallStatus='no-answer', DialCallSid='sip-leg')
        self._assert_assistant(self.owner._telnyx_on_call_action(self.owner.id, sip_failure))
        self.call.telnyx_ai_conversation_id = 'conversation-already-started'
        self.assertIsNone(ElementTree.fromstring(
            self.owner._telnyx_on_call_action(self.owner.id, sip_failure)).find('Connect'))

    def test_menu_and_salesperson_keep_the_incoming_recording_policy(self):
        flow = self.env['connect.telnyx.callflow'].create({
            'name': 'Operators', 'route_to_salesperson': True, 'ring_users': [(4, self.owner.id)]})
        for initial, changed in [('mandatory', 'off'), ('off', 'mandatory')]:
            self.channel.telnyx_capture_policy = initial
            self.env['connect.settings'].sudo().set_param('telnyx_recording_policy', changed)
            for response in (flow._render(self._request()), flow._finish_menu(self._request(), 'continue', None)):
                dial = ElementTree.fromstring(str(response)).find('Dial')
                self.assertEqual(bool(dial.get('record')), initial == 'mandatory')

    def _check_personal_recording_policy(self, initial, changed):
        self.owner.with_context(no_telnyx_create=True).write({
            'telnyx_sip_enabled': True, 'telnyx_sip_username': 'owner-desk-phone'})
        settings = self.env['connect.settings'].sudo()
        settings.set_param('telnyx_recording_policy', initial)
        self.channel._telnyx_capture_leg({'CallStatus': 'in-progress'})
        first = ElementTree.fromstring(self.owner._telnyx_render(self._request())).find('Dial')
        self.assertIn(self.owner.telnyx_client_username, first.findtext('Sip'))
        self.assertEqual(bool(first.get('record')), initial == 'mandatory')
        settings.set_param('telnyx_recording_policy', changed)
        action = self._request(DialCallStatus='no-answer', DialCallSid='unanswered-client')
        second = ElementTree.fromstring(self.owner._telnyx_on_call_action(self.owner.id, action)).find('Dial')
        self.assertIn(self.owner.telnyx_sip_username, second.findtext('Sip'))
        self.assertEqual(bool(second.get('record')), initial == 'mandatory')
        leg = self.env['connect.channel'].create({
            'call': self.call.id, 'parent_channel': self.channel.id, 'sid': 'answered-sip',
            'status': 'in-progress', 'called_pbx_user': self.owner.id, 'called_user': self.owner.user.id})
        leg._telnyx_capture_leg({'CallStatus': 'in-progress'})
        self.assertEqual(leg._telnyx_capture_snapshot()['state'], 'automatic' if second.get('record') else 'off')

    def test_second_personal_phone_keeps_mandatory_recording(self):
        self._check_personal_recording_policy('mandatory', 'off')

    def test_second_personal_phone_keeps_recording_off(self):
        self._check_personal_recording_policy('off', 'mandatory')

    def test_outcome_override_beats_default_and_only_unreachable_uses_ai(self):
        self.owner.write({
            'telnyx_unavailable_action': 'voicemail',
            'telnyx_busy_action': 'hangup',
            'telnyx_unreachable_action': 'ai_assistant',
        })
        self.owner._telnyx_render(self._request())
        result = self.owner._telnyx_on_call_action(
            self.owner.id, self._request(DialCallStatus='failed'))
        self._assert_assistant(result)

    def test_disabling_phone_preserves_earlier_no_answer(self):
        self.owner.with_context(no_telnyx_create=True).write({
            'telnyx_sip_enabled': True, 'telnyx_sip_username': 'other-device',
            'telnyx_no_answer_action': 'voicemail', 'telnyx_unreachable_action': 'hangup'})
        self.owner._telnyx_render(self._request())
        second = self.owner._telnyx_on_call_action(self.owner.id, self._request(
            DialCallStatus='no-answer', DialCallSid='failed-web'))
        self.assertIn('other-device', second)
        self.owner.telnyx_client_enabled = False
        self.assertIn('no_answer', self.call.telnyx_attempt_ids.mapped('outcome'))
        last = self.owner._telnyx_on_call_action(self.owner.id, self._request(
            DialCallStatus='failed', DialCallSid='failed-sip'))
        self.assertIn('<Record', last)
        self.owner.with_context(no_telnyx_create=True).telnyx_client_enabled = True
        self.assertEqual(self.env['connect.telnyx.user_callflow'].with_context(active_test=False).search_count([
            ('user', '=', self.owner.id), ('callflow_type', '=', 'client')]), 1)

    def test_no_answer_wins_even_if_last_phone_failed_and_sid_missing(self):
        self.owner.with_context(no_telnyx_create=True).write({
            'telnyx_sip_enabled': True, 'telnyx_sip_username': 'other-device',
            'telnyx_no_answer_action': 'voicemail', 'telnyx_unreachable_action': 'hangup',
        })
        first = ElementTree.fromstring(self.owner._telnyx_render(self._request()))

        def callback(xml, status):
            query = xml.find('Dial').get('action').split('?')[1]
            return self.owner._telnyx_on_call_action(self.owner.id, self._request(
                DialCallStatus=status, attempt_id=parse_qs(query)['attempt_id'][0]))

        second = callback(first, 'no-answer')
        self.assertIn('other-device', second)
        self.assertEqual(callback(first, 'no-answer'), second)
        last = callback(ElementTree.fromstring(second), 'failed')
        self.assertIn('<Record', last)
        self.assertEqual(callback(ElementTree.fromstring(second), 'failed'), last)
        self.assertIn('<Hangup', callback(first, 'no-answer'))
        self.assertFalse(self.call.telnyx_ai_fallback_user)

    def test_busy_wins_over_canceled_child_on_live_parent(self):
        self.owner.with_context(no_telnyx_create=True).write({
            'telnyx_sip_enabled': True, 'telnyx_sip_username': 'other-device',
            'telnyx_busy_action': 'voicemail', 'telnyx_unreachable_action': 'hangup',
        })
        self.owner._telnyx_render(self._request())
        self.call.status = 'canceled'
        self.assertIn('<Dial', self.owner._telnyx_on_call_action(self.owner.id, self._request(
            DialCallStatus='canceled', DialCallSid='failed-web')))
        self.assertIn('<Record', self.owner._telnyx_on_call_action(self.owner.id, self._request(
            DialCallStatus='busy', DialCallSid='busy-sip')))

    def test_no_phones_and_forward_loop(self):
        other = self._create_web_phone_user('other_employee')
        for user, number in [(self.owner, '4301'), (other, '4302')]:
            self.env['connect.telnyx.exten'].create({
                'number': number, 'dst': f'connect.user,{user.id}',
            })
            user.with_context(no_telnyx_create=True).telnyx_client_username = False
        self.owner.write({'telnyx_unreachable_action': 'extension',
                          'telnyx_unreachable_exten': other.telnyx_exten.id})
        other.telnyx_unreachable_action = 'voicemail'
        self.assertIn('<Record', self.owner._telnyx_render(self._request()))
        other.write({'telnyx_unreachable_action': 'extension',
                     'telnyx_unreachable_exten': self.owner.telnyx_exten.id})
        self.assertIn('<Hangup', self.owner._telnyx_render(self._request()))

    def test_forward_starts_fresh_attempt_and_never_rings_exhausted_owner(self):
        other = self._create_web_phone_user('second_employee')
        for user, number in [(self.owner, '4303'), (other, '4304')]:
            self.env['connect.telnyx.exten'].create({
                'number': number, 'dst': f'connect.user,{user.id}',
            })
        for user, dest in [(self.owner, other), (other, self.owner)]:
            user.write({'telnyx_busy_action': 'extension', 'telnyx_busy_exten': dest.telnyx_exten.id})
        self.owner._telnyx_render(self._request())
        request = self._request(DialCallStatus='busy', DialCallSid='original')
        forwarded = self.owner._telnyx_on_call_action(self.owner.id, request)
        self.assertIn(other.telnyx_client_username, forwarded)
        self.assertEqual(self.owner._telnyx_on_call_action(self.owner.id, request), forwarded)
        result = other._telnyx_on_call_action(other.id, self._request(
            DialCallStatus='busy', DialCallSid='forwarded'))
        self.assertIn('<Hangup', result)

    def test_invalid_fallback_settings(self):
        for vals in [
            {'telnyx_busy_action': 'extension'},
            {'telnyx_no_answer_action': 'ai_assistant', 'telnyx_unavailable_action': False,
             'telnyx_fallback_assistant': False},
        ]:
            with self.subTest(vals=vals), self.assertRaises(ValidationError), self.env.cr.savepoint():
                self.owner.write(vals)

    def test_salesperson_uses_override_before_default_flow(self):
        self.owner.write({
            'telnyx_unavailable_action': 'voicemail', 'telnyx_busy_action': 'hangup',
            'telnyx_no_answer_action': 'voicemail', 'telnyx_unreachable_action': 'voicemail',
        })
        flow = self.env['connect.telnyx.callflow'].create({
            'name': 'Sales overrides', 'route_to_salesperson': True,
            'prompt_message': 'Main menu',
        })
        self.assertIn('<Dial', str(flow._render(self._request())))
        self.partner.user_id = False
        for status, tag in [('busy', '<Hangup'), ('no-answer', '<Record'), ('failed', '<Record')]:
            result = str(flow._on_salesperson_call_action(flow.id, self._request(DialCallStatus=status)))
            self.assertIn(tag, result)
            self.assertNotIn('Main menu', result)
        self.owner.telnyx_no_answer_action = 'default'
        self.assertIn('Main menu', str(flow._on_salesperson_call_action(
            flow.id, self._request(DialCallStatus='no-answer'))))

    def test_stale_callback_after_parent_hangup_or_answer(self):
        self.owner._telnyx_render(self._request())
        self.channel.status = 'completed'
        request = self._request(DialCallStatus='busy')
        self.assertIn('<Hangup', self.owner._telnyx_on_call_action(self.owner.id, request))
        self.channel.status = 'in-progress'
        self.call.answered_user = self.owner.user
        self.assertIn('<Hangup', self.owner._telnyx_on_call_action(self.owner.id, request))
        self.assertFalse(self.call.telnyx_ai_fallback_user)

    def test_sharing_requires_opt_in_and_recording(self):
        other = self._create_connect_user('assistant_other_user')
        selection = {'telnyx_unavailable_action': 'ai_assistant',
                     'telnyx_fallback_assistant': self.assistant.id}
        self.assertFalse(self.assistant.share_for_unanswered_calls)
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            other.write(selection)
        self.assistant.share_for_unanswered_calls = True
        other.write(selection)
        self.assertEqual(other._telnyx_get_fallback_assistant(), self.assistant)
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            self.assistant.share_for_unanswered_calls = False
        self.assistant.record_calls = False
        self.assertFalse(other._telnyx_get_fallback_assistant())
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            other.write(selection)
        other.telnyx_unavailable_action = 'voicemail'
        self.assistant.share_for_unanswered_calls = False
        self.assistant.record_calls = True
        self.assertEqual(self.owner._telnyx_get_fallback_assistant(), self.assistant)

    def test_shared_assistant_used_only_by_an_outcome(self):
        self.assistant.share_for_unanswered_calls = True
        other = self._create_connect_user('shared_busy_only')
        other.write({'telnyx_busy_action': 'ai_assistant',
                     'telnyx_fallback_assistant': self.assistant.id})
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            self.assistant.share_for_unanswered_calls = False
        other.telnyx_busy_action = 'hangup'
        self.assistant.share_for_unanswered_calls = False

    def test_shared_calls_same_caller_different_recipients(self):
        self.assistant.share_for_unanswered_calls = True
        other = self._create_connect_user(
            'assistant_other_recipient', telnyx_unavailable_action='ai_assistant',
            telnyx_fallback_assistant=self.assistant.id)
        other_call = self.env['connect.call'].create({
            'caller': self.call.caller, 'called': '+12025550132',
            'partner': self.partner.id, 'direction': 'incoming', 'status': 'in-progress',
        })
        other_channel = self.env['connect.channel'].create({
            'sid': 'other-shared-call', 'call': other_call.id, 'caller': self.call.caller,
            'called': other_call.called, 'technical_direction': 'inbound',
        })
        self.owner.with_context(no_telnyx_create=True).telnyx_client_username = False
        self._assert_assistant(self.owner._telnyx_render(self._request()))
        self.partner.user_id = other.user
        flow = self.env['connect.telnyx.callflow'].create({
            'name': 'Shared assistant sales routing', 'route_to_salesperson': True,
        })
        xml = flow._render(self._request(CallSid=other_channel.sid))
        self.assertEqual(ElementTree.fromstring(str(xml)).find('Connect/AIAssistant').get('id'),
                         self.assistant.sid)
        self.assertEqual(other_call.telnyx_ai_fallback_user, other)
        self.assertEqual(self.assistant._transfer_users(), [(self.owner.name, self.owner)])
        self.assertEqual(self.call.telnyx_ai_fallback_user, self.owner)
        for call, channel in [(other_call, other_channel), (self.call, self.channel)]:
            payload = {'call_control_id': channel.sid, 'assistant_id': self.assistant.sid,
                       'conversation_id': 'conversation-' + channel.sid}
            self.assertEqual(call._telnyx_link_ai_conversation(payload), call)
            self.assertEqual(call._telnyx_link_ai_conversation(payload), call)
        self.assertFalse(other_call._telnyx_link_ai_conversation(dict(
            payload, call_control_id=other_channel.sid)))
        self.assertFalse(other_call._telnyx_find_ai_call({
            'id': self.call.telnyx_ai_conversation_id, 'metadata': {'call_control_id': other_channel.sid},
        }))
        request = {'title': 'Private request', 'summary': 'Call back this afternoon.'}
        self.assertFalse(self.assistant._execute_tool('register_call_request', request)['ok'])
        result = self.assistant._execute_tool('register_call_request', request, other_channel.sid)
        self.assertEqual(result['call_id'], other_call.id)
        self.assertFalse(any('Private request' in (msg.body or '') for msg in self.call.message_ids))
        with patch.object(Settings, '_telnyx_api_request', return_value={'data': []}):
            recording = other_call._telnyx_sync_ai_conversation({
                'id': other_call.telnyx_ai_conversation_id,
                'metadata': {'call_control_id': other_channel.sid, 'assistant_id': self.assistant.sid},
            }, summary='Other recipient only')
        self.assertEqual(recording.called_user, other.user)
        self.assertEqual(recording.call, other_call)
        self.assertNotIn('Other recipient only', self.call.summary or '')

    def test_salesperson_uses_the_person_who_was_rung(self):
        flow = self.env['connect.telnyx.callflow'].create({
            'name': 'Personal assistant fallback', 'route_to_salesperson': True,
        })
        self.assertIsNotNone(ElementTree.fromstring(str(flow._render(self._request()))).find('Dial'))
        self.partner.user_id = False
        self._assert_assistant(flow._on_salesperson_call_action(
            flow.id, self._request(DialCallStatus='no-answer'),
        ))

    def test_salesperson_without_credentials_uses_assistant_before_prompt(self):
        self.owner.with_context(no_telnyx_create=True).telnyx_client_username = False
        flow = self.env['connect.telnyx.callflow'].create({
            'name': 'Personal assistant without devices', 'route_to_salesperson': True,
        })
        self._assert_assistant(flow._render(self._request()))

    def test_direct_number_can_still_leave_voicemail(self):
        self.owner.write({'telnyx_unavailable_action': 'voicemail'})
        self.owner._telnyx_render(self._request())
        response = ElementTree.fromstring(self.owner._telnyx_on_call_action(
            self.owner.id, self._request(DialCallStatus='no-answer'),
        ))
        self.assertIsNotNone(response.find('Record'))
        self.assertIsNone(response.find('Connect'))

    def test_personal_recording_and_call_require_contact_access(self):
        self.owner.with_context(no_telnyx_create=True).telnyx_client_username = False
        self._assert_assistant(self.owner._telnyx_render(self._request()))
        recording = self.env['connect.recording'].with_context(skip_transcription=True).create({
            'call': self.call.id, 'called_user': self.owner.user.id, 'source': 'telnyx-ai',
        })
        owner = self.owner.user
        self.assertTrue(compat.has_access(self.call.with_user(owner), 'read'))
        self.assertTrue(compat.has_access(recording.with_user(owner), 'read'))
        for record, field in ((self.call, 'caller'), (recording, 'source')):
            visible = record.with_user(owner)
            self.assertEqual(visible.search([('id', '=', record.id)]), visible)
            self.assertEqual(visible.read([field])[0][field], record[field])
        self.env['ir.rule'].create({
            'name': 'Hide this caller from the fallback owner',
            'model_id': self.env['ir.model']._get_id('res.partner'),
            'domain_force': "[('id', '!=', %s)] if user.id == %s else []" % (self.partner.id, owner.id),
        })
        self.assertFalse(compat.has_access(self.partner.with_user(owner), 'read'))
        self.assertFalse(compat.has_access(self.call.with_user(owner), 'read'))
        self.assertFalse(compat.has_access(recording.with_user(owner), 'read'))
        self.assertFalse(self.call.with_user(owner).search([('id', '=', self.call.id)]))
        self.assertFalse(recording.with_user(owner).search([('id', '=', recording.id)]))
        for record, field in ((self.call, 'caller'), (recording, 'source')):
            with self.assertRaises(AccessError):
                record.with_user(owner).read([field])
        recording.call = False
        self.assertFalse(compat.has_access(recording.with_user(owner), 'read'))


@tagged('post_install', '-at_install')
class TestTelnyxRouting(TelnyxTestCommon):
    """Inbound routing of calls arriving on a Telnyx number."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.settings = cls.env['connect.settings'].sudo()
        cls.settings.set_param('telnyx_auto_sync', False)
        cls.number = cls.env['connect.telnyx.number'].with_context(
            skip_telnyx_sync=True).create({
                'phone_number': '+15550001111',
                'sid': 'number-sid',
            })
        cls.user = cls._create_web_phone_user('telnyx_routing')

    def _request(self, **kwargs):
        request = {
            'To': '+15550001111',
            'Called': '+15550001111',
            'From': '+15550002222',
            'Caller': '+15550002222',
            'CallSid': 'inbound-test',
            'CallStatus': 'initiated',
        }
        request.update(kwargs)
        return request

    def test_inbound_number_call_uses_its_destination(self):
        self.number.with_context(skip_telnyx_sync=True).write({
            'destination': 'user',
            'user': self.user.id,
        })
        with patch.object(type(self.env['connect.call']),
                          '_on_telnyx_call_status', autospec=True):
            result = str(self.env['connect.telnyx.number']._route_call(
                self._request()))
        self.assertIn('<Dial', result)
        self.assertNotIn('Number not found', result)

    def test_inbound_number_call_falls_back_to_extension(self):
        self.env['connect.telnyx.exten'].create({
            'number': '+15550001111',
            'dst': 'connect.user,{}'.format(self.user.id),
        })
        with patch.object(type(self.env['connect.call']),
                          '_on_telnyx_call_status', autospec=True):
            result = str(self.env['connect.telnyx.number']._route_call(
                self._request()))
        self.assertIn('<Dial', result)

    def test_unconfigured_number_does_not_dial_itself(self):
        with patch.object(type(self.env['connect.call']),
                          '_on_telnyx_call_status', autospec=True):
            result = str(self.env['connect.telnyx.number']._route_call(
                self._request()))
        self.assertIn('Number not configured', result)
        self.assertNotIn('<Dial', result)

    def test_domain_routes_pstn_leg_to_the_number(self):
        """Numbers attached to the domain application before the number
        application existed still land in domain._route_call()."""
        self.number.with_context(skip_telnyx_sync=True).write({
            'destination': 'user',
            'user': self.user.id,
        })
        with patch.object(type(self.env['connect.call']),
                          '_on_telnyx_call_status', autospec=True):
            result = str(self.env['connect.telnyx.domain']._route_call(
                self._request()))
        self.assertIn('<Sip', result)
        self.assertNotIn('<Number', result)

    def test_domain_never_dials_out_for_a_pstn_caller(self):
        """An inbound PSTN leg for an unknown destination must not
        re-originate an outbound call to the dialled number."""
        self.env['connect.telnyx.outgoing_callerid'].create({
            'number': '+15550003333',
            'friendly_name': 'Default',
            'is_default': True,
        })
        request = self._request(To='+15550009999', Called='+15550009999')
        with patch.object(type(self.env['connect.call']),
                          '_on_telnyx_call_status', autospec=True):
            result = str(self.env['connect.telnyx.domain']._route_call(request))
        self.assertIn('Extension not found', result)
        self.assertNotIn('<Dial', result)

    def test_replayed_domain_dial_preserves_initial_recording_and_scope(self):
        self.env['connect.telnyx.outgoing_callerid'].create({
            'number': '+15550003333', 'friendly_name': 'Default', 'is_default': True})
        self.settings.set_param('telnyx_verify_requests', True)
        domain = self.env['connect.telnyx.domain']
        for index, (initial, changed) in enumerate([
                (('mandatory', 'pci'), ('off', 'off')),
                (('mandatory', 'pci'), ('mandatory', 'off')),
                (('mandatory', 'off'), ('mandatory', 'pci')),
                (('off', 'off'), ('mandatory', 'pci')),
                (('legacy', 'off'), ('legacy', 'off'))]):
            request = self._request(
                CallSid='domain-replay-%s' % index, Direction='inbound', Called=False, Caller=False,
                From=f'sip:{self.user.telnyx_client_username}@sip.telnyx.com',
                To=f'sip:+15550009999@{self.domain.domain_name}')
            for attempt, (policy, redaction) in enumerate((initial, changed)):
                if initial[0] == 'legacy':
                    self.user.record_calls = bool(attempt)
                self.settings.set_param('telnyx_recording_policy', policy)
                self.settings.set_param('telnyx_recording_redaction', redaction)
                dial = ElementTree.fromstring(str(domain._route_call(request))).find('Dial')
                self.assertIsNotNone(dial)
                self.assertEqual(bool(dial.get('record')), initial[0] == 'mandatory')
                self.assertEqual(dial.get('recordingRedaction'), 'pci' if initial[1] == 'pci' else None)

    def test_domain_dials_out_for_a_sip_caller(self):
        self.env['connect.telnyx.outgoing_callerid'].create({
            'number': '+15550003333',
            'friendly_name': 'Default',
            'is_default': True,
        })
        request = self._request(
            To='+15550009999', Called=False,
            Caller='sip:{}@{}'.format(
                self.user.telnyx_client_username, self.domain.domain_name))
        with patch.object(type(self.env['connect.call']),
                          '_on_telnyx_call_status', autospec=True):
            result = str(self.env['connect.telnyx.domain']._route_call(request))
        self.assertIn('<Number', result)

    def test_domain_records_outbound_call_when_caller_is_in_from(self):
        self.env['connect.telnyx.outgoing_callerid'].create({
            'number': '+15550003333',
            'friendly_name': 'Default',
            'is_default': True,
        })
        personal = self.env['connect.telnyx.outgoing_callerid'].create({
            'number': '+15550004444', 'friendly_name': 'Personal',
        })
        self.user.with_context(skip_telnyx_sync=True).write({
            'telnyx_outgoing_callerid': personal.id, 'record_calls': True,
        })
        request = self._request(
            To='+15550009999', Called=False, Caller=False,
            From='{}@sip.telnyx.eu'.format(
                self.user.telnyx_client_username),
            CallerId=self.user.telnyx_client_username,
        )
        with patch.object(type(self.env['connect.call']),
                          '_on_telnyx_call_status', autospec=True):
            result = str(self.env['connect.telnyx.domain']._route_call(request))
        self.assertIn('callerId="{}"'.format(personal.number), result)
        self.assertIn('record="record-from-answer"', result)
        self.assertIn('recordingStatusCallback=', result)

    def test_domain_routes_bare_sip_uri_to_extension(self):
        """Telnyx may omit sip: from the routing webhook destination."""
        self.env['connect.telnyx.exten'].create({
            'number': '9876',
            'dst': 'connect.user,{}'.format(self.user.id),
        })
        request = self._request(
            To='9876@{}'.format(self.domain.domain_name),
            Called='9876@{}'.format(self.domain.domain_name),
            From='{}@sip.telnyx.com'.format(
                self.user.telnyx_client_username),
            Caller='{}@sip.telnyx.com'.format(
                self.user.telnyx_client_username),
            Direction='inbound',
        )
        with patch.object(type(self.env['connect.call']),
                          '_on_telnyx_call_status', autospec=True):
            result = str(self.env['connect.telnyx.domain']._route_call(request))
        self.assertIn('<Dial', result)
        self.assertNotIn('loop', result.lower())

    def test_callflow_handles_both_sip_formats_and_a_lone_caller_id(self):
        line = self.env['connect.telnyx.outgoing_callerid'].create({
            'number': '+12025550158', 'friendly_name': 'Main', 'is_default': True})
        flow = self.env['connect.telnyx.callflow'].create({'name': 'Accounts', 'ring_users': [(4, self.user.id)]})
        self.env['connect.telnyx.exten'].create({'number': '9876', 'dst': f'connect.telnyx.callflow,{flow.id}'})
        to = '9876@' + self.domain.domain_name
        address = self.user.telnyx_client_username + '@sip.telnyx.com'
        for source, expected in (({'Caller': address}, line.number), ({'Caller': 'sip:' + address}, line.number),
                                 ({'CallerId': '+12025550132'}, '+12025550132')):
            request = {'To': to, 'Called': to, 'Direction': 'inbound', 'CallSid': 'flow-caller',
                       'CallStatus': 'initiated', **source}
            with self.subTest(source=source), patch.object(type(self.env['connect.call']), '_on_telnyx_call_status'):
                xml = str(self.env['connect.telnyx.domain']._route_call(request))
                self.assertEqual(ElementTree.fromstring(xml).find('Dial').get('callerId'), expected)

    def test_messaging_failure_does_not_abort_the_number_update(self):
        class Messaging:
            @staticmethod
            def update(*args, **kwargs):
                raise Exception('409 Messaging activation failed')

        class PhoneNumbers:
            messaging = Messaging()

            @staticmethod
            def update(*args, **kwargs):
                return True

        class Client:
            phone_numbers = PhoneNumbers()

        self.settings.set_param(
            'telnyx_messaging_profile_id', 'profile-test')
        self.env['connect.telnyx.number'].get_number_app().with_context(
            skip_telnyx_sync=True).write({'sid': 'number-app-sid'})
        # Must not raise: a number without SMS capability may still be
        # used for voice.
        self.number._update_telnyx_number(Client())

    def test_account_sid_is_taken_from_whoami(self):
        self.settings.set_param('telnyx_account_sid', False)

        def api_response(_self, method, path, **kwargs):
            self.assertEqual(path, 'whoami')
            return {'data': {'organization_id': 'org-test',
                             'user_id': 'user-test'}}

        with patch.object(Settings, '_telnyx_api_request', autospec=True,
                          side_effect=api_response):
            account_sid = self.settings._ensure_telnyx_account_sid()
        self.assertEqual(account_sid, 'org-test')
        self.assertEqual(
            self.settings.get_param('telnyx_account_sid'), 'org-test')


@tagged('post_install', '-at_install')
class TestTelnyxChannelMapping(TelnyxTestCommon):
    """Telnyx reports the call parties differently depending on the
    webhook, and the ledger has to store them either way."""

    def test_application_webhook_params(self):
        mapped = self.env['connect.channel']._map_telnyx_params({
            'CallSid': 'call-1',
            'Caller': '+15550001111',
            'Called': '+15550002222',
            'To': '+15550002222',
            'CallStatus': 'ringing',
            'Direction': 'inbound',
        })
        self.assertEqual(mapped['caller'], '+15550001111')
        self.assertEqual(mapped['called'], '+15550002222')

    def test_call_progress_params_use_from_and_to(self):
        mapped = self.env['connect.channel']._map_telnyx_params({
            'CallSid': 'call-2',
            'From': '+15550001111',
            'To': '+15550002222',
            'CallerId': '+15550001111',
            'CallStatus': 'completed',
            'CallDuration': '9',
            'Direction': 'inbound',
        })
        self.assertEqual(mapped['caller'], '+15550001111')
        self.assertEqual(mapped['called'], '+15550002222')
        self.assertEqual(mapped['duration'], 9)

    def test_call_progress_params_keep_initial_channel_values(self):
        """A partial final callback must not clear the initial metadata."""
        channel = self.env['connect.channel'].process_channel_event({
            'sid': 'call-3',
            'caller': '+15550001111',
            'called': '200@test-connect.sip.telnyx.com',
            'to': '200@test-connect.sip.telnyx.com',
            'technical_direction': 'inbound',
            'status': 'in-progress',
            'duration': 0,
        })
        mapped = channel._map_telnyx_params({
            'CallSid': 'call-3',
            'CallStatus': 'completed',
            'CallDuration': '5',
        })
        self.assertEqual(mapped['caller'], '+15550001111')
        self.assertEqual(mapped['called'], '200@test-connect.sip.telnyx.com')
        self.assertEqual(mapped['technical_direction'], 'inbound')
        self.assertEqual(mapped['duration'], 5)
        updated = self.env['connect.channel'].process_channel_event(mapped)
        self.assertEqual(updated.technical_direction, 'inbound')
        self.assertEqual(updated.called_number, '200')

    def test_inbound_dialplan_carries_the_caller_id(self):
        """The web phone shows who is calling only if the Dial verb has
        a caller ID; an inbound PSTN webhook reports it as From."""
        user = self._create_web_phone_user('telnyx_caller_id')
        request = {
            'To': '+15550001111', 'Called': '+15550001111',
            'From': '+15550007777', 'CallerId': '+15550007777',
            'CallSid': 'caller-id-test', 'CallStatus': 'initiated',
        }
        result = str(user._telnyx_render(request=request))
        self.assertIn('callerId="+15550007777"', result)

    def test_colleague_without_extension_presents_a_real_number(self):
        office, personal = self.env['connect.telnyx.outgoing_callerid'].create([
            {'number': '+12025550158', 'friendly_name': 'Office', 'is_default': True},
            {'number': '+12025550159', 'friendly_name': 'Personal'}])
        colleague = self._create_web_phone_user('telnyx_no_extension')
        user = self._create_web_phone_user('telnyx_called_colleague')
        request = {'From': 'sip:%s@sip.telnyx.com' % colleague.telnyx_client_username, 'To': '101'}
        self.assertIn(f'callerId="{office.number}"', str(user._telnyx_render(request=request)))
        colleague.telnyx_outgoing_callerid = personal
        self.assertIn(f'callerId="{personal.number}"', str(user._telnyx_render(request=request)))
        colleague.telnyx_outgoing_callerid = False
        office.is_default = False
        self.assertNotIn('callerId', str(user._telnyx_render(request=request)))

    def test_provider_error_is_escaped_in_the_notification(self):
        user = self._create_web_phone_user('telnyx_error_notice')
        call = self.env['connect.call'].create({
            'caller': '101', 'called': '+15550001111', 'direction': 'outgoing', 'caller_user': user.user.id})
        channel = self.env['connect.channel'].create({
            'sid': 'error-notice', 'call': call.id, 'caller_user': user.user.id})
        with patch.object(type(self.env['connect.settings']), 'connect_notify') as notify:
            self.env['connect.call']._notify_telnyx_error(channel, {'error_message': '<img src=x>'})
        self.assertEqual(notify.call_args.kwargs['message'], '&lt;img src=x&gt;')


@tagged('post_install', '-at_install')
class TestTelnyxOutboundVoiceProfile(TelnyxTestCommon):
    """Telnyx rejects an outbound call from a connection that carries no
    outbound voice profile, before any webhook reaches Odoo."""

    def test_profile_is_taken_from_the_account(self):
        self.env['connect.settings'].sudo().set_param(
            'telnyx_outbound_voice_profile_id', False)

        def api_response(_self, method, path, **kwargs):
            self.assertEqual((method, path), ('GET', 'outbound_voice_profiles'))
            return {'data': [{'id': 'ovp-1', 'name': 'Default', 'enabled': True}]}

        with patch.object(Settings, '_telnyx_api_request', autospec=True,
                          side_effect=api_response):
            profile_id = self.env[
                'connect.settings']._ensure_telnyx_outbound_voice_profile()
        self.assertEqual(profile_id, 'ovp-1')

    def test_texml_app_params_carry_the_profile(self):
        self.env['connect.settings'].sudo().set_param(
            'telnyx_outbound_voice_profile_id', 'ovp-1')
        params = self.env['connect.telnyx.number'].get_number_app(
        )._texml_app_params()
        self.assertEqual(
            params['outbound'], {'outbound_voice_profile_id': 'ovp-1'})

    def test_sync_resolves_the_profile_up_front(self):
        """The profile is provisioned by the account sync, not by hand."""
        self.settings = self.env['connect.settings'].sudo()
        self.settings.set_param('telnyx_outbound_voice_profile_id', False)
        paths = []

        def api_response(_self, method, path, **kwargs):
            paths.append(path)
            if path == 'outbound_voice_profiles':
                return {'data': [{'id': 'ovp-sync', 'enabled': True}]}
            return {'data': {}}

        sync_models = [
            'connect.telnyx.texml', 'connect.telnyx.ai_assistant',
            'connect.telnyx.domain', 'connect.telnyx.number',
            'connect.telnyx.outgoing_callerid',
            'connect.telnyx.whatsapp_sender',
            'connect.telnyx.whatsapp_template', 'connect.telnyx.rcs_agent',
        ]
        with ExitStack() as stack:
            stack.enter_context(patch.object(
                Settings, '_telnyx_api_request', autospec=True,
                side_effect=api_response))
            stack.enter_context(patch.object(
                Settings, '_ensure_telnyx_messaging_profile', autospec=True,
                return_value='profile'))
            for model_name in sync_models:
                stack.enter_context(patch.object(
                    type(self.env[model_name]), 'sync', autospec=True,
                    return_value=True))
            stack.enter_context(patch.object(
                CoreSettings, 'connect_notify', autospec=True))
            self.env['connect.settings'].telnyx_sync()
        self.assertIn('outbound_voice_profiles', paths)
        self.assertEqual(
            self.env['connect.settings'].get_param(
                'telnyx_outbound_voice_profile_id'), 'ovp-sync')

    def test_missing_profile_does_not_break_the_resource(self):
        """A profile that cannot be resolved is logged, not raised."""
        self.env['connect.settings'].sudo().set_param(
            'telnyx_outbound_voice_profile_id', False)

        def api_error(_self, method, path, **kwargs):
            raise ValidationError('Telnyx API returned HTTP 403')

        with patch.object(Settings, '_telnyx_api_request', autospec=True,
                          side_effect=api_error):
            params = self.env['connect.telnyx.number'].get_number_app(
            )._texml_app_params()
        self.assertNotIn('outbound', params)

    def test_blocked_destination_is_reported(self):
        """A profile that forbids our own country is the reason outbound
        calls die before any webhook — say so instead of staying silent."""
        settings = self.env['connect.settings'].sudo()
        settings.set_param('telnyx_outbound_voice_profile_id', 'ovp-1')

        def api_response(_self, method, path, **kwargs):
            return {'data': {'id': 'ovp-1', 'name': 'Default',
                             'whitelisted_destinations': ['US', 'CA']}}

        with patch.object(Settings, '_telnyx_api_request', autospec=True,
                          side_effect=api_response), patch.object(
                              Settings, '_telnyx_local_regions', autospec=True,
                              return_value=['PL']), patch.object(
                                  CoreSettings, 'connect_notify',
                                  autospec=True) as notify:
            ok = settings._check_telnyx_outbound_destinations()
        self.assertFalse(ok)
        message = notify.call_args[0][1]
        self.assertIn('PL', message)
        self.assertIn('rejected by Telnyx', message)

    def test_allowed_destination_is_not_reported(self):
        settings = self.env['connect.settings'].sudo()
        settings.set_param('telnyx_outbound_voice_profile_id', 'ovp-1')

        def api_response(_self, method, path, **kwargs):
            return {'data': {'id': 'ovp-1', 'name': 'Default',
                             'whitelisted_destinations': ['US', 'CA']}}

        with patch.object(Settings, '_telnyx_api_request', autospec=True,
                          side_effect=api_response), patch.object(
                              Settings, '_telnyx_local_regions', autospec=True,
                              return_value=['US']), patch.object(
                                  CoreSettings, 'connect_notify',
                                  autospec=True) as notify:
            ok = settings._check_telnyx_outbound_destinations()
        self.assertTrue(ok)
        notify.assert_not_called()

    def test_destinations_typed_in_settings_reach_telnyx(self):
        """The administrator edits the allowed regions in Odoo."""
        settings = self.env['connect.settings'].sudo()
        settings.set_param('telnyx_outbound_voice_profile_id', 'ovp-1')
        captured = {}

        def api_response(_self, method, path, **kwargs):
            captured['method'] = method
            captured['path'] = path
            captured['payload'] = kwargs.get('payload')
            return {'data': {'id': 'ovp-1'}}

        with patch.object(Settings, '_telnyx_api_request', autospec=True,
                          side_effect=api_response):
            settings.search([], limit=1).write(
                {'telnyx_outbound_destinations': 'pl , de,US'})
        self.assertEqual(captured['method'], 'PATCH')
        self.assertEqual(captured['path'], 'outbound_voice_profiles/ovp-1')
        self.assertEqual(
            captured['payload'], {'whitelisted_destinations': ['PL', 'DE', 'US']})

    def test_contradictory_voice_profile_keeps_verified_destinations(self):
        settings = self.env['connect.settings'].sudo()
        settings.set_param('telnyx_outbound_voice_profile_id', 'ovp-1')
        settings.with_context(skip_protected_fields=True).set_param('telnyx_outbound_destinations', 'GB')
        for data in ({'id': 'ovp-1', 'whitelisted_destinations': ['GB']},
                     {'id': 'other', 'whitelisted_destinations': ['GB', 'DE']},
                     {'id': 'ovp-1', 'errors': ['refused']}):
            with patch.object(Settings, '_telnyx_api_request', return_value={'data': data}):
                with self.assertRaisesRegex(ValidationError, 'allowed destinations'), self.env.cr.savepoint():
                    settings.search([], limit=1).write({'telnyx_outbound_destinations': 'GB, DE'})
                self.assertEqual(settings.search([], limit=1).telnyx_outbound_destinations, 'GB')
                settings._read_telnyx_outbound_destinations()
                self.assertEqual(settings.get_param('telnyx_outbound_destinations'), 'GB')

    def test_first_destination_save_keeps_admin_choice_after_profile_discovery(self):
        settings = self.env['connect.settings'].sudo()
        settings.set_param('telnyx_outbound_voice_profile_id', False)
        profile = {'id': 'ovp-1', 'name': 'Default', 'whitelisted_destinations': ['US', 'CA']}
        calls = []

        def api_response(_self, method, path, **kwargs):
            calls.append((method, path))
            if path == 'outbound_voice_profiles':
                self.assertEqual(method, 'GET')
                return {'data': [dict(profile)]}
            self.assertEqual(path, 'outbound_voice_profiles/ovp-1')
            if method == 'PATCH':
                profile.update(kwargs['payload'])
            return {'data': dict(profile)}

        with patch.object(Settings, '_telnyx_api_request', autospec=True, side_effect=api_response):
            settings.search([], limit=1).write({'telnyx_outbound_destinations': 'GB'})
        self.assertEqual(calls[0], ('GET', 'outbound_voice_profiles'))
        self.assertEqual(calls.count(('PATCH', 'outbound_voice_profiles/ovp-1')), 1)
        self.assertEqual(profile['whitelisted_destinations'], ['GB'])
        settings.invalidate_cache()
        self.assertEqual(settings.get_param('telnyx_outbound_destinations'), 'GB')

    def test_empty_destinations_allow_everything(self):
        settings = self.env['connect.settings'].sudo()
        settings.set_param('telnyx_outbound_voice_profile_id', 'ovp-1')
        captured = {}

        def api_response(_self, method, path, **kwargs):
            captured['payload'] = kwargs.get('payload')
            return {'data': {'id': 'ovp-1'}}

        with patch.object(Settings, '_telnyx_api_request', autospec=True,
                          side_effect=api_response):
            settings.search([], limit=1).write(
                {'telnyx_outbound_destinations': ''})
        self.assertEqual(captured['payload'], {'whitelisted_destinations': []})

    def test_connection_params_carry_the_profile(self):
        self.env['connect.settings'].sudo().set_param(
            'telnyx_outbound_voice_profile_id', 'ovp-1')
        self.assertEqual(
            self.domain._connection_outbound_params(),
            {'outbound_voice_profile_id': 'ovp-1'})


@tagged('post_install', '-at_install')
class TestTelnyxCredentialUri(TelnyxTestCommon):
    """A credential answers on the SIP domain of its own connection, and
    Telnyx rejects a leg carrying an empty X- header."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.user = cls._create_web_phone_user('telnyx_uri')

    def test_uri_rings_the_generic_host(self):
        """A credential is rung at sip.telnyx.com; the domain subdomain
        is the inbound side and would loop the leg back into Odoo."""
        uri = self.user._telnyx_credential_uri('client-user')
        self.assertEqual(uri, 'sip:client-user@sip.telnyx.com')
        self.assertNotIn(self.domain.subdomain, uri)

    def test_empty_headers_are_dropped(self):
        uri = self.user._telnyx_credential_uri(
            'client-user', [('X-CallerName', ''), ('X-Partner', 7)])
        self.assertEqual(uri, 'sip:client-user@sip.telnyx.com?X-Partner=7')
        self.assertNotIn('=&', uri)
        self.assertFalse(uri.endswith('='))

    def test_inbound_dialplan_has_no_empty_headers(self):
        """An inbound PSTN call has neither partner nor caller name, and
        that used to render '?X-CallerName=&X-Partner=' — Telnyx answered
        'The custom_headers parameter is invalid' and dropped the leg."""
        request = {
            'To': '+15550001111', 'Called': '+15550001111',
            'From': '+15550009999', 'CallSid': 'uri-test',
            'CallStatus': 'initiated',
        }
        result = str(self.user._telnyx_render(request=request))
        self.assertIn('@sip.telnyx.com', result)
        self.assertNotIn('=&', result)
        self.assertNotIn('X-CallerName=<', result)
        self.assertNotIn('sip.telnyx.com?X-CallerName=&', result)

    def test_domain_refuses_a_credential_leg(self):
        """A leg addressed at a credential must never be re-routed by the
        subdomain application: that is an infinite loop."""
        request = {
            'To': 'client-telnyx_uri@test-connect.sip.telnyx.com',
            'From': '+15550009999', 'CallSid': 'loop-test',
            'CallStatus': 'initiated',
        }
        with patch.object(type(self.env['connect.call']),
                          '_on_telnyx_call_status', autospec=True):
            result = str(self.env['connect.telnyx.domain']._route_call(request))
        self.assertIn('loop', result.lower())
        self.assertNotIn('<Dial', result)


@tagged('post_install', '-at_install')
class TestTelnyxSipUriCalling(TelnyxTestCommon):
    """Telnyx answers 403 to sip:<credential>@sip.telnyx.com until the
    connection allows SIP URI calling."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env['connect.settings'].sudo().set_param('telnyx_outbound_voice_profile_id', 'sip-voice')

    def _client(self, captured):
        class Connections:
            @staticmethod
            def create(**kwargs):
                captured['create'] = kwargs
                return type('Response', (), {'data': type('Data', (), {
                    'id': 'connection-new'})()})()

            @staticmethod
            def update(sid, **kwargs):
                captured['update'] = kwargs
                return True

        class Applications:
            @staticmethod
            def update(sid, **kwargs):
                return True

        class Client:
            credential_connections = Connections()
            texml_applications = Applications()

        return Client()

    def test_created_connection_accepts_internal_sip_uri_calls(self):
        captured = {}
        domain = self.env['connect.telnyx.domain'].with_context(
            no_telnyx_create=True).create({
                'friendly_name': 'Uri Calling',
                'subdomain': 'uri-calling',
                'application': self.env['connect.telnyx.texml'].with_context(
                    install_mode=True).create({
                        'name': 'URI Calling Application',
                        'code_type': 'model_method',
                        'model': 'connect.telnyx.domain',
                        'method': 'route_call',
                    }).id,
            })
        domain.application.with_context(skip_telnyx_sync=True).write(
            {'sid': 'app-sid'})
        domain._create_telnyx_domain(self._client(captured))
        self.assertEqual(captured['create']['outbound'], {'outbound_voice_profile_id': 'sip-voice'})
        self.assertEqual(
            captured['create'].get('sip_uri_calling_preference'), 'internal')

    def test_updated_connection_keeps_sip_uri_calls_allowed(self):
        captured = {}
        self.domain.application.with_context(skip_telnyx_sync=True).write(
            {'sid': 'app-sid'})
        self.domain._update_telnyx_domain(self._client(captured))
        self.assertEqual(captured['update']['outbound'], {'outbound_voice_profile_id': 'sip-voice'})
        self.assertEqual(
            captured['update'].get('sip_uri_calling_preference'), 'internal')
