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
        # A staging company can already have a spending limit and live reservations.
        # Exercise the real aggregate in a separate company without touching either.
        office = cls.env['res.company'].create({'name': 'Scheduled outreach tests'})
        (cls.employee | cls.peer | cls.env.ref('connect.user_connect_webhook')).write({
            'company_ids': [(4, office.id)]})
        cls.env = cls.env(context=dict(cls.env.context, allowed_company_ids=[office.id]))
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

    def submit(self, row):
        # TransactionCase does not commit. Run only this submission's callback explicitly.
        row.action_submit()
        self.assertEqual(row.state, 'review')
        self.provider.assert_not_called()
        row._send_committed(row.sudo().request_key, self.env['connect.settings']._telnyx_installation_key())

    def _budget(self, limit=0.3, voice=0.1, sms=0.02):
        settings = self.env['connect.settings'].sudo().search([], limit=1)
        settings.write({'telnyx_outreach_budget': True, 'telnyx_outreach_limit': limit,
                        'telnyx_outreach_voice': voice, 'telnyx_outreach_sms': sms})
        return settings

    def test_budget_counts_retries_before_post_and_keeps_amounts_private(self):
        settings = self._budget()
        owned = self.event.with_user(self.employee)
        self.assertIn('0.3000 USD planned', self.event.budget_preview)
        self.assertFalse(self.event.budget_blocked)
        self.assertFalse({'budget_amount', 'budget_month', 'budget_preview',
                          'budget_blocked'}.intersection(owned.fields_get()))
        self.assertFalse(settings.with_user(self.employee).get_param('telnyx_outreach_limit'))
        owned.action_submit()
        self.assertEqual(self.event.budget_amount, 0.3)
        self.assertEqual(self.event.budget_month, self.when.date().replace(day=1))
        other = self.Events.create(dict(self.values, retries=0))
        self.assertTrue(other.budget_blocked)
        with self.assertRaisesRegex(UserError, 'company budget') as error:
            other.with_user(self.employee).action_submit()
        self.assertNotIn('0.3', str(error.exception))
        self.assertEqual(other.state, 'draft')
        self.provider.assert_not_called()
        owned._send_committed(self.event.request_key, settings._telnyx_installation_key())
        self.assertEqual(self.event.state, 'pending')
        self.assertEqual(self.provider.call_count, 1)
        self.assertNotIn('budget', str(self.provider.call_args.kwargs['payload']))
        self.provider.return_value = dict(self.pending, status='failed')
        self.event.action_refresh()
        self.assertEqual(self.event.state, 'failed')
        with self.assertRaises(UserError):
            self.event.unlink()
        with self.assertRaises(UserError):
            other.action_submit()

    def test_new_month_has_its_own_budget_and_prior_reservations_keep_their_rates(self):
        settings = self._budget()
        other_company = self.env['res.company'].create({'name': 'Independent service'})
        self.assertFalse(settings.with_company(other_company).telnyx_outreach_budget)
        next_month = (self.when.replace(day=1) + timedelta(days=32)).replace(day=1, hour=0, minute=0, second=0)
        self.event.scheduled_at = next_month - timedelta(minutes=1)
        self.event.action_submit()
        settings.telnyx_outreach_voice = 0.05
        self.assertEqual(self.event.budget_amount, 0.3)
        other = self.Events.create(dict(self.values, scheduled_at=next_month))
        other.action_submit()
        self.assertNotEqual(other.budget_month, self.event.budget_month)
        self.assertEqual(other.budget_amount, 0.15)
        self.assertEqual(other._reserved_usd(other_company, other.budget_month), 0)
        self.provider.assert_not_called()

    def test_budget_recheck_before_dispatch_releases_unsent_reservation(self):
        settings = self._budget()
        self.event.action_submit()
        key = self.event.request_key
        settings.telnyx_outreach_limit = 0.25
        self.event._send_committed(key, settings._telnyx_installation_key())
        self.assertEqual(self.event.state, 'draft')
        self.assertFalse(self.event.permission_confirmed)
        self.assertFalse(self.event.budget_month)
        self.assertEqual(self.event.budget_amount, 0.0)
        self.assertNotEqual(key, self.event.request_key)
        self.provider.assert_not_called()

    def test_budget_sms_exact_decimal_boundary_and_paused_channels(self):
        settings = self._budget(limit=0.3001, sms=0.0001)
        settings.set_param('telnyx_messaging_profile_id', 'sms-default')
        self.event.action_submit()
        values = dict(self.values, channel='sms_chat', retries=0, text='Visit reminder')
        sms = self.Events.create(values)
        sms.action_submit()
        self.assertEqual(sms.budget_amount, 0.0001)
        with self.assertRaises(UserError):
            self.Events.create(values).action_submit()
        settings.write({'telnyx_outreach_limit': 100, 'telnyx_outreach_sms': 0})
        paused = self.Events.create(values)
        self.assertIn('paused', paused.budget_preview)
        self.assertTrue(paused.budget_blocked)
        with self.assertRaises(UserError):
            paused.action_submit()
        settings.telnyx_outreach_limit = 0
        with self.assertRaises(UserError):
            self.Events.create(self.values).action_submit()
        self.provider.assert_not_called()

    def _check_unconfirmed_move(self, result):
        settings = self._budget()
        self.submit(self.event)
        key = self.event.request_key
        self.provider.side_effect = [self.pending, result]
        self.event.action_prepare_move()
        self.assertTrue(self.event.cancel_uncertain)
        self.assertEqual(self.event.state, 'review')
        self.assertEqual(self.event.event_sid, 'example-event')
        self.assertEqual(self.event.request_key, key)
        self.assertEqual(self.event.budget_amount, 0.3)
        with self.assertRaises(UserError):
            self.event.action_submit()
        self.event._send_committed(key, settings._telnyx_installation_key())
        self.assertEqual([c.args[0] for c in self.provider.call_args_list], ['POST', 'GET', 'DELETE'])

    def test_move_with_error_in_successful_response_keeps_reservation(self):
        self._check_unconfirmed_move({'data': {'errors': [{'code': 'rejected'}]}})

    def test_move_rejects_cancellation_of_a_different_event(self):
        self._check_unconfirmed_move({'data': {'scheduled_event_id': 'other-event', 'status': 'canceled'}})

    def test_move_rejects_a_still_pending_event(self):
        self._check_unconfirmed_move(self.pending)

    def test_unattempted_move_releases_budget_but_lost_cancellation_does_not(self):
        self._budget()
        self.submit(self.event)
        self.provider.side_effect = [self.pending, {}]
        self.event.with_user(self.employee).action_prepare_move()
        self.assertFalse(self.event.budget_month)
        self.assertEqual(self.event.budget_amount, 0)
        self.provider.reset_mock(side_effect=True)
        self.provider.return_value = dict(self.pending, scheduled_event_id='replacement')
        self.submit(self.event)
        self.provider.side_effect = [self.provider.return_value, UserError('Lost cancellation')]
        self.event.action_cancel()
        self.assertEqual(self.event.state, 'review')
        self.assertEqual(self.event.budget_amount, 0.3)
        with self.assertRaises(UserError):
            self.Events.create(self.values).action_submit()

    def test_budget_cannot_be_forged_and_legacy_events_are_unpriced(self):
        unpriced = self.Events.with_context(default_budget_amount=4, default_budget_month='2029-01-01').create(self.values)
        self.assertFalse(unpriced.budget_month)
        self.assertEqual(unpriced.budget_amount, 0)
        with self.assertRaises(AccessError):
            self.Events.create(dict(self.values, budget_amount=5))
        with self.assertRaises(AccessError):
            unpriced.write({'budget_amount': 5})
        self.submit(unpriced)
        self.assertFalse(unpriced.budget_month)
        self._budget()
        self.event.action_submit()
        self.assertEqual(self.event.budget_amount, 0.3)
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            self._budget(voice=-1)

    def test_different_retry_policy_preserves_cancellation_without_repricing(self):
        self._budget()
        self.provider.return_value = dict(self.pending, max_retries_client_errors=5, retry_interval_secs=600)
        self.submit(self.event)
        owned = self.event.with_user(self.employee)
        self.assertTrue(owned.retry_conflict)
        self.assertEqual(owned.retries, 2)
        self.assertEqual(self.event.event_sid, 'example-event')
        with self.assertRaises(AccessError):
            self.event.write({'retry_conflict': False})
        self.provider.return_value = self.pending
        owned.action_refresh()
        self.assertTrue(owned.retry_conflict)
        with self.assertRaisesRegex(UserError, 'different retry policy'):
            owned.action_prepare_move()
        self.provider.side_effect = [self.pending, {}]
        owned.action_cancel()
        self.assertEqual(self.event.state, 'canceled')
        self.assertEqual(self.event.budget_amount, 0.3)
        self.assertEqual([r.args[0] for r in self.provider.call_args_list],
                         ['POST', 'GET', 'GET', 'GET', 'DELETE'])

    def test_retry_interval_checked_only_for_enabled_retries(self):
        self.provider.return_value = dict(self.pending, max_retries_client_errors=2, retry_interval_secs=600)
        self.submit(self.event)
        self.assertFalse(self.event.retry_conflict)
        self.provider.return_value = dict(self.pending, retry_interval_secs=60)
        self.event.action_refresh()
        self.assertTrue(self.event.retry_conflict)
        once = self.Events.with_context(default_retry_conflict=True).create(dict(self.values, retries=0))
        self.assertFalse(once.retry_conflict)
        self.assertFalse(once._retry_conflict({'retry_interval_secs': 0, 'max_retries_client_errors': 0}))
        self.assertTrue(once._retry_conflict({'max_retries_client_errors': False}))

    def test_excess_attempts_cannot_import_calls_or_redirect_cancellation(self):
        self._budget()
        self.submit(self.event)
        excess = dict(self.pending, max_retries_client_errors=8, call_attempts=[
            dict(attempt_number=n, attempted_at=self.when.isoformat() + 'Z', call_status='busy',
                 telnyx_call_control_id='v3:extra-%d' % n) for n in range(1, 5)])
        self.provider.return_value = excess
        self.event.action_refresh()
        self.assertTrue(self.event.retry_conflict)
        self.assertFalse(self.event.call_ids)
        self.assertFalse(self.event.attempt_receipts)
        self.provider.return_value = dict(excess, scheduled_event_id='another-event')
        with self.assertRaises(ValidationError):
            self.event.action_cancel()
        self.assertNotIn('DELETE', [r.args[0] for r in self.provider.call_args_list])
        self.provider.side_effect = [excess, {}]
        self.event.action_cancel()
        self.assertEqual(self.provider.call_args.args[0], 'DELETE')
        self.assertEqual(self.event.state, 'canceled')
        self.assertEqual(self.event.budget_amount, 0.3)
        self.assertFalse(self.event.call_ids)

    def test_submit_once_retry_ledger_and_conversation_match(self):
        self.when = self.when.replace(hour=23, minute=55, second=0)
        self.event.scheduled_at = self.when
        self.pending = dict(self.pending, scheduled_at_fixed_datetime=self.when.isoformat() + 'Z')
        self.provider.return_value = self.pending
        self.submit(self.event.with_user(self.employee))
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
        self.assertEqual(self.event.call_ids.started_at, self.when)
        self.assertEqual(self.event.next_attempt_at, self.when + timedelta(minutes=10))
        with self.assertRaises(UserError):
            self.event.action_prepare_move()
        attempts.append(dict(attempts[0], attempt_number=2, call_status='completed',
                             attempted_at=(self.when + timedelta(minutes=10)).isoformat() + 'Z',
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
        self.assertEqual(call.scheduled_datetime, self.when)
        self.assertEqual(call.telnyx_attempt_at, self.when + timedelta(minutes=10))
        self.assertEqual(call.started_at, call.telnyx_attempt_at)
        self.assertIn(fields.Datetime.to_string(call.telnyx_attempt_at), call.with_context(tz='UTC').name)
        self.assertEqual(call.company_id, self.env.company)
        self.assertFalse(call.caller_user)
        self.assertEqual(self.env['connect.channel'].search_count([('sid', '=', 'v3:busy-first')]), 1)

    def test_submission_and_move_reject_single_errors(self):
        responses = [{'data': self.pending, 'error': 'refused'}, {'data': dict(self.pending, error='refused')}]
        for result in responses:
            self.provider.return_value = result
            row = self.Events.create(self.values)
            self.submit(row)
            self.assertEqual(row.state, 'review')
            self.assertFalse(row.event_sid)
            self.provider.reset_mock()
        self.provider.return_value = self.pending
        self.submit(self.event)
        for result in responses:
            self.provider.return_value = result
            with self.assertRaises(UserError):
                self.event.action_prepare_move()
            self.assertEqual(self.event.state, 'pending')
        self.assertEqual([req.args[0] for req in self.provider.call_args_list], ['POST', 'GET', 'GET'])

    def test_move_does_not_cancel_an_event_rescheduled_elsewhere(self):
        self.submit(self.event)
        changed = (self.when + timedelta(hours=1)).isoformat() + 'Z'
        self.provider.return_value = dict(self.pending, scheduled_at_fixed_datetime=changed)
        with self.assertRaises(UserError):
            self.event.action_prepare_move()
        self.assertEqual([req.args[0] for req in self.provider.call_args_list], ['POST', 'GET'])
        self.assertEqual(self.event.state, 'pending')
        self.assertEqual(self.event.event_sid, 'example-event')

    def test_prepare_move_requires_a_new_confirmation(self):
        self.submit(self.event)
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
        self.env['connect.settings'].sudo().set_param('telnyx_messaging_profile_id', 'sms-default')
        row = self.Events.create(dict(self.values, channel='sms_chat', retries=0, text='Workshop reminder'))
        self.provider.return_value = dict(self.pending, telnyx_conversation_channel='sms_chat')
        self.submit(row)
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
        self.submit(self.event)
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
        self.submit(self.event)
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
        self.submit(self.event)
        self.provider.reset_mock()
        self.provider.return_value = dict(self.pending, status='failed', call_attempts=[{
            'attempted_at': '2024-12-04T10:00:00+02:00', 'attempt_number': 1, 'call_status': 'no-answer'}])
        with patch.object(fields.Datetime, 'now', return_value=self.when + timedelta(minutes=5)):
            self.Events._sync_due()
        self.assertEqual(self.event.state, 'failed')
        self.assertIn('08:00:00  no-answer', self.event.history)
        self.assertFalse(self.event.call_ids)
        self.assertTrue(all(c.args[0] == 'GET' for c in self.provider.call_args_list))

    def test_failed_conversation_poll_preserves_due_event_refresh(self):
        self.submit(self.event)
        self.provider.side_effect = [dict(self.pending, status='failed'), ValidationError('Unavailable')]
        with patch.object(fields.Datetime, 'now', return_value=self.when + timedelta(minutes=5)), \
                patch.object(type(self.env['connect.settings']), '_telnyx_binding_state', return_value='ready'):
            self.assertFalse(self.env['connect.call'].telnyx_sync_ai_conversations_batch())
        self.assertEqual(self.event.state, 'failed')
        self.assertEqual(self.provider.call_args.args[1], 'ai/conversations')

    def test_partial_conversation_and_message_lists_are_rejected(self):
        calls = self.env['connect.call']
        self.provider.return_value = {'data': [{'id': 'partial'}], 'errors': ['pending']}
        with patch.object(type(self.env['connect.settings']), '_telnyx_binding_state', return_value='ready'), \
                patch.object(type(self.Events), '_sync_due'), \
                patch.object(type(calls), '_telnyx_sync_ai_conversation') as sync:
            self.assertFalse(calls.telnyx_sync_ai_conversations_batch())
            sync.assert_not_called()
        self.provider.return_value = {'data': [{'role': 'user', 'content': 'Partial'}], 'errors': ['pending']}
        self.assertIsNone(calls._telnyx_ai_messages('partial'))

    def test_malformed_conversation_does_not_skip_later_rows(self):
        calls = self.env['connect.call']
        self.provider.return_value = {'data': [None, {'id': 'valid'}]}
        with patch.object(type(self.env['connect.settings']), '_telnyx_binding_state', return_value='ready'), \
                patch.object(type(self.Events), '_sync_due'), \
                patch.object(type(calls), '_telnyx_sync_ai_conversation', return_value=False) as sync:
            self.assertTrue(calls.telnyx_sync_ai_conversations_batch())
            sync.assert_called_once_with({'id': 'valid'})

    def _check_assistant_stop(self, mms_phone, whatsapp_phone=None):
        settings = self.env['connect.settings'].sudo()
        settings.set_param('telnyx_messaging_profile_id', 'sms-default')
        # Schedule one message before moving the number to the assistant profile.
        vals = dict(self.values, channel='sms_chat', retries=0, text='Workshop reminder')
        legacy = self.Events.create(vals)
        self.provider.return_value = dict(self.pending, telnyx_conversation_channel='sms_chat',
                                          scheduled_event_id='old-default')
        self.submit(legacy)
        self.assertEqual(legacy.sms_profile_sid, 'sms-default')
        self.provider.reset_mock()
        mms = self.env['connect.telnyx.number'].with_context(no_telnyx_create=True).create({
            'phone_number': mms_phone, 'routing_company_id': self.env.company.id, 'sid': 'mms-assistant'})
        wa = self.env['connect.telnyx.whatsapp_sender'].create({
            'number': whatsapp_phone or self.caller.number, 'phone_number_id': 'wa29', 'waba_id': 'business29'})
        profile = self.env['connect.telnyx.ai.messaging'].create({
            'name': 'Service', 'profile_sid': 'service-profile', 'whatsapp_id': wa.id,
            'assistant_id': self.assistant.id, 'mms_number_id': mms.id, 'vision_confirmed': True,
            'company_id': self.env.company.id})
        profile._remember({'connected': True, 'name': 'Service', 'version': 'test', 'rcs': False,
                           'numbers': [mms_phone, wa.number], 'default': profile.profile_sid,
                           'template': False})
        row = self.Events.create(vals)
        self.provider.return_value = dict(self.pending, telnyx_conversation_channel='sms_chat')
        self.submit(row)
        self.assertEqual(row.sms_profile_sid, profile.profile_sid)
        self.provider.reset_mock()
        self.provider.return_value = {
            'data': [{'from': mms_phone, 'to': row.to_number, 'messaging_profile_id': profile.profile_sid,
                      'created_at': '2026-03-10T12:15:00Z'}],
            'meta': {'page_size': 250, 'page_number': 1, 'total_pages': 1, 'total_results': 1}}
        self.env['connect.telnyx.sms.consent']._import_profile_blocks(settings, {'id': profile.profile_sid})
        self.assertTrue(row.sms_revoked)
        self.assertTrue(legacy.sms_revoked)
        self.assertFalse(legacy.permission_confirmed)
        self.assertFalse(row.permission_confirmed)
        with self.assertRaisesRegex(ValidationError, 'opted out'):
            self.Events.create(vals).action_submit()
        self.assertEqual([req.args[0] for req in self.provider.call_args_list], ['GET'])

    def test_assistant_stop_covers_both_numbers(self):
        self._check_assistant_stop('+12025550146')

    def test_assistant_stop_covers_legacy_mms_sender(self):
        self._check_assistant_stop(self.caller.number, whatsapp_phone='+12025550146')

    def test_disconnecting_assistant_preserves_existing_and_new_opt_outs(self):
        from .common import receive_subscription

        self.env['connect.settings'].sudo().set_param('telnyx_messaging_profile_id', 'sms-default')
        wa = self.env['connect.telnyx.whatsapp_sender'].create({
            'number': self.caller.number, 'phone_number_id': 'wa29', 'waba_id': 'business29'})
        profile = self.env['connect.telnyx.ai.messaging'].create({
            'name': 'Service', 'profile_sid': 'service-profile', 'whatsapp_id': wa.id,
            'assistant_id': self.assistant.id, 'company_id': self.env.company.id})
        profile._remember({'connected': True, 'name': 'Service', 'version': 'test', 'rcs': False,
                           'numbers': [wa.number], 'default': profile.profile_sid, 'template': False})
        receive_subscription(self.env, profile=profile.profile_sid)
        self.provider.side_effect = [
            {'id': profile.profile_sid, 'ai_assistant_id': self.assistant.sid}, {},
            {'id': profile.profile_sid, 'ai_assistant_id': None}]
        profile.action_disconnect()
        self.provider.reset_mock(side_effect=True)
        receive_subscription(self.env, profile=profile.profile_sid, recipient='+12025550138', sid='new-stop')
        vals = dict(self.values, channel='sms_chat', retries=0, text='Workshop reminder')
        for recipient in (self.event.to_number, '+12025550138'):
            with self.assertRaisesRegex(ValidationError, 'opted out'):
                self.Events.create(dict(vals, to_number=recipient)).action_submit()
        receive_subscription(self.env, profile=profile.profile_sid, keyword='START', sid='new-start',
                             time='2026-03-04T10:01:03Z')
        row = self.Events.create(vals)
        row.action_submit()
        self.assertEqual(row.sms_profile_sid, profile.profile_sid)
        self.provider.assert_not_called()

    def test_assistant_stop_on_shared_whatsapp_mms_number(self):
        self._check_assistant_stop(self.caller.number)

    def test_opt_out_list_marks_existing_sms_for_normal_cancellation(self):
        settings = self.env['connect.settings'].sudo()
        settings.set_param('telnyx_messaging_profile_id', 'sms-default')
        row = self.Events.create(dict(self.values, channel='sms_chat', retries=0, text='Workshop reminder'))
        self.provider.return_value = dict(self.pending, telnyx_conversation_channel='sms_chat')
        self.submit(row)
        self.provider.reset_mock()
        self.provider.return_value = {
            'data': [{'from': self.caller.number, 'to': row.to_number, 'messaging_profile_id': 'sms-default',
                      'created_at': '2026-03-10T12:15:00Z'}],
            'meta': {'page_size': 250, 'page_number': 1, 'total_pages': 1, 'total_results': 1}}
        self.env['connect.telnyx.sms.consent']._import_profile_blocks(settings, {'id': 'sms-default'})
        self.assertTrue(row.sms_revoked)
        self.assertFalse(row.permission_confirmed)
        self.assertTrue(self.event.permission_confirmed)
        self.assertEqual([x.args[0] for x in self.provider.call_args_list], ['GET'])

    def test_out_of_order_stop_only_cancels_earlier_permission(self):
        from .common import receive_subscription

        self.env['connect.settings'].sudo().set_param('telnyx_messaging_profile_id', 'sms-default')
        vals = dict(self.values, channel='sms_chat', retries=0, text='Workshop reminder')
        row, draft, renewed = self.Events.create([vals, vals, vals])
        self.provider.return_value = dict(self.pending, telnyx_conversation_channel='sms_chat')
        self.submit(row)
        self.provider.reset_mock()
        stop = fields.Datetime.now() + timedelta(seconds=2)
        with patch.object(fields.Datetime, 'now', return_value=stop + timedelta(seconds=10)):
            receive_subscription(self.env, keyword='START', sid='new-start',
                                 time=(stop + timedelta(seconds=3)).isoformat() + 'Z')
            renewed.permission_confirmed = True
            receive_subscription(self.env, time=stop.isoformat() + 'Z')
        self.assertFalse(draft.permission_confirmed)
        self.assertTrue(renewed.permission_confirmed)
        self.assertTrue(row.sms_revoked)
        self.provider.side_effect = [self.provider.return_value, {}]
        self.Events._sync_due()
        self.assertEqual(row.state, 'canceled')

    def test_stop_cancels_only_pending_sms_even_after_start(self):
        from .common import receive_subscription

        self.env['connect.settings'].sudo().set_param('telnyx_messaging_profile_id', 'sms-default')
        vals = dict(self.values, channel='sms_chat', retries=0, text='Workshop reminder')
        row = self.Events.create(vals)
        draft = self.Events.create(vals)
        self.provider.return_value = dict(self.pending, telnyx_conversation_channel='sms_chat')
        self.submit(row)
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
        self.provider.side_effect = [self.provider.return_value, {}]
        self.Events._sync_due()
        self.assertEqual(row.state, 'canceled')
        self.assertEqual([x.args[0] for x in self.provider.call_args_list], ['GET', 'DELETE'])
        self.assertEqual(self.event.state, 'draft')

    def test_revoked_sms_retries_cancellation_after_failed_read(self):
        from .common import receive_subscription

        self.env['connect.settings'].sudo().set_param('telnyx_messaging_profile_id', 'sms-default')
        row = self.Events.create(dict(self.values, channel='sms_chat', retries=0, text='Workshop reminder'))
        remote = dict(self.pending, telnyx_conversation_channel='sms_chat')
        self.provider.return_value = remote
        self.submit(row)
        receive_subscription(self.env)
        self.provider.reset_mock()
        self.provider.side_effect = ValidationError('Telnyx API returned HTTP 503')
        self.Events._sync_due()
        self.assertEqual(row.state, 'pending')
        self.assertEqual([x.args[0] for x in self.provider.call_args_list], ['GET'])
        self.provider.side_effect = [remote, {}]
        self.Events._sync_due()
        self.assertEqual(row.state, 'canceled')

    def test_revoked_sms_with_another_identity_requires_review(self):
        from .common import receive_subscription

        self.env['connect.settings'].sudo().set_param('telnyx_messaging_profile_id', 'sms-default')
        row = self.Events.create(dict(self.values, channel='sms_chat', retries=0, text='Workshop reminder'))
        self.provider.return_value = dict(self.pending, telnyx_conversation_channel='sms_chat')
        self.submit(row)
        receive_subscription(self.env)
        self.provider.reset_mock()
        self.provider.return_value = dict(self.provider.return_value, telnyx_end_user_target='+12025550199')
        self.Events._sync_due()
        self.assertEqual(row.state, 'review')
        self.assertEqual([x.args[0] for x in self.provider.call_args_list], ['GET'])

    def test_revoked_sms_ambiguous_dispatch_requires_review(self):
        from .common import receive_subscription

        self.env['connect.settings'].sudo().set_param('telnyx_messaging_profile_id', 'sms-default')
        row = self.Events.create(dict(self.values, channel='sms_chat', retries=0, text='Workshop reminder'))
        self.provider.return_value = dict(self.pending, telnyx_conversation_channel='sms_chat')
        self.submit(row)
        receive_subscription(self.env)
        self.provider.reset_mock()
        self.provider.return_value = dict(self.provider.return_value, status='in_progress')
        self.Events._sync_due()
        self.assertEqual(row.state, 'review')
        self.assertEqual([x.args[0] for x in self.provider.call_args_list], ['GET'])

    def test_employee_assistant_cannot_start_or_schedule_outbound_calls(self):
        staff = self.Assistant.create({
            'name': 'Internal voice', 'sid': 'private-staff', 'receptionist_mode': 'employee',
            'transfer_enabled': False, 'employee_company_id': self.event.company_id.id,
            'employee_profile': '4945ff81-d9f1-44ed-a20d-ecaf7e743a3a'})
        wizard = self.env['connect.telnyx.ai_call_wizard'].create({
            'assistant': staff.id, 'caller_id': self.caller.id, 'to_number': self.event.to_number})
        with self.assertRaises(UserError):
            wizard.action_call()
        self._budget()
        self.event.write({'assistant_id': staff.id, 'permission_confirmed': True})
        with self.assertRaises(UserError):
            self.event.action_submit()
        self.assertEqual(self.event.state, 'draft')
        self.assertFalse(self.event.budget_amount)
        self.provider.assert_not_called()

    def test_archived_number_releases_reservation_even_with_active_caller_id(self):
        settings = self._budget()
        number = self.env['connect.telnyx.number'].with_context(no_telnyx_create=True).create({
            'phone_number': self.caller.number, 'sid': 'scheduled-line',
            'routing_company_id': self.event.company_id.id})
        self.event.action_submit()
        self.assertGreater(self.event.budget_amount, 0)
        number.active = False
        self.assertTrue(self.caller.active)
        self.event._send_committed(self.event.request_key, settings._telnyx_installation_key())
        self.assertEqual(self.event.state, 'draft')
        self.assertFalse(self.event.permission_confirmed or self.event.budget_amount)
        self.event.permission_confirmed = True
        with self.assertRaises(UserError):
            self.event.action_submit()
        self.provider.assert_not_called()

    def test_scheduling_uses_the_one_current_number_after_repurchase(self):
        self.env['connect.settings'].sudo().set_param('telnyx_messaging_profile_id', 'sms-default')
        numbers = self.env['connect.telnyx.number'].with_context(no_telnyx_create=True)
        values = {'phone_number': self.caller.number, 'routing_company_id': self.event.company_id.id}
        numbers.create(dict(values, sid='retired', active=False))
        numbers.create(dict(values, sid='replacement'))
        sms = self.Events.create(dict(self.values, channel='sms_chat', retries=0, text='Visit reminder'))
        for event in (self.event, sms):
            event.action_submit()
            self.assertEqual(event.sender, self.caller.number)
            self.assertEqual(event.state, 'review')
        # Simulate a legacy conflict that predates the active route constraint.
        with patch('odoo.addons.connect.compat.search_count', return_value=0):
            numbers.create(dict(values, sid='ambiguous'))
        with self.assertRaises(UserError):
            self.Events.create(self.values).action_submit()
        self.provider.assert_not_called()

    def test_assistant_messaging_company_must_match_before_reserving_budget(self):
        self._budget()
        other = self.env['res.company'].create({'name': 'Another messaging company'})
        sender = self.env['connect.telnyx.whatsapp_sender'].create({
            'number': '+12025550146', 'phone_number_id': 'wa46', 'waba_id': 'business46'})
        profile = self.env['connect.telnyx.ai.messaging'].create({
            'name': 'Service', 'profile_sid': 'service-profile', 'whatsapp_id': sender.id,
            'assistant_id': self.assistant.id, 'company_id': other.id})
        with self.assertRaises(UserError):
            self.event.with_user(self.employee).action_submit()
        self.assertEqual(self.event.state, 'draft')
        self.assertFalse(self.event.budget_amount)
        self.provider.assert_not_called()
        profile.company_id = self.event.company_id
        self.submit(self.event.with_user(self.employee))
        self.assertEqual(self.event.state, 'pending')
        self.provider.assert_called_once()

    def test_archived_sender_blocks_dispatch_and_resubmission_only(self):
        self.submit(self.event)
        draft = self.Events.create(self.values)
        draft.action_submit()
        self.provider.reset_mock()
        self.caller._remove_missing()
        self.assertFalse(self.caller.active)
        draft._send_committed(draft.request_key, self.env['connect.settings']._telnyx_installation_key())
        self.assertEqual(draft.state, 'draft')
        self.assertFalse(draft.permission_confirmed)
        draft.permission_confirmed = True
        with self.assertRaisesRegex(ValidationError, 'active outgoing number'):
            draft.action_submit()
        self.provider.assert_not_called()
        self.event.action_refresh()
        self.provider.side_effect = [self.pending, {}]
        self.event.action_cancel()
        self.assertEqual(self.event.state, 'canceled')
        self.assertEqual([req.args[0] for req in self.provider.call_args_list], ['GET', 'GET', 'DELETE'])

    def test_callback_rechecks_identity_and_consent_after_commit(self):
        from .common import receive_subscription

        settings = self.env['connect.settings'].sudo()
        settings.set_param('telnyx_messaging_profile_id', 'sms-default')
        row = self.Events.create(dict(self.values, channel='sms_chat', retries=0, text='Workshop reminder'))
        row.action_submit()
        key, installation = row.request_key, settings._telnyx_installation_key()
        row._send_committed(key, 'another-installation')
        row._send_committed('another-event', installation)
        self.assertEqual(row.state, 'review')
        receive_subscription(self.env)
        row._send_committed(key, installation)
        self.assertEqual(row.state, 'draft')
        self.assertFalse(row.permission_confirmed)
        self.assertNotEqual(row.request_key, key)
        self.provider.assert_not_called()

    def test_mismatched_submission_time_is_never_silently_accepted(self):
        self.provider.return_value = dict(self.pending, scheduled_at_fixed_datetime='2024-12-04T10:00:00Z')
        self.submit(self.event)
        self.assertEqual(self.event.state, 'review')
        self.assertFalse(self.event.event_sid)
        self.provider.assert_called_once()

    def test_recover_by_key_pages_then_verifies_exact_event(self):
        self.provider.side_effect = ValidationError('Timed out')
        self.submit(self.event)
        self.provider.reset_mock()
        row = dict(self.pending, conversation_metadata={'connect_event': self.event.request_key})
        wrong = dict(row, scheduled_event_id='unrelated', conversation_metadata={'connect_event': 'different'})
        self.provider.side_effect = [
            {'data': [wrong], 'meta': {'total_pages': 2, 'page_number': 1}},
            {'data': [row], 'meta': {'total_pages': 2, 'page_number': 2}},
            {'data': row},
        ]
        self.event.action_reconcile()
        self.assertEqual(self.event.state, 'pending')
        self.assertEqual(self.event.event_sid, 'example-event')
        self.assertEqual([x.args[0] for x in self.provider.call_args_list], ['GET'] * 3)
        self.assertTrue(self.provider.call_args.args[1].endswith('/example-event'))

    def test_no_guessing_from_duplicate_keys_incomplete_pages_or_reused_ids(self):
        self.event.action_submit()
        row = dict(self.pending, conversation_metadata={'connect_event': self.event.request_key})
        self.provider.side_effect = [
            {'data': [row, dict(row, scheduled_event_id='duplicate')], 'meta': {'total_pages': 1}},
            {'data': [row], 'meta': {'total_pages': 6}},
            {'data': [self.pending], 'meta': {'total_pages': 1}},
            {'data': [row], 'meta': {'total_pages': 1}},
            dict(row, telnyx_end_user_target='+12025550180'),
        ]
        with self.assertRaises(AccessError):
            self.event.with_user(self.employee).action_reconcile()
        for _ in range(4):
            with self.assertRaises(UserError):
                self.event.action_reconcile()
        self.assertTrue(all(x.args[0] == 'GET' for x in self.provider.call_args_list))
        self.assertEqual(self.event.state, 'review')
        self.assertFalse(self.event.event_sid)

    def test_late_call_id_duration_and_conversation_are_merged_once(self):
        self.env['connect.settings'].sudo().set_param('telnyx_fetch_call_prices', True)
        self.submit(self.event)
        attempt = {'attempt_number': 1, 'attempted_at': self.when.isoformat() + 'Z', 'call_status': 'completed'}
        self.provider.return_value = dict(self.pending, status='completed', call_attempts=[attempt])
        self.event.action_refresh()
        self.assertFalse(self.event.call_ids)
        attempt.update(telnyx_call_control_id='v3:late')
        owned = self.event.with_user(self.employee)
        owned.action_refresh()
        call = self.event.call_ids
        self.assertTrue(call)
        self.assertFalse(call.telnyx_ai_conversation_id)
        self.assertEqual(call.telnyx_call_sid, 'v3:late')
        self.assertTrue(call.channels.telnyx_fee_next)
        # Refreshing the attempt must not restart completed charge collection.
        call.channels.write({
            'telnyx_fee_complete': True, 'telnyx_fee_next': False,
            'telnyx_fee_items': [{'product': 'sip-trunking', 'id': 'late-detail',
                                  'amount': '0.012', 'currency': 'USD'}],
        })
        call._roll_up_price()
        # Older imports used the sync time in the shared call history.
        created = call.create_date
        call.sudo().started_at = created
        attempt.update(call_duration=31)
        self.provider.return_value.update(conversation_id='conversation-late')
        owned.action_refresh()
        owned.action_refresh()
        self.assertEqual(self.event.call_ids, call)
        self.assertEqual(call.started_at, self.when)
        self.assertEqual(call.create_date, created)
        self.assertEqual(call.duration, 31)
        self.assertEqual(call.channels.duration, 31)
        self.assertTrue(call.channels.telnyx_fee_complete)
        self.assertFalse(call.channels.telnyx_fee_next)
        self.assertTrue(call.telnyx_is_price_fetched)
        self.assertEqual(call.telnyx_price, 0.012)
        self.assertEqual(call.telnyx_ai_conversation_id, 'conversation-late')
        self.assertEqual(self.event.attempt_count, 1)
        self.assertNotIn('v3:late', owned.history)
        with self.assertRaises(AccessError):
            owned.read(['attempt_receipts'])
        self.provider.return_value.update(conversation_id='different')
        with self.assertRaises(ValidationError):
            self.event.action_refresh()
        self.assertEqual(call.telnyx_ai_conversation_id, 'conversation-late')

    def test_conflicting_attempt_receipts_do_not_create_more_calls(self):
        self.submit(self.event)
        attempt = {'attempt_number': 1, 'attempted_at': self.when.isoformat() + 'Z',
                   'call_status': 'busy', 'telnyx_call_control_id': 'v3:first'}
        self.provider.return_value = dict(self.pending, call_attempts=[attempt])
        self.event.action_refresh()
        original = self.event.call_ids
        for items in (
                [dict(attempt, telnyx_call_control_id='v3:changed')],
                [dict(attempt, call_status='completed')],
                [attempt, dict(attempt, attempt_number=2)],
                [attempt, dict(attempt, attempt_number=4, telnyx_call_control_id='v3:forged')],
                [dict(attempt, call_duration=False)], [dict(attempt, attempted_at='2031-02-20T12:15:00Z')],
                [dict(attempt, attempt_number=n, telnyx_call_control_id='v3:%d' % n) for n in range(1, 5)]):
            self.provider.return_value.update(call_attempts=items)
            with self.assertRaises(ValidationError):
                self.event.action_refresh()
        self.assertEqual(self.event.call_ids, original)
        self.assertEqual(original.status, 'busy')

    def test_same_assistant_and_numbers_do_not_authorize_another_schedule(self):
        self.submit(self.event)
        attempt = {'attempt_number': 1, 'attempted_at': self.when.isoformat() + 'Z',
                   'call_status': 'completed', 'telnyx_call_control_id': 'v3:shared'}
        self.provider.return_value = dict(self.pending, call_attempts=[attempt], status='completed')
        self.event.action_refresh()
        self.provider.reset_mock()
        self.provider.return_value = dict(self.pending, scheduled_event_id='second-event')
        second = self.Events.create(self.values)
        self.submit(second)
        self.provider.return_value.update(call_attempts=[attempt], status='completed', conversation_id='mismatch')
        with self.assertRaises(ValidationError):
            second.action_refresh()
        self.assertFalse(second.call_ids)
        self.assertFalse(self.event.call_ids.telnyx_ai_conversation_id)

    def test_protected_assistant_at_dispatch_stays_private_after_policy_changes(self):
        self.assistant.write({
            'recording_redaction': 'pii', 'record_calls': True,
            'dialogue_policy': 'clear', 'delegation_policy': 'disabled',
            'language_mode': 'fixed', 'transcription_language': 'en',
            'default_lang': self.env['res.lang'].search([('code', '=', 'en_US')], limit=1).id,
        })
        self.submit(self.event)
        self.assistant.write({'recording_redaction': 'off'})
        attempt = {'attempt_number': 1, 'attempted_at': self.when.isoformat() + 'Z',
                   'call_status': 'completed', 'telnyx_call_control_id': 'v3:sensitive'}
        self.provider.return_value = dict(self.pending, call_attempts=[attempt], status='completed')
        self.event.action_refresh()
        self.assertEqual(self.event.call_ids._redaction_scope(), 'pii')
