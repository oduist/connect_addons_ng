"""Call control must use a trusted leg, never a caller-supplied SID."""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from uuid import uuid4

from odoo import fields
from odoo.exceptions import AccessError, UserError
from odoo.tests import new_test_user, tagged

from .common import TwilioTestCommon

# A test run on a configured database must not reconcile its existing calls.
ACCOUNT = 'AC' + uuid4().hex
ROOT = 'CA' + uuid4().hex
CHILD = 'CA' + uuid4().hex
DEEP = 'CA' + uuid4().hex


def snapshot(status, sid=ROOT, parent=None, **extra):
    attrs = dict(sid=sid, account_sid=ACCOUNT, parent_call_sid=parent, status=status,
                 _from='+12025550129', to='+12025550128' if parent else 'client:operator',
                 answered_by=None, duration='17' if status == 'completed' else None,
                 start_time=datetime(2026, 8, 1, 10, 0, tzinfo=timezone.utc),
                 direction='outbound-dial' if parent else 'outbound-api')
    return SimpleNamespace(**dict(attrs, **extra))


@tagged('at_install', '-post_install')
class TestVoiceControl(TwilioTestCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.settings = cls.env['connect.settings'].sudo()
        cls.settings.set_param('account_sid', ACCOUNT)
        cls.settings.set_param('fetch_call_prices', False)
        cls.settings = cls.settings.search([], limit=1)
        cls.channels = cls.env['connect.channel'].sudo()
        cls.calls = cls.env['connect.call'].sudo()
        cls.owner = new_test_user(cls.env, login='tw_owner', groups='base.group_user,connect.group_user')
        cls.other = new_test_user(cls.env, login='tw_other', groups='base.group_user,connect.group_user')

    def setUp(self):
        super().setUp()
        self.client = MagicMock()
        self.startPatcher(patch.object(type(self.settings), 'get_client', return_value=self.client))
        self.client.calls.list.return_value = []
        self.remote = self.client.calls.return_value

    def _originate(self):
        return self.channels._twilio_originated(ROOT, {
            'caller': '+12025550129', 'called': '+12025550128', 'to': 'client:operator',
            'caller_user': self.owner.id, 'caller_pbx_user': False, 'partner': False,
            'call_type': 'phone', 'technical_direction': 'outbound-api'})

    def _event(self, status, **changes):
        return self.calls.on_call_status(dict(dict(
            AccountSid=ACCOUNT, CallSid=ROOT, CallStatus=status, Direction='outbound-api',
            Caller='+12025550129', Called='client:operator', To='client:operator'), **changes))

    def _remote_calls(self, *snapshots, broken=()):
        by_sid = {item.sid: item for item in snapshots}

        def call(sid):
            if sid in broken:
                return MagicMock(fetch=MagicMock(side_effect=TimeoutError()))
            return MagicMock(fetch=MagicMock(return_value=by_sid[sid]))
        self.client.calls.side_effect = call

    def _age(self, legs):
        self.env.flush_all()
        self.env.cr.execute('UPDATE connect_channel SET write_date = %s WHERE id IN %s',
                            (fields.Datetime.now() - timedelta(minutes=6), tuple(legs.ids)))

    def test_early_callback_keeps_progress_and_gains_origin_context(self):
        self._event('ringing', SequenceNumber='1')
        leg = self.channels.search([('sid', '=', ROOT)])
        before = leg.call
        self.assertTrue(before)
        self.assertEqual(self._originate(), leg)
        self.assertEqual(self.channels.search([('sid', '=', ROOT)]), leg)
        self.assertEqual(leg.call, before)
        self.assertEqual((leg.status, leg.twilio_sequence), ('ringing', 2))
        self.assertEqual((leg.call.caller_user, leg.call.called), (self.owner, '+12025550128'))
        self.assertEqual(leg.call.with_user(self.owner).twilio_control, 'cancel')

    def test_cancel_before_first_callback_and_replay(self):
        root = self._originate()
        call = root.call.with_user(self.owner)
        self.assertEqual(call.twilio_control, 'cancel')
        root.call.call_sid = CHILD
        self.remote.fetch.return_value = snapshot('queued')
        self.remote.update.return_value = snapshot('canceled')
        call.action_twilio_cancel()
        self.client.calls.assert_called_with(ROOT)
        self.remote.update.assert_called_once_with(status='canceled')
        self.assertEqual(call.status, 'canceled')
        self.assertFalse(call.twilio_control)
        self.assertTrue(root.twilio_registered)
        self.assertFalse(self._event('ringing', SequenceNumber='1'))
        self.assertFalse(self._event('canceled', SequenceNumber='2'))
        self.assertEqual(root.status, 'canceled')
        self.assertEqual(root.called, '+12025550128')

    def test_answered_during_cancel_does_not_hang_up(self):
        root = self._originate()
        call = root.call.with_user(self.owner)
        self.remote.fetch.return_value = snapshot('in-progress')
        self.assertEqual(call.action_twilio_cancel()['tag'], 'display_notification')
        self.remote.update.assert_not_called()
        self.assertEqual(call.twilio_control, 'hangup')
        self.remote.update.return_value = snapshot('completed')
        call.action_twilio_hangup()
        self.remote.update.assert_called_once_with(status='completed')
        self.assertEqual(call.duration, 17)
        self.assertFalse(call.twilio_control)

    def test_error_notification_escapes_callback_text(self):
        root = self._originate()
        root.call.direction = 'outgoing'
        text = 'No International Permission <img src=x> https://console.twilio.com/geo?a=1&b=2'
        with patch.object(type(self.settings), 'connect_notify') as notify:
            self._event('failed', ErrorCode='13227', ErrorMessage=text)
        message = notify.call_args.kwargs['message']
        self.assertNotIn('<img', message)
        self.assertIn('href="https://console.twilio.com/geo?a=1&amp;b=2"', message)

    def test_unrelated_user_and_forged_callback(self):
        root = self._originate()
        with self.assertRaises(AccessError):
            root.call.with_user(self.other).action_twilio_refresh()
        root.call.called_users = self.other
        with self.assertRaises(AccessError):
            root.call.with_user(self.other).action_twilio_cancel()
        for model in (self.calls, self.channels):
            with self.assertRaises(AccessError):
                model.with_user(self.other).on_call_status({'CallSid': ROOT, 'CallStatus': 'completed'})
        self.remote.fetch.assert_not_called()
        self.remote.update.assert_not_called()

    def test_only_connected_recipient_can_end(self):
        root = self._originate()
        self._event('ringing')
        self._event('ringing', CallSid=CHILD, ParentCallSid=ROOT)
        child = root.call.channels - root
        child.called_user = self.other
        root.call.called_users = self.other
        call = root.call.with_user(self.other)
        self.assertFalse(call.twilio_control)
        self._event('in-progress', CallSid=CHILD, ParentCallSid=ROOT)
        self.assertEqual(call.twilio_control, 'hangup')
        # The agent was transferred away while the root remained active.
        self.remote.fetch.side_effect = [snapshot('in-progress'), snapshot('completed', CHILD, ROOT)]
        with self.assertRaises(AccessError):
            call.action_twilio_hangup()
        self.remote.update.assert_not_called()
        self._event('completed', CallSid=CHILD, ParentCallSid=ROOT)
        self.assertFalse(call.twilio_control)

    def test_connected_recipient_can_end_with_remote_confirmation(self):
        root = self._originate()
        self._event('ringing')
        self._event('in-progress', CallSid=CHILD, ParentCallSid=ROOT)
        child = root.call.channels - root
        child.called_user = self.other
        root.call.called_users = self.other
        self.remote.fetch.side_effect = [snapshot('in-progress'), snapshot('in-progress', CHILD, ROOT)]
        self.remote.update.return_value = snapshot('completed')
        root.call.with_user(self.other).action_twilio_hangup()
        self.remote.update.assert_called_once_with(status='completed')
        self.assertEqual(root.status, 'completed')

    def test_unverified_preview_cannot_grant_control(self):
        with self.assertRaises(AccessError):
            self.calls.with_user(self.other).sudo().on_call_status(dict(
                AccountSid=ACCOUNT, CallSid=ROOT, CallStatus='ringing', Direction='inbound'))
        self.settings.twilio_verify_requests = False
        webhook = self.env.ref('connect.user_connect_webhook')
        self.calls.with_user(webhook).sudo().on_call_status(dict(
            AccountSid=ACCOUNT, CallSid=ROOT, CallStatus='ringing', Direction='inbound',
            Caller='+12025550129', Called='+12025550128'))
        root = self.channels.search([('sid', '=', ROOT)])
        self.assertTrue(root.call)
        self.assertFalse(root.twilio_account_sid)
        self.assertFalse(root.call.twilio_control)

    def test_different_account_or_uncertain_write(self):
        root = self._originate()
        self.remote.fetch.return_value = snapshot('ringing', account_sid='ACother')
        with self.assertRaises(UserError):
            root.call.with_user(self.owner).action_twilio_cancel()
        self.remote.update.assert_not_called()
        self.remote.fetch.return_value = snapshot('ringing')
        self.remote.update.side_effect = TimeoutError()
        with self.assertRaises(UserError):
            root.call.with_user(self.owner).action_twilio_cancel()
        self.remote.update.assert_called_once()
        self.assertEqual(root.status, 'queued')

    def test_recover_missing_parent_and_child_by_child_sid(self):
        child = snapshot('completed', CHILD, ROOT, answered_by='human')
        self.remote.fetch.side_effect = [child, snapshot('completed'), snapshot('completed')]
        # The direct fetch may see a child before it appears in the list.
        self.client.calls.list.side_effect = [[], [child]]
        self.settings.twilio_recover_sid = CHILD
        result = self.settings.action_twilio_recover_call()
        call = self.calls.browse(result['res_id'])
        self.assertFalse(self.settings.twilio_recover_sid)
        self.assertEqual(call.twilio_root_sid, ROOT)
        self.assertEqual(call.called, child.to)
        self.assertEqual(call.twilio_answered_by, 'human')
        self.assertEqual(call.twilio_started_at, child.start_time.replace(tzinfo=None))
        self.assertTrue(call.twilio_checked_at)
        self.assertEqual(len(call.channels), 2)
        root = call.channels.filtered(lambda c: c.sid == ROOT)
        self.assertTrue(root.twilio_registered)
        with patch.object(type(self.calls), 'register_call') as register:
            call.action_twilio_refresh()
            self.assertFalse(self._event('completed'))
            register.assert_not_called()
        self.assertEqual(len(self.channels.search([('sid', 'in', [ROOT, CHILD])])), 2)
        self.client.calls.list.assert_called_with(parent_call_sid=ROOT, limit=101)
        self.remote.update.assert_not_called()

    def test_recovery_links_a_child_saved_beside_its_root(self):
        """Concurrent callbacks can store both final legs without a link."""
        root = self._originate()
        child = self.channels.create({
            'sid': CHILD, 'parent_sid': ROOT, 'status': 'completed', 'twilio_account_sid': ACCOUNT,
            'technical_direction': 'outbound-dial', 'called': '+12025550128'})
        root.with_context(tracking_disable=True).status = 'completed'
        self.assertFalse(child.call)
        self.remote.fetch.return_value = snapshot('completed')
        self.client.calls.list.return_value = [snapshot('completed', CHILD, ROOT)]
        root.call.action_twilio_refresh()
        self.assertEqual((child.call, child.parent_channel), (root.call, root))
        self.assertTrue(root.twilio_registered)

    def test_amd_and_child_before_root(self):
        data = dict(AccountSid=ACCOUNT, CallSid=CHILD, AnsweredBy='machine_end_beep',
                    MachineDetectionDuration='2140')
        self.assertFalse(self.channels._twilio_amd(dict(data, AccountSid='ACother')))
        self.assertTrue(self.channels._twilio_amd(data))
        self.assertTrue(self.channels._twilio_amd(dict(data, AnsweredBy='unknown')))
        self.assertFalse(self._event('completed', CallSid=CHILD, ParentCallSid=ROOT,
                                     Called='+12025550128', Direction='outbound-dial'))
        child = self.channels.search([('sid', '=', CHILD)])
        self.assertFalse(child.call)
        self._event('completed', CallDuration='20')
        self.assertTrue(child.parent_channel.twilio_registered)
        self.assertEqual(child.call, child.parent_channel.call)
        self.assertEqual(child.call.twilio_answered_by, 'machine_end_beep')
        self.assertEqual(child.call.twilio_detection_ms, 2140)
        self.assertEqual(child.call.duration, 20)

    def test_reconcile_only_when_enabled(self):
        root = self._originate()
        self.env.flush_all()
        self.env.cr.execute('UPDATE connect_channel SET write_date = %s WHERE id = %s',
                            (fields.Datetime.now() - timedelta(minutes=6), root.id))
        self.settings.twilio_reconcile_calls = False
        self.channels._cron_twilio_reconcile()
        self.remote.fetch.assert_not_called()
        self.settings.twilio_reconcile_calls = True
        self.remote.fetch.return_value = snapshot('busy')
        self.channels._cron_twilio_reconcile()
        self.assertEqual(root.call.status, 'busy')
        self.channels._cron_twilio_reconcile()
        self.remote.fetch.assert_called_once()
        self.remote.update.assert_not_called()

    def test_refresh_adopts_leg_without_account(self):
        root = self._originate()
        # A callback received without request verification carries no account.
        self._event('in-progress', CallSid=CHILD, ParentCallSid=ROOT, AccountSid=None,
                    Called='+12025550128', Direction='outbound-dial')
        child = root.call.channels - root
        self.assertFalse(child.twilio_account_sid)
        self.remote.fetch.return_value = snapshot('completed')
        self.client.calls.list.return_value = [snapshot('completed', CHILD, ROOT)]
        root.call.with_user(self.owner).action_twilio_refresh()
        self.assertEqual(child.twilio_account_sid, ACCOUNT)
        self.assertEqual((child.status, root.call.status), ('completed', 'completed'))
        child.twilio_account_sid = 'ACother'
        with self.assertRaises(UserError):
            root.call.with_user(self.owner).action_twilio_refresh()

    def test_reconcile_reaches_a_transfer_leg(self):
        root = self._originate()
        self._event('in-progress')
        dial = dict(Called='+12025550128', Direction='outbound-dial')
        self._event('in-progress', CallSid=CHILD, ParentCallSid=ROOT, **dial)
        # A blind transfer dials its new leg below the customer leg.
        self._event('in-progress', CallSid=DEEP, ParentCallSid=CHILD, **dial)
        deep = self.channels.search([('sid', '=', DEEP)])
        self.assertEqual(deep.call, root.call)
        child = snapshot('completed', CHILD, ROOT)
        self.client.calls.list.return_value = [child]
        self.settings.twilio_reconcile_calls = True
        self._age(root.call.channels)
        self._remote_calls(snapshot('completed'), child, broken=(DEEP,))
        with self.assertLogs('odoo.addons.connect_twilio.models.voice', 'WARNING'):
            self.channels._cron_twilio_reconcile()
        self.assertEqual((root.status, deep.status), ('completed', 'in-progress'))
        # An unreachable leg leaves the head of the next batch.
        self.assertTrue(deep.twilio_checked_at)
        self.assertFalse(root.twilio_registered)
        self._age(deep)
        self._remote_calls(snapshot('completed'), child, snapshot('completed', DEEP, CHILD))
        self.channels._cron_twilio_reconcile()
        self.assertEqual(deep.status, 'completed')
        self.assertTrue(root.twilio_registered)
        with patch.object(type(self.calls), 'register_call') as register:
            root.call.action_twilio_refresh()
            register.assert_not_called()
        self.remote.update.assert_not_called()
