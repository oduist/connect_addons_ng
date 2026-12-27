from odoo.addons.connect import compat
from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

from odoo import fields
from odoo.exceptions import AccessError, UserError, ValidationError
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
        self.env['base'].flush()
        if hasattr(self, 'registry_enter_test_mode'):
            self.registry_enter_test_mode()
        else:
            self.registry.enter_test_mode(self.env.cr)
            self.addCleanup(self.registry.leave_test_mode)

    def test_customer_form_keeps_own_call_after_hangup(self):
        users = self.env['connect.user']
        identity = {'channel_sid': self.leg.sid}
        self.assertFalse(users.with_user(self.other.user).telnyx_contact_call(identity))
        call_id = users.with_user(self.actor.user).telnyx_contact_call(identity)
        self.assertEqual(call_id, self.call.id)
        self.leg.status = 'completed'
        customer = self.env['res.partner'].with_context(connect_call_id=call_id).create({
            'name': 'New customer', 'phone': self.call.caller})
        self.assertEqual(self.call.partner, customer)

    def test_network_data_opt_in_reports_only_own_leg_once(self):
        key = {'channel_sid': self.leg.sid}
        data = {'samples': 10, 'received': 980, 'lost': 20, 'rtt': 54, 'jitter': 5}
        self.assertFalse(self.rpc.telnyx_save_quality(key, data))
        self.actor.telnyx_save_network_quality = True
        self.assertTrue(self.actor.with_user(self.actor.user).telnyx_phone_context()['saveQuality'])
        self.assertFalse(self.channels.with_user(self.other.user).telnyx_save_quality(key, data))
        self.assertFalse(self.rpc.telnyx_save_quality(dict(key, user_id=self.actor.user.id), data))
        self.assertTrue(self.rpc.telnyx_save_quality(key, data))
        self.assertFalse(self.rpc.telnyx_save_quality(key, dict(data, lost=3)))
        self.assertEqual(self.leg.telnyx_network_data['loss'], 2)
        with self.assertRaises(AccessError):
            self.leg.with_user(self.actor.user).read(['telnyx_network_data'])
        self.assertIn('Packet loss 2.0%', self.call.with_user(self.actor.user).telnyx_network_summary)
        admin = self.env.ref('base.user_admin')
        self.assertTrue(admin.has_group('connect.group_admin'))
        self.assertIn('54 ms', self.call.with_user(admin).telnyx_network_summary)
        self.assertFalse(self.call.with_user(self.other.user).telnyx_network_summary)
        self.send.assert_not_called()

    def test_network_report_follows_selected_companies_with_same_main_company(self):
        office = self.env['res.company'].create({'name': 'Second network office'})
        self.actor.user.write({'company_ids': [(4, office.id)]})
        self.actor.telnyx_save_network_quality = True
        data = {'samples': 10, 'received': 980, 'lost': 20, 'rtt': 54, 'jitter': 5}
        self.assertTrue(self.rpc.telnyx_save_quality({'channel_sid': self.leg.sid}, data))
        report_company = self.leg.telnyx_network_data['company']
        self.assertNotEqual(report_company, office.id)
        reader = self.call.with_user(self.actor.user)
        both = reader.with_context(allowed_company_ids=[office.id, report_company])
        selected = reader.with_context(allowed_company_ids=[office.id])
        self.assertEqual(both.env.company, selected.env.company)
        self.assertTrue(compat.has_access(selected, 'read'))
        self.assertIn('54 ms', both.telnyx_network_summary)
        self.assertFalse(selected.telnyx_network_summary)
        self.assertIn('54 ms', both.telnyx_network_summary)
        self.send.assert_not_called()

    def test_network_report_requires_verified_leg_and_sanitized_rtp_counters(self):
        key = {'channel_sid': self.leg.sid}
        self.actor.telnyx_save_network_quality = True
        data = {'samples': 1, 'received': 25, 'lost': 0, 'rtt': None, 'jitter': 0}
        for invalid in [None, {}, dict(data, ip='192.0.2.1'), dict(data, received=False),
                        dict(data, jitter=1.1), dict(data, rtt=-1), dict(data, lost=100000001),
                        dict(data, samples=0), dict(data, received=0)]:
            with self.assertRaises(ValidationError):
                self.rpc.telnyx_save_quality(key, invalid)
        self.leg.telnyx_capture_verified = False
        self.assertFalse(self.rpc.telnyx_save_quality(key, data))
        self.leg.telnyx_capture_verified = True
        self.assertTrue(self.rpc.telnyx_save_quality(key, data))
        self.assertIsNone(self.leg.telnyx_network_data['mos'])
        summary = self.call.with_user(self.actor.user).telnyx_network_summary
        self.assertIn('Jitter 0 ms', summary)
        self.assertIn('Round trip —', summary)

    def test_recent_signed_hangup_allows_metrics_but_never_recording(self):
        key = {'channel_sid': self.leg.sid}
        self.actor.telnyx_save_network_quality = True
        data = {'samples': 3, 'received': 324, 'lost': 7, 'rtt': 88, 'jitter': 9}
        self.call.status = self.parent.status = self.leg.status = 'completed'
        self.leg._telnyx_capture_leg({'CallStatus': 'completed'})
        self.assertFalse(self.rpc.telnyx_save_quality(key, data))
        hook = self.leg.with_user(self.env.ref('connect.user_connect_webhook')).sudo().with_context(
            telnyx_signed_domain=SIGNED_DOMAIN)
        hook._telnyx_capture_leg({'CallStatus': 'completed'})
        self.assertTrue(self.leg.telnyx_media_closed_at)
        self.assertFalse(self.rpc._telnyx_recording_leg(key))
        self.assertTrue(self.rpc.telnyx_save_quality(key, data))
        self.leg.telnyx_media_closed_at = fields.Datetime.now() - timedelta(minutes=3)
        hook._telnyx_capture_leg({'CallStatus': 'completed'})
        self.assertFalse(self.rpc._telnyx_browser_leg(key, report=True))

    def test_outgoing_network_report_uses_original_rtc_id(self):
        self.actor.telnyx_save_network_quality = True
        self.call.caller_user = self.actor.user
        self.parent.write({'caller_pbx_user': self.actor.id, 'caller_user': self.actor.user.id,
                           'telnyx_rtc_uuid': self.rid})
        data = {'samples': 40, 'received': 1449, 'lost': 0, 'rtt': 20, 'jitter': 2}
        self.assertFalse(self.rpc.telnyx_save_quality({'rtc_id': str(uuid4())}, data))
        self.assertTrue(self.rpc.telnyx_save_quality({'rtc_id': self.rid}, data))
        self.assertGreater(self.parent.telnyx_network_data['mos'], 4)
        self.assertFalse(self.leg.telnyx_network_data)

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

    def test_manual_start_redaction_and_leg_snapshot(self):
        self.settings.set_param('telnyx_recording_redaction', 'pci,pii')
        # Manual recording runs under a separate cursor, as in the RPC.
        self.env['base'].flush()
        self.rpc.start_softphone_recording(self.payload)
        self.assertEqual(self.send.call_args.kwargs['payload']['RecordingRedaction'], 'pci,pii')
        compat.invalidate_recordset(self.leg, ['telnyx_redaction_scope'])
        self.assertEqual(self.leg.telnyx_redaction_scope, 'pci,pii')

    def test_late_manual_segment_keeps_its_own_redaction(self):
        self.settings.set_param('telnyx_recording_redaction', 'off')
        self.env['base'].flush()
        self.rpc.start_softphone_recording(self.payload)
        self.assertNotIn('RecordingRedaction', self.send.call_args.kwargs['payload'])
        self.send.return_value['status'] = 'stopped'
        self.rpc.stop_softphone_recording(dict(self.payload, revision=1))
        second = str(uuid4())
        self.send.return_value.update(status='in-progress', sid=second)
        self.settings.set_param('telnyx_recording_redaction', 'pci')
        self.env['base'].flush()
        self.rpc.start_softphone_recording(dict(self.payload, revision=2))
        self.assertEqual(self.send.call_args.kwargs['payload']['RecordingRedaction'], 'pci')
        compat.invalidate_recordset(self.leg)
        signed = self.env['connect.recording'].with_user(self.env.ref('connect.user_connect_webhook')).with_context(
            telnyx_signed_domain=SIGNED_DOMAIN)
        for rid, scope, state in [(self.rid, False, 'on'), (second, 'pci', 'off')]:
            signed._on_telnyx_recording_status({
                'CallSid': self.leg.sid, 'RecordingSid': rid, 'RecordingStatus': 'completed'})
            recording = self.env['connect.recording'].search([('telnyx_recording_id', '=', rid)]).ensure_one()
            self.assertEqual(recording.telnyx_redaction_scope, scope)
            self.assertEqual(self.leg.recording_state, state)

    def test_manual_start_preserves_parent_scope(self):
        self.parent.telnyx_redaction_scope = 'pii'
        self.env['base'].flush()
        self.rpc.start_softphone_recording(self.payload)
        self.assertEqual(self.send.call_args.kwargs['payload']['RecordingRedaction'], 'pii')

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
        compat.invalidate_recordset(self.leg)
        self.leg._telnyx_recording_event(self.rid, 'completed')
        self.assertEqual(self.leg.recording_state, 'on')
        self.leg._telnyx_recording_event(self.send.return_value['sid'], 'completed')
        self.assertEqual(self.leg.recording_state, 'off')
        self.assertEqual(self.send.call_count, 3)

    def test_stop_with_provider_errors_needs_review(self):
        self.rpc.start_softphone_recording(self.payload)
        self.send.return_value.update(status='stopped', errors=['conflict'])
        result = self.rpc.stop_softphone_recording(dict(self.payload, revision=1))
        self.assertEqual(result['state'], 'error')
        with self.assertRaises(UserError):
            self.rpc.start_softphone_recording(dict(self.payload, revision=2))
        self.assertEqual(self.send.call_count, 2)

    def test_changed_policy_allows_only_manual_stop(self):
        self.rpc.start_softphone_recording(self.payload)
        self.settings.set_param('telnyx_recording_policy', 'mandatory')
        self.env['base'].flush()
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
        compat.invalidate_recordset(self.leg)
        self.leg.recording_state = 'off'
        self.env['base'].flush()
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
                self.env['base'].flush()
                with self.assertRaises(UserError):
                    self.rpc.start_softphone_recording(self.payload)
                self.leg.write(original)
        self.settings.set_param('telnyx_verify_requests', False)
        self.env['base'].flush()
        with self.assertRaises(UserError):
            self.rpc.start_softphone_recording(self.payload)
        self.send.assert_not_called()

    def test_outgoing_uuid_accepts_only_resolved_long_extensions(self):
        actor = self.actor
        self.call.caller_user = actor.user
        self.parent.write({'caller_pbx_user': actor.id, 'caller_user': actor.user.id})
        signed = self.parent.with_user(self.env.ref('connect.user_connect_webhook')).sudo().with_context(
            telnyx_signed_domain=SIGNED_DOMAIN)
        extension = self.env['connect.telnyx.exten'].create({'number': '88442', 'dst': f'connect.user,{self.other.id}'})
        for length in (16, 18):
            digits = '8' * length
            self.parent.telnyx_rtc_uuid = False
            key = {'provider': 'telnyx', 'rtc_id': str(uuid4())}
            params = {'From': actor._telnyx_credential_uri(actor.telnyx_client_username),
                      'To': f'sip:{digits}@{actor.telnyx_domain.domain_name}', 'CallStatus': 'in-progress',
                      'SipHeader_X-RTC-CALLID': key['rtc_id']}
            signed._telnyx_capture_leg(params)
            self.assertFalse(self.parent.telnyx_rtc_uuid)
            extension.number = digits
            signed._telnyx_capture_leg(dict(params, To=f'sip:+{digits}@{actor.telnyx_domain.domain_name}'))
            self.assertFalse(self.parent.telnyx_rtc_uuid)
            signed._telnyx_capture_leg(params)
            self.assertEqual(self.parent.telnyx_rtc_uuid, key['rtc_id'])
            self.assertTrue(self.rpc.get_softphone_recording_state(key)['supported'])

    def test_outgoing_uuid_accepts_an_international_number_as_reported_live(self):
        actor = self.actor
        self.call.caller_user = actor.user
        self.parent.write({'caller_pbx_user': actor.id, 'caller_user': actor.user.id})
        signed = self.parent.with_user(self.env.ref('connect.user_connect_webhook')).sudo().with_context(
            telnyx_signed_domain=SIGNED_DOMAIN)
        key = {'provider': 'telnyx', 'rtc_id': str(uuid4())}
        number = '+12025550131'
        params = {'From': actor.telnyx_client_username + '@sip.telnyx.eu', 'To': number,
                  'CallStatus': 'in-progress', 'SipHeader_X-RTC-CALLID': key['rtc_id']}
        for address in (None, number + '@other.sip.telnyx.com', '+12025550132@' + actor.telnyx_domain.domain_name):
            signed._telnyx_capture_leg(dict(params, **({'ToSipUri': address} if address else {})))
            self.assertFalse(self.parent.telnyx_rtc_uuid)
        signed._telnyx_capture_leg(dict(params, ToSipUri=f'{number}@{actor.telnyx_domain.domain_name}'))
        self.assertEqual(self.parent.telnyx_rtc_uuid, key['rtc_id'])
        self.assertTrue(self.rpc.get_softphone_recording_state(key)['supported'])

    def test_employee_leg_of_an_api_call_keeps_its_controls(self):
        # Telnyx copies outbound-api from a website visitor's parent to the Dial leg.
        (self.parent | self.leg).write({'technical_direction': 'outbound-api'})
        self.env['base'].flush()
        self.assertTrue(self.rpc.get_softphone_recording_state(self.payload)['supported'])
        self.assertFalse(self.channels.with_user(self.other.user).get_softphone_recording_state(
            self.payload)['supported'])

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
        self.env['base'].flush()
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

    def test_absent_recording_ignores_late_progress_for_same_segment(self):
        self.parent.telnyx_capture_policy = 'mandatory'
        recordings = self.env['connect.recording']
        event = {'CallSid': self.parent.sid, 'RecordingSid': self.rid}
        for status in ('absent', 'in-progress'):
            recordings._on_telnyx_recording_status(dict(event, RecordingStatus=status))
            self.assertEqual(self.parent.recording_state, 'error')
        recordings._on_telnyx_recording_status(dict(event, RecordingStatus='in-progress', RecordingSid=str(uuid4())))
        self.assertEqual(self.parent.recording_state, 'on')

    def test_absent_second_mandatory_segment_stays_visible_after_late_progress(self):
        self.parent.telnyx_capture_policy = self.leg.telnyx_capture_policy = 'mandatory'
        recordings = self.env['connect.recording']
        event = {'CallSid': self.parent.sid, 'RecordingSid': self.rid}
        with patch.object(type(recordings), '_queue_telnyx_archive'):
            for status in ('in-progress', 'completed'):
                recordings._on_telnyx_recording_status(dict(event, RecordingStatus=status))
        self.assertEqual(self.parent.recording_state, 'off')
        event['RecordingSid'] = str(uuid4())
        for status in ('absent', 'in-progress'):
            recordings._on_telnyx_recording_status(dict(event, RecordingStatus=status))
            self.assertEqual(self.parent.telnyx_capture_sid, event['RecordingSid'])
            self.assertEqual(self.rpc.get_softphone_recording_state(self.payload)['state'], 'error')

    def test_automatic_parent_and_ringing_sibling(self):
        self.parent.telnyx_capture_policy = self.leg.telnyx_capture_policy = 'mandatory'
        self.channels.create({
            'sid': 'v3:other', 'call': self.call.id, 'status': 'no-answer',
            'technical_direction': 'inbound', 'parent_channel': self.parent.id,
            'called_user': self.other.user.id, 'called_pbx_user': self.other.id,
        })
        recordings = self.env['connect.recording']
        event = {'CallSid': self.parent.sid, 'RecordingSid': self.rid, 'RecordingStatus': 'in-progress'}
        with patch.object(type(self.settings), '_get_telnyx_client') as get:
            recordings._on_telnyx_recording_status(event)
            get.assert_not_called()
            self.assertEqual(self.rpc.get_softphone_recording_state(self.payload)['state'], 'on')
            self.assertFalse(self.rpc.get_softphone_recording_state(self.payload)['supported'])
            for status in ('completed', 'completed', 'in-progress'):
                recordings._on_telnyx_recording_status(dict(event, RecordingStatus=status))
            get.assert_not_called()
            recording = recordings.search([('telnyx_recording_id', '=', self.rid)])
            self.assertEqual(len(recording), 1)
            self.assertEqual(recording.called_user, self.actor.user)
            self.assertFalse(compat.has_access(recording.with_user(self.other.user), 'read'))
            self.assertEqual(self.parent.recording_state, 'off')
