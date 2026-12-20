from datetime import timedelta
from unittest.mock import patch

from odoo import fields
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import tagged

from ..models.settings import Settings
from .test_ai_assistant import TelnyxAssistantCommon


@tagged('post_install', '-at_install')
class TestTelnyxScheduledEvents(TelnyxAssistantCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.employee = cls._create_web_phone_user('scheduled_owner', originate_provider='telnyx').user
        cls.peer = cls._create_web_phone_user('scheduled_peer', originate_provider='telnyx').user
        cls.caller = cls.env['connect.telnyx.outgoing_callerid'].create({
            'number': '+12025550129', 'friendly_name': 'Outbound test',
        })
        cls.Events = cls.env['connect.telnyx.scheduled_call']
        cls.when = fields.Datetime.now() + timedelta(days=3)
        cls.values = {
            'name': 'Workshop reminder', 'user_id': cls.employee.id, 'assistant_id': cls.assistant.id,
            'caller_id': cls.caller.id, 'scheduled_at': cls.when, 'to_number': '+12025550137',
            'permission_confirmed': True, 'retries': 2, 'retry_seconds': 600,
        }
        cls.event = cls.Events.create(cls.values)
        cls.pending = {
            'assistant_id': cls.assistant.sid, 'scheduled_event_id': 'example-event',
            'telnyx_conversation_channel': 'phone_call', 'telnyx_agent_target': cls.caller.number,
            'telnyx_end_user_target': cls.event.to_number, 'status': 'pending',
            'scheduled_at_fixed_datetime': cls.when.isoformat() + 'Z',
            'call_attempts': [],
        }

    def setUp(self):
        super().setUp()
        binding = patch.object(type(self.env['connect.settings']), '_telnyx_check_binding', return_value=True)
        binding.start()
        self.addCleanup(binding.stop)
        provider = patch.object(Settings, '_telnyx_api_request', return_value=self.pending)
        self.provider = provider.start()
        self.addCleanup(provider.stop)

    def test_submit_once_retry_ledger_and_conversation_match(self):
        self.event.with_user(self.employee).action_submit()
        self.assertEqual(self.event.state, 'pending')
        params = self.provider.call_args.kwargs
        self.assertEqual(params['idempotency_key'], self.event.request_key)
        self.assertEqual(params['payload']['scheduled_at_fixed_datetime'], self.when.isoformat() + 'Z')
        self.assertEqual(params['payload']['retry_interval_secs'], 600)
        self.assertEqual(params['payload']['max_retries_client_errors'], 2)
        with self.assertRaises(UserError):
            self.event.action_submit()
        self.provider.assert_called_once()
        self.assertFalse(self.event.call_ids)
        attempts = [{
            'attempt_number': 1, 'attempted_at': self.when.isoformat() + 'Z',
            'call_status': 'busy', 'telnyx_call_control_id': 'v3:busy-first',
        }]
        self.provider.return_value = dict(self.pending, call_attempts=attempts,
                                          scheduled_at_fixed_datetime=(self.when + timedelta(minutes=10)).isoformat() + 'Z')
        self.event.action_refresh()
        self.assertEqual(self.event.call_ids.status, 'busy')
        self.assertEqual(self.event.next_attempt_at, self.when + timedelta(minutes=10))
        with self.assertRaises(UserError):
            self.event.action_prepare_move()
        attempts.append(dict(attempts[0], attempt_number=2, call_status='completed',
                             telnyx_call_control_id='v3:answered', call_duration=23))
        self.provider.return_value = dict(self.pending, call_attempts=attempts, status='completed',
                                          conversation_id='ai-conversation')
        self.event.action_refresh()
        self.assertEqual(len(self.event.call_ids), 2)
        self.assertEqual(self.event.attempt_count, 2)
        self.assertFalse(self.event.next_attempt_at)
        call = self.env['connect.call']._telnyx_find_ai_call({
            'id': 'ai-conversation', 'metadata': {'call_control_id': 'v3:answered'}})
        self.assertIn(call, self.event.call_ids)
        self.assertEqual(call.duration, 23)
        self.assertEqual(call.company_id, self.env.company)
        self.assertFalse(call.caller_user)
        self.assertEqual(self.env['connect.channel'].search_count([('sid', '=', 'v3:busy-first')]), 1)

    def test_prepare_move_requires_a_new_confirmation(self):
        self.event.action_submit()
        key = self.event.request_key
        self.provider.side_effect = [self.pending, {}]
        with self.assertRaises(UserError):
            self.event.scheduled_at = self.when + timedelta(hours=1)
        owned = self.event.with_user(self.employee)
        owned.action_prepare_move()
        self.assertEqual([req.args[0] for req in self.provider.call_args_list], ['POST', 'GET', 'DELETE'])
        self.assertEqual(owned.state, 'draft')
        self.assertFalse(self.event.event_sid)
        self.assertEqual(self.event.prior_sid, 'example-event')
        self.assertNotEqual(key, self.event.request_key)
        owned.scheduled_at = self.when + timedelta(hours=1)
        self.assertEqual(self.event.scheduled_at, self.when + timedelta(hours=1))

    def test_only_assigned_staff_can_act_without_modifying_destination(self):
        self.assertFalse(self.Events.with_user(self.peer).search([('id', '=', self.event.id)]))
        with self.assertRaises(AccessError):
            self.event.with_user(self.peer).action_submit()
        owned = self.event.with_user(self.employee)
        self.assertFalse(owned.can_configure)
        owned.note = 'Check with customer'
        for vals in [{'to_number': '+12025550119'}, {'permission_confirmed': True},
                     {'user_id': self.peer.id}, {'state': 'completed'}, {'retries': 9}]:
            with self.assertRaises(AccessError):
                owned.write(vals)
        with self.assertRaises(AccessError):
            owned.unlink()
        with self.assertRaises(AccessError):
            self.Events.with_user(self.employee).create(self.values)
        self.provider.assert_not_called()

    def test_sms_has_no_call_retry_fields_or_fake_call(self):
        row = self.Events.create(dict(self.values, channel='sms_chat', retries=0, text='Workshop reminder'))
        self.provider.return_value = dict(self.pending, telnyx_conversation_channel='sms_chat')
        row.action_submit()
        payload = self.provider.call_args.kwargs['payload']
        self.assertNotIn('retry_interval_secs', payload)
        self.assertNotIn('max_retries_client_errors', payload)
        self.assertEqual(payload['text'], 'Workshop reminder')
        self.provider.return_value = dict(self.provider.return_value, status='completed')
        row.action_refresh()
        self.assertEqual(row.state, 'completed')
        self.assertFalse(row.call_ids)

    def test_invalid_inputs_and_approval(self):
        for vals in [{'channel': 'sms_chat', 'text': 'Reminder'}, {'retries': 11},
                     {'retry_seconds': 59}, {'to_number': '12'}]:
            with self.assertRaises(ValidationError):
                self.Events.create(dict(self.values, **vals))
        self.event.permission_confirmed = False
        with self.assertRaises(ValidationError):
            self.event.action_submit()
        self.event.write({'permission_confirmed': True, 'scheduled_at': fields.Datetime.now()})
        with self.assertRaises(ValidationError):
            self.event.action_submit()
        self.provider.assert_not_called()

    def test_uncertain_send_requires_exact_reconciliation(self):
        self.provider.side_effect = ValidationError('Timed out')
        self.event.action_submit()
        self.assertEqual(self.event.state, 'review')
        with self.assertRaises(UserError):
            self.event.action_submit()
        with self.assertRaises(UserError):
            self.event.unlink()
        with self.assertRaises(UserError):
            self.assistant.unlink()
        self.provider.side_effect = None
        self.event.reconcile_sid = 'example-event'
        with self.assertRaises(ValidationError):
            self.event.action_reconcile()
        self.provider.return_value = dict(self.pending, conversation_metadata={'connect_event': self.event.request_key})
        self.event.action_reconcile()
        self.assertEqual(self.event.state, 'pending')

    def test_cancel_checks_dispatch_and_ownership_and_handles_lost_confirmation(self):
        self.event.action_submit()
        self.provider.return_value = dict(self.pending, status='in_progress')
        with self.assertRaises(UserError):
            self.event.action_cancel()
        self.provider.return_value = dict(self.pending, telnyx_end_user_target='+12025550120')
        with self.assertRaises(ValidationError):
            self.event.action_cancel()
        self.assertFalse(any(c.args[0] == 'DELETE' for c in self.provider.call_args_list))
        self.provider.side_effect = [self.pending, ValidationError('Timeout'), None]
        self.event.action_cancel()
        self.assertEqual(self.event.state, 'review')
        self.event.action_reconcile()
        self.assertEqual(self.event.state, 'canceled')

    def test_due_sync_only_reads_and_preserves_attempts_without_an_id(self):
        self.provider.return_value = dict(self.pending, scheduled_at_fixed_datetime='2024-12-04T10:00:00+02:00')
        self.event.action_submit()
        self.provider.reset_mock()
        self.provider.return_value = dict(self.pending, status='failed', call_attempts=[{
            'attempted_at': '2024-12-04T10:00:00+02:00', 'attempt_number': 1, 'call_status': 'no-answer'}])
        self.Events._sync_due()
        self.assertEqual(self.event.state, 'failed')
        self.assertIn('08:00:00  no-answer', self.event.history)
        self.assertFalse(self.event.call_ids)
        self.assertTrue(all(c.args[0] == 'GET' for c in self.provider.call_args_list))

    def test_stop_cancels_only_pending_sms_even_after_start(self):
        from .common import receive_subscription

        self.env['connect.settings'].sudo().set_param('telnyx_messaging_profile_id', 'sms-default')
        vals = dict(self.values, channel='sms_chat', retries=0, text='Workshop reminder')
        row = self.Events.create(vals)
        draft = self.Events.create(vals)
        self.provider.return_value = dict(self.pending, telnyx_conversation_channel='sms_chat')
        row.action_submit()
        self.provider.reset_mock()
        receive_subscription(self.env)
        self.assertTrue(row.sms_revoked)
        self.assertFalse(draft.permission_confirmed)
        self.assertTrue(self.event.permission_confirmed)
        with self.assertRaises(UserError):
            row.action_prepare_move()
        draft.permission_confirmed = True
        with self.assertRaisesRegex(ValidationError, 'opted out'):
            draft.action_submit()
        receive_subscription(self.env, keyword='UNSTOP', sid='sms-resume', time='2026-03-04T10:01:03Z')
        self.provider.assert_not_called()
        self.Events._sync_due()
        self.assertEqual(row.state, 'canceled')
        self.assertEqual([x.args[0] for x in self.provider.call_args_list], ['GET', 'DELETE'])
        self.assertEqual(self.event.state, 'draft')

    def test_revoked_sms_ambiguous_dispatch_requires_review(self):
        from .common import receive_subscription

        self.env['connect.settings'].sudo().set_param('telnyx_messaging_profile_id', 'sms-default')
        row = self.Events.create(dict(self.values, channel='sms_chat', retries=0, text='Workshop reminder'))
        self.provider.return_value = dict(self.pending, telnyx_conversation_channel='sms_chat')
        row.action_submit()
        receive_subscription(self.env)
        self.provider.reset_mock()
        self.provider.return_value = dict(self.provider.return_value, status='in_progress')
        self.Events._sync_due()
        self.assertEqual(row.state, 'review')
        self.assertEqual([x.args[0] for x in self.provider.call_args_list], ['GET'])
