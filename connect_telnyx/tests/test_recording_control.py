from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from odoo.exceptions import UserError, ValidationError
from odoo.tests import tagged

from ..models.queue_agent import SIGNED_DOMAIN
from .common import TelnyxTestCommon


@tagged('post_install', '-at_install')
class TestTelnyxRecordingControl(TelnyxTestCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.settings = cls.env['connect.settings'].sudo()
        cls.settings.set_param('telnyx_recording_policy', 'user')
        cls.settings.set_param('telnyx_account_sid', 'account')
        cls.settings.set_param('telnyx_verify_requests', True)
        cls.settings.set_param('transcript_calls', False)
        cls.actor = cls._create_web_phone_user('capture_operator')
        cls.other = cls._create_web_phone_user('capture_other')
        cls.call = cls.env['connect.call'].create({
            'caller': '+12025550129', 'called': '+12025550130',
            'status': 'in-progress', 'direction': 'incoming', 'telnyx_logged': True,
            'called_users': [(4, cls.actor.user.id), (4, cls.other.user.id)],
        })
        cls.channels = cls.env['connect.channel']
        cls.parent = cls.channels.create({
            'sid': 'v3:source', 'call': cls.call.id, 'technical_direction': 'inbound',
            'caller': cls.call.caller, 'called': cls.call.called, 'status': 'in-progress',
            'telnyx_capture_policy': 'user', 'telnyx_capture_verified': True,
        })
        cls.leg = cls.channels.create({
            'sid': 'v3:operator', 'call': cls.call.id, 'technical_direction': 'inbound',
            'parent_channel': cls.parent.id, 'called_user': cls.actor.user.id,
            'called_pbx_user': cls.actor.id, 'caller': cls.call.caller, 'status': 'in-progress',
            'called': cls.actor._telnyx_credential_uri(cls.actor.telnyx_client_username),
            'telnyx_capture_policy': 'user', 'telnyx_capture_verified': True,
        })
        cls.rpc = cls.channels.with_user(cls.actor.user)
        cls.payload = {'channel_sid': cls.leg.sid, 'provider': 'telnyx', 'revision': 0}

    def setUp(self):
        super().setUp()
        self.rid = str(uuid4())
        self.send = self.startPatcher(patch.object(type(self.settings), '_telnyx_api_request'))
        self.send.return_value = {'call_sid': self.leg.sid, 'status': 'in-progress', 'sid': self.rid}
        # The two committed phases must see TransactionCase's private
        # employees and channels, without committing anything to the DB.
        self.env.flush_all()
        if hasattr(self, 'registry_enter_test_mode'):
            self.registry_enter_test_mode()
        else:
            self.registry.enter_test_mode(self.env.cr)
            self.addCleanup(self.registry.leave_test_mode)

    def test_auto_policy_and_callback(self):
        for policy, route, expected in [('legacy', False, False), ('legacy', True, True),
                                        ('mandatory', False, True), ('off', True, False), ('user', True, False)]:
            self.settings.set_param('telnyx_recording_policy', policy)
            dial = self.env['connect.telnyx.callflow']._build_dial(
                'https://example.test/', '123', ['sip:1@example.test'], 'action', record_calls=route)
            self.assertEqual('record' in dial.element.attrib, expected)
            if expected:
                self.assertIn('in-progress', dial.element.get('recordingStatusCallbackEvent'))
        self.send.assert_not_called()

    def test_start_stop_idempotent_and_late_completion(self):
        rpc, key = self.rpc, self.payload
        self.assertEqual(rpc.get_softphone_recording_state(key), {
            'state': 'off', 'revision': 0, 'supported': True})
        started = rpc.start_softphone_recording(key)
        self.assertEqual(started, {'state': 'on', 'revision': 1, 'supported': True})
        self.assertTrue(self.send.call_args.kwargs['form'])
        self.assertEqual(self.send.call_args.kwargs['payload']['PlayBeep'], 'true')
        self.assertTrue(self.send.call_args.args[1].endswith('v3%3Aoperator/Recordings.json'))
        with self.assertRaises(UserError):
            rpc.start_softphone_recording(key)
        self.send.assert_called_once()
        self.send.return_value['status'] = 'stopped'
        stopped = rpc.stop_softphone_recording(dict(key, revision=1))
        self.assertEqual(stopped['state'], 'off')
        self.assertIn('/' + self.rid + '.json', self.send.call_args.args[1])
        self.assertEqual(self.send.call_args.kwargs['payload'], {'Status': 'stopped'})
        with self.assertRaises(UserError):
            rpc.start_softphone_recording(key)
        self.send.return_value.update(status='in-progress', sid=str(uuid4()))
        rpc.start_softphone_recording(dict(key, revision=2))
        self.leg.invalidate_recordset()
        self.leg._telnyx_recording_event(self.rid, 'completed')
        self.assertEqual(self.leg.recording_state, 'on')
        self.leg._telnyx_recording_event(self.send.return_value['sid'], 'completed')
        self.assertEqual(self.leg.recording_state, 'off')
        self.assertEqual(self.send.call_count, 3)

    def test_changed_policy_allows_only_manual_stop(self):
        self.rpc.start_softphone_recording(self.payload)
        self.settings.set_param('telnyx_recording_policy', 'mandatory')
        self.env.flush_all()
        self.send.return_value.update(status='stopped')
        res = self.rpc.stop_softphone_recording(dict(self.payload, revision=1))
        self.assertFalse(res['supported'])
        with self.assertRaises(UserError):
            self.rpc.start_softphone_recording(dict(self.payload, revision=2))

    def test_timeout_and_wrong_channel_never_resend(self):
        self.send.side_effect = ValidationError('Sensitive details')
        result = self.rpc.start_softphone_recording(self.payload)
        self.assertEqual(result['state'], 'error')
        self.assertNotIn('Sensitive', str(result))
        with self.assertRaises(UserError):
            self.rpc.start_softphone_recording(dict(self.payload, revision=1))
        self.send.assert_called_once()
        self.send.side_effect = None
        self.send.return_value['call_sid'] = self.parent.sid
        self.leg.invalidate_recordset()
        self.leg.recording_state = 'off'
        self.env.flush_all()
        self.assertEqual(self.rpc.start_softphone_recording(dict(self.payload, revision=1))['state'], 'error')

    def test_other_participant_admin_sip_ended_and_disabled(self):
        for user in [self.other.user, self.env.ref('base.user_admin')]:
            with self.assertRaises(UserError):
                self.channels.with_user(user).start_softphone_recording(self.payload)
        for vals in [{'called': 'sip:desk@sip.telnyx.com'}, {'status': 'completed'},
                     {'telnyx_capture_policy': 'mandatory'}, {'telnyx_capture_verified': False}]:
            with self.subTest(vals=vals):
                original = {key: self.leg[key] for key in vals}
                self.leg.write(vals)
                self.env.flush_all()
                with self.assertRaises(UserError):
                    self.rpc.start_softphone_recording(self.payload)
                self.leg.write(original)
        self.settings.set_param('telnyx_verify_requests', False)
        self.env.flush_all()
        with self.assertRaises(UserError):
            self.rpc.start_softphone_recording(self.payload)
        self.send.assert_not_called()

    def test_outgoing_uuid_requires_signed_browser_and_correct_employee(self):
        actor = self.actor
        self.call.caller_user = actor.user
        self.parent.write({'caller_pbx_user': actor.id, 'caller_user': actor.user.id,
                           'telnyx_capture_verified': False})
        key = {'provider': 'telnyx', 'rtc_id': str(uuid4())}
        params = {'From': actor._telnyx_credential_uri(actor.telnyx_client_username),
                  'To': 'sip:8240@' + actor.telnyx_domain.domain_name, 'CallStatus': 'in-progress',
                  'SipHeader_X-RTC-CALLID': key['rtc_id']}
        self.parent._telnyx_capture_leg(params)
        self.assertFalse(self.parent.telnyx_rtc_uuid)
        signed = self.parent.with_user(self.env.ref('connect.user_connect_webhook')).sudo().with_context(
            telnyx_signed_domain=SIGNED_DOMAIN)
        signed._telnyx_capture_leg(dict(params, From='sip:desk@sip.telnyx.com'))
        self.assertFalse(self.parent.telnyx_rtc_uuid)
        signed._telnyx_capture_leg(params)
        self.assertEqual(self.parent.telnyx_rtc_uuid, key['rtc_id'])
        self.assertTrue(self.rpc.get_softphone_recording_state(key)['supported'])
        self.leg.status = 'ringing'
        self.env.flush_all()
        self.assertEqual(self.rpc.get_softphone_recording_state(key), {'state': 'waiting', 'supported': False})
        with self.assertRaises(UserError):
            self.rpc.start_softphone_recording(dict(key, revision=0))
        self.send.assert_not_called()
        self.leg.status = 'in-progress'
        self.assertFalse(self.channels.with_user(self.other.user).get_softphone_recording_state(key)['supported'])
        self.assertFalse(self.rpc.get_softphone_recording_state(dict(key, channel_sid=self.leg.sid))['supported'])
        self.assertFalse(self.rpc.get_softphone_recording_state(dict(key, rtc_id=str(uuid4())))['supported'])

    def test_browser_callback_only_and_own_company(self):
        self.call.caller_user = self.actor.user
        self.parent.write({'caller_pbx_user': self.actor.id, 'caller_user': self.actor.user.id,
                           'technical_direction': 'outbound-api'})
        key = dict(self.payload, channel_sid=self.parent.sid)
        self.assertFalse(self.rpc.get_softphone_recording_state(key)['supported'])
        self.parent.telnyx_browser_callback = True
        self.assertTrue(self.rpc.get_softphone_recording_state(key)['supported'])
        self.call.routing_company_id = self.env['res.company'].create({'name': 'Private recordings'})
        self.assertFalse(self.rpc.get_softphone_recording_state(key)['supported'])
        self.assertFalse(self.rpc.get_softphone_recording_state(self.payload)['supported'])

    def test_automatic_parent_and_ringing_sibling(self):
        self.parent.telnyx_capture_policy = self.leg.telnyx_capture_policy = 'mandatory'
        self.channels.create({
            'sid': 'v3:other', 'call': self.call.id, 'status': 'no-answer',
            'technical_direction': 'inbound', 'parent_channel': self.parent.id,
            'called_user': self.other.user.id, 'called_pbx_user': self.other.id,
        })
        recordings = self.env['connect.recording']
        event = {'CallSid': self.parent.sid, 'RecordingSid': self.rid, 'RecordingStatus': 'in-progress'}
        with patch.object(type(self.settings), 'get_telnyx_client') as get:
            recordings._on_telnyx_recording_status(event)
            get.assert_not_called()
            self.assertEqual(self.rpc.get_softphone_recording_state(self.payload)['state'], 'on')
            self.assertFalse(self.rpc.get_softphone_recording_state(self.payload)['supported'])
            get.return_value.recordings.retrieve.return_value = SimpleNamespace(
                data=SimpleNamespace(id=self.rid, download_urls=SimpleNamespace(mp3='https://example.test/a')))
            for status in ('completed', 'completed', 'in-progress'):
                recordings._on_telnyx_recording_status(dict(event, RecordingStatus=status))
            get.assert_called_once()
            recording = recordings.search([('telnyx_recording_id', '=', self.rid)])
            self.assertEqual(len(recording), 1)
            self.assertEqual(recording.called_user, self.actor.user)
            self.assertFalse(recording.with_user(self.other.user).has_access('read'))
            self.assertEqual(self.parent.recording_state, 'off')
