from odoo.addons.connect.compat import group_rows
from odoo.addons.connect.compat import has_access
from datetime import timedelta
from unittest.mock import patch
from xml.etree import ElementTree

from odoo import fields
from odoo.exceptions import AccessError, UserError
from odoo.tests import tagged

from .common import TelnyxTestCommon


@tagged('post_install', '-at_install')
class TestTelnyxTransfer(TelnyxTestCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.settings = cls.env['connect.settings'].sudo()
        cls.settings.set_param('telnyx_account_sid', 'test-account')
        cls.operator = cls._create_web_phone_user('tnx_operator')
        cls.target = cls._create_web_phone_user('tnx_recipient')
        cls.env['connect.telnyx.exten'].create({
            'number': '8250', 'dst': f'connect.user,{cls.target.id}',
        })
        cls.call = cls.env['connect.call'].create({
            'caller': '+12025550129', 'called': '+12025550130',
            'status': 'in-progress', 'direction': 'incoming',
            'called_users': [(4, cls.target.user.id), (4, cls.operator.user.id)],
        })
        cls.channels = cls.env['connect.channel']
        cls.parent = cls.channels.create({
            'sid': 'v3:parent', 'call': cls.call.id, 'technical_direction': 'inbound',
            'caller': cls.call.caller, 'called': cls.call.called, 'status': 'in-progress',
        })
        cls.child = cls.channels.create({
            'sid': 'v3:agent', 'call': cls.call.id, 'technical_direction': 'inbound',
            'parent_channel': cls.parent.id, 'called_user': cls.operator.user.id,
            'called_pbx_user': cls.operator.id, 'caller': cls.call.caller, 'status': 'in-progress',
            'called': cls.operator._telnyx_credential_uri(cls.operator.telnyx_client_username),
        })

    def transfer(self, number='8250', user=None):
        return self.channels.with_user(user or self.operator.user).forward_softphone_call({
            'channel_sid': self.child.sid, 'provider': 'telnyx', 'number': number})

    def test_transfer_target_must_be_allowed_in_the_routing_company(self):
        other = self.env['res.company'].create({'name': 'Customer branch'})
        self.operator.user.write({'company_ids': [(4, other.id)]})
        self.call.routing_company_id = other
        self.assertFalse(self.child._transfer_employee('8250'))
        self.assertFalse(self.child._telnyx_transfer_dial(self.target))
        self.target.user.write({'company_ids': [(4, other.id)]})
        self.assertEqual(self.child._transfer_employee('8250'), self.target)

    def test_exact_owner_and_one_redirect(self):
        with patch.object(type(self.settings), '_telnyx_api_request', return_value={'status': 'accepted'}) as send:
            with self.assertRaises(AccessError):
                self.transfer(user=self.target.user)
            self.assertTrue(self.transfer())
            with self.assertRaises(UserError):
                self.transfer()
        send.assert_called_once()
        self.assertIn('v3%3Aparent', send.call_args.args[1])
        dial = ElementTree.fromstring(send.call_args.kwargs['payload']['Texml']).find('Dial')
        self.assertEqual(dial.get('callerId'), self.call.caller)
        self.assertIn(self.target.telnyx_client_username, dial.findtext('Sip'))
        self.assertTrue(dial.get('action').endswith(f'/transfer/{self.child.id}'))
        self.assertEqual(self.child.telnyx_forward_to, '8250')

    def test_rejected_redirect_does_not_block_an_explicit_retry(self):
        with patch.object(type(self.settings), '_telnyx_api_request', return_value={'errors': ['rejected']}) as send:
            with self.assertRaises(UserError), self.env.cr.savepoint():
                self.transfer()
            send.assert_called_once()
            self.assertFalse(self.child.telnyx_forward_status)
            self.assertFalse(self.child.telnyx_forward_to)
            send.return_value = {'status': 'accepted'}
            self.assertTrue(self.transfer())
            self.assertEqual(send.call_count, 2)
            self.assertEqual(self.child.telnyx_forward_status, 'requested')

    def test_parent_recording_after_transfer_is_not_shared_with_previous_operator(self):
        recordings = self.env['connect.recording']
        self.target.record_calls = True
        with patch.object(type(self.settings), '_telnyx_api_request', return_value={'status': 'accepted'}) as send, \
                patch.object(type(recordings), '_queue_telnyx_archive'):
            self.transfer()
            dial = ElementTree.fromstring(send.call_args.kwargs['payload']['Texml']).find('Dial')
            self.assertTrue(dial.get('recordingStatusCallback').endswith('/recordingstatus'))
            self.child.status = 'completed'
            self.channels._telnyx_transfer_result(self.child.id, {
                'CallSid': self.parent.sid, 'DialCallStatus': 'completed'})
            receipt = {'CallSid': self.parent.sid, 'RecordingSid': 'v3:forwarded-recording',
                       'RecordingStatus': 'completed'}
            recordings._on_telnyx_recording_status(receipt)
            recording = self.call.recording_ids
            self.assertEqual(recording.channel, self.parent)
            self.assertFalse(recording.called_user)
            self.assertFalse(has_access(recording.with_user(self.operator.user), 'read'))
            self.call._on_telnyx_call_status({
                'CallSid': 'v3:late-recipient', 'ParentCallSid': self.parent.sid,
                'Direction': 'inbound', 'CallStatus': 'completed', 'From': self.call.caller,
                'To': self.target._telnyx_credential_uri(self.target.telnyx_client_username)})
            recordings._on_telnyx_recording_status(receipt)
            self.assertEqual(self.call.recording_ids, recording)
            self.assertFalse(recording.called_user)
            recordings._on_telnyx_recording_status(dict(
                receipt, CallSid='v3:late-recipient', RecordingSid='v3:recipient-recording'))
            direct = self.call.recording_ids - recording
            self.assertEqual(direct.called_user, self.target.user)
            self.assertTrue(has_access(direct.with_user(self.target.user), 'read'))
            self.assertFalse(has_access(direct.with_user(self.operator.user), 'read'))

    def test_unavailable_stale_and_external_targets(self):
        with patch.object(type(self.settings), '_telnyx_api_request') as send:
            with self.assertRaises(UserError):
                self.transfer('+12025550125')
            self.target.telnyx_dnd_until = fields.Datetime.now() + timedelta(days=1)
            with self.assertRaises(UserError):
                self.transfer()
            self.child.status = 'completed'
            with self.assertRaises(UserError):
                self.transfer()
        send.assert_not_called()

    def test_return_once_on_failure(self):
        self.child.telnyx_forward_status = 'requested'
        data = {'CallSid': self.parent.sid, 'CallStatus': 'in-progress', 'DialCallStatus': 'busy'}
        result = str(self.channels._telnyx_transfer_result(self.child.id, data))
        self.assertIn(self.operator.telnyx_client_username, result)
        self.assertNotIn('/transfer/', result)
        self.assertIn('<Hangup', str(self.channels._telnyx_transfer_result(self.child.id, data)))

    def test_signed_answer_confirms_transfer_without_final_dial_action(self):
        from ..models.queue_agent import SIGNED_DOMAIN
        webhook = self.call.with_user(self.env.ref('connect.user_connect_webhook')).with_context(
            telnyx_signed_domain=SIGNED_DOMAIN)
        (self.parent | self.child).write({'telnyx_capture_verified': True})
        self.child.write({'telnyx_forward_status': 'requested', 'telnyx_forward_to': '8250',
                          'status': 'completed'})
        event = {'CallSid': 'v3:forwarded', 'ParentCallSid': self.parent.sid,
                 'Direction': 'inbound', 'CallStatus': 'in-progress', 'From': self.call.caller,
                 'To': self.target._telnyx_credential_uri(self.target.telnyx_client_username)}
        webhook._on_telnyx_call_status(event)
        self.assertEqual(self.child.telnyx_forward_status, 'answered')
        webhook._on_telnyx_call_status(event)
        late = self.channels._telnyx_transfer_result(self.child.id, {
            'CallSid': self.parent.sid, 'CallStatus': 'in-progress', 'DialCallStatus': 'busy'})
        self.assertNotIn('<Dial', str(late))
        self.call.status = 'completed'
        self.assertEqual(self.call.telnyx_result, 'transferred')

    def test_signed_answer_after_completion_only_reconciles_transfer_history(self):
        from ..models.queue_agent import SIGNED_DOMAIN
        webhook = self.call.with_user(self.env.ref('connect.user_connect_webhook')).with_context(
            telnyx_signed_domain=SIGNED_DOMAIN)
        self.call.called_users = self.operator.user
        (self.parent | self.child).write({'telnyx_capture_verified': True})
        self.child.write({'telnyx_forward_status': 'requested', 'telnyx_forward_to': '8250'})
        event = {'CallSid': 'v3:late-answer', 'ParentCallSid': self.parent.sid,
                 'Direction': 'inbound', 'CallStatus': 'in-progress', 'From': self.call.caller,
                 'To': self.target._telnyx_credential_uri(self.target.telnyx_client_username)}
        webhook._on_telnyx_call_status({'CallSid': self.child.sid, 'CallStatus': 'completed'})
        webhook._on_telnyx_call_status(dict(event, CallStatus='completed', CallDuration='8'))
        webhook._on_telnyx_call_status({'CallSid': self.parent.sid, 'CallStatus': 'completed',
                                        'CallDuration': '20'})
        recipient = self.call.channels.filtered(lambda leg: leg.sid == event['CallSid'])
        self.assertEqual(self.call.answered_user, self.target.user)
        for user in (self.operator.user, self.target.user):
            history = self.call.with_user(user).get_widget_calls([('id', '=', self.call.id)])
            self.assertEqual(history[0]['called_users'][0], user.id)
            self.assertEqual(history[0]['caller'], self.call.caller)
        self.assertEqual(self.call.telnyx_result, 'answered')
        with patch.object(type(self.call), 'register_call') as register, \
                patch.object(type(self.settings), '_telnyx_api_request') as send:
            self.call._on_telnyx_call_status(event)
            webhook._on_telnyx_call_status(dict(event, ParentCallSid='v3:other'))
            webhook._on_telnyx_call_status(dict(event, To=self.child.called))
            self.assertEqual(self.child.telnyx_forward_status, 'requested')
            for _ in range(2):
                self.assertEqual(webhook._on_telnyx_call_status(event), self.call.id)
            register.assert_not_called()
            send.assert_not_called()
        self.assertEqual(self.child.telnyx_forward_status, 'answered')
        self.assertEqual(self.call.telnyx_result, 'transferred')
        self.assertEqual((self.call.status, self.call.duration), ('completed', 20))
        self.assertEqual((recipient.status, recipient.duration), ('completed', 8))
        self.assertFalse(recipient.telnyx_capture_verified)

    def test_transfer_requires_matching_verified_employee_on_same_call(self):
        (self.parent | self.child).write({'telnyx_capture_verified': True})
        self.child.write({'telnyx_forward_status': 'requested', 'telnyx_forward_to': '8250'})
        leg = self.channels.create({
            'sid': 'v3:transfer-destination', 'call': self.call.id,
            'parent_channel': self.parent.id, 'parent_sid': self.parent.sid,
            'status': 'in-progress', 'called_pbx_user': self.target.id,
        })
        leg._confirm_telnyx_employee_transfer()
        self.assertEqual(self.child.telnyx_forward_status, 'requested')
        leg.telnyx_capture_verified = True
        for field, value in (('parent_sid', 'different'), ('status', 'busy'),
                             ('called_pbx_user', self.operator.id)):
            previous = leg[field]
            leg[field] = value
            leg._confirm_telnyx_employee_transfer()
            self.assertEqual(self.child.telnyx_forward_status, 'requested')
            leg[field] = previous
        self.child.telnyx_consult_stage = 'joining'
        leg._confirm_telnyx_employee_transfer()
        self.assertEqual(self.child.telnyx_forward_status, 'requested')
        self.child.telnyx_consult_stage = False
        leg._confirm_telnyx_employee_transfer()
        self.assertEqual(self.child.telnyx_forward_status, 'answered')

    def test_no_return_after_answer_or_parent_hangup(self):
        for parent, status in [('completed', 'no-answer'), ('in-progress', 'completed'),
                               ('in-progress', 'unknown')]:
            self.child.telnyx_forward_status = 'requested'
            result = self.channels._telnyx_transfer_result(self.child.id, {
                'CallSid': self.parent.sid, 'CallStatus': parent, 'DialCallStatus': status})
            self.assertNotIn('<Dial', str(result))

    def test_transfer_directory_is_minimal(self):
        items = self.operator.with_user(self.operator.user).telnyx_transfer_directory('8250')
        self.assertEqual(items, [{'id': self.target.id, 'name': self.target.name,
                                  'user_id': self.target.user.id, 'exten_number': '8250'}])

    def test_analysis_reclassifies_late_transfer_once(self):
        self.assertEqual(self.call.telnyx_result, 'active')
        self.call.write({'status': 'completed', 'answered_user': self.operator.user.id})
        self.assertEqual(self.call.telnyx_result, 'answered')
        for status, outcome in [('returned', 'returned'), ('answered', 'transferred')]:
            self.child.telnyx_forward_status = status
            self.assertEqual(self.call.telnyx_result, outcome)
            self.assertEqual(group_rows(self.call,
                [('id', '=', self.call.id)], ['telnyx_result'], ['__count']), [(outcome, 1)])

    def test_analysis_without_price_or_employee(self):
        call = self.env['connect.call'].create({'status': 'completed'})
        self.channels.create({'sid': 'other-provider', 'call': call.id})
        self.assertFalse(call.telnyx_result)
        call.telnyx_logged = True
        self.assertEqual(call.telnyx_result, 'completed')
        call.telnyx_route_reason = 'unreachable'
        self.assertEqual(call.telnyx_result, 'unreachable')
        call.telnyx_voicemail_recording_id = 'message'
        self.assertEqual(call.telnyx_result, 'voicemail')
        call.answered_user = self.operator.user
        self.assertEqual(call.telnyx_result, 'answered')
        self.assertEqual(call.telnyx_route_reason, 'unreachable')

    def test_telnyx_analysis_action_keeps_unmatched_call(self):
        from odoo.tools.safe_eval import safe_eval
        action = self.env.ref('connect_telnyx.action_telnyx_report')
        domain = safe_eval(action.domain, {'allowed_company_ids': self.env.companies.ids})
        self.assertEqual(self.call.search(domain + [('id', '=', self.call.id)]), self.call)

    def _hosted_pair(self):
        from ..models.queue_agent import SIGNED_DOMAIN
        self.settings.set_param('telnyx_verify_requests', True)
        service = self.channels.with_user(self.operator.user)
        webhook = self.channels.with_user(self.env.ref('connect.user_connect_webhook')).with_context(
            telnyx_signed_domain=SIGNED_DOMAIN)
        self.call.write({'routing_company_id': self.env.company.id, 'telnyx_logged': True})
        self.child.telnyx_capture_verified = True
        self.operator.telnyx_host_conference = True
        code = service.telnyx_prepare_conference(self.child.sid)
        data = {'Caller': self.operator._telnyx_credential_uri(self.operator.telnyx_client_username),
                'Direction': 'inbound', 'CallSid': 'v3:host', 'CallStatus': 'in-progress',
                'To': f"sip:{code}@{self.domain.domain_name}"}
        self.assertNotIn('<Dial', webhook._dial_consultation(code, 'wrong-domain', data))
        xml = webhook._dial_consultation(code, self.domain.subdomain, data)
        self.assertNotIn('<Dial', webhook._dial_consultation(code, self.domain.subdomain, data))
        conf = ElementTree.fromstring(xml).find('Dial/Conference')
        self.assertIsNotNone(conf, xml)
        self.assertEqual(conf.get('maxParticipants'), '6')
        self.assertEqual(conf.get('beep'), 'true')
        self.assertEqual(conf.get('participantLabel'), 'host')
        self.assertEqual(conf.get('endConferenceOnExit'), 'true')
        self.assertEqual(conf.get('startConferenceOnEnter'), 'true')
        self.assertEqual(self.child.telnyx_consult_peer, self.child.telnyx_consult_parent)
        self.assertEqual(self.child.telnyx_consult_peer.called, 'Conference')
        event = {'FriendlyName': conf.text, 'StatusCallbackEvent': 'participant-join',
                 'ConferenceSid': 'room-1', 'CallSid': data['CallSid']}
        return service, webhook, {'channel_sid': self.child.sid, 'code': code}, event

    def test_hosting_requires_an_explicit_grant_and_a_verified_browser(self):
        service = self.channels.with_user(self.operator.user)
        self.settings.set_param('telnyx_verify_requests', True)
        self.call.write({'routing_company_id': self.env.company.id, 'telnyx_logged': True})
        self.assertNotIn('hostConference', self.operator.with_user(self.operator.user).telnyx_phone_context())
        with self.assertRaises(AccessError):
            service.telnyx_prepare_conference(self.child.sid)
        self.operator.telnyx_host_conference = True
        self.assertTrue(self.operator.with_user(self.operator.user).telnyx_phone_context()['hostConference'])
        with self.assertRaises(AccessError):
            service.telnyx_prepare_conference(self.child.sid)
        self.child.telnyx_capture_verified = True
        with self.assertRaises(AccessError):
            service.with_user(self.target.user).telnyx_prepare_conference(self.child.sid)
        self.settings.set_param('telnyx_verify_requests', False)
        with self.assertRaises(AccessError):
            service.telnyx_prepare_conference(self.child.sid)

    def test_conference_waits_for_matching_host_and_keeps_guest_departures_separate(self):
        service, webhook, payload, event = self._hosted_pair()
        with patch.object(type(self.settings), '_telnyx_api_request', return_value={}) as send:
            for change in ({'AccountSid': 'not-this-account'}, {'CallSid': self.parent.sid},
                           {'ConferenceSid': ''}, {'FriendlyName': 'wrong-room'}):
                webhook._consultation_event(self.child.id, dict(event, **change))
            self.channels._consultation_event(self.child.id, event)
            send.assert_not_called()
            self.assertEqual(service.telnyx_consultation_status(payload), 'waiting')
            webhook._consultation_event(self.child.id, event)
            webhook._consultation_event(self.child.id, event)
            send.assert_called_once()
            self.assertIn('v3%3Aparent', send.call_args.args[1])
            conf = ElementTree.fromstring(send.call_args.kwargs['payload']['Texml']).find('Dial/Conference')
            self.assertEqual(conf.get('participantLabel'), 'caller')
            self.assertEqual(conf.get('endConferenceOnExit'), 'true')
            self.assertEqual(conf.text, event['FriendlyName'])
            self.child.status = 'completed'
            webhook._consultation_event(self.child.id, dict(event, CallSid=self.parent.sid))
            webhook._consultation_event(self.child.id, dict(event, CallSid='v3:guest',
                                                              StatusCallbackEvent='participant-leave'))
            self.assertEqual(service.telnyx_consultation_status(payload), 'connected')
            webhook._consultation_event(self.child.id, dict(event, StatusCallbackEvent='participant-leave'))
            self.assertEqual(service.telnyx_consultation_status(payload), 'ended')
            self.call.write({'status': 'completed', 'answered_user': self.operator.user.id})
            self.assertEqual(self.call.telnyx_result, 'answered')

    def test_revocation_before_host_join_leaves_the_caller_on_the_original_line(self):
        service, webhook, payload, event = self._hosted_pair()
        self.operator.telnyx_host_conference = False
        with patch.object(type(self.settings), '_telnyx_api_request', return_value={}) as send:
            webhook._consultation_event(self.child.id, event)
            send.assert_called_once()
            self.assertIn('v3%3Ahost', send.call_args.args[1])
            self.assertFalse(self.child.telnyx_forward_status)
            self.assertEqual(service.telnyx_consultation_status(payload), 'failed')

    def _host_controls(self):
        service, webhook, payload, event = self._hosted_pair()
        with patch.object(type(self.settings), '_telnyx_api_request', return_value={}):
            webhook._consultation_event(self.child.id, event)
            self.child.status = 'completed'
            webhook._consultation_event(self.child.id, dict(event, CallSid=self.parent.sid))
        cid = self.env['connect.telnyx.outgoing_callerid'].create({
            'number': '+12025550144', 'friendly_name': 'Outbound'})
        self.operator.write({'telnyx_external_transfer': True, 'telnyx_outgoing_callerid': cid.id})
        self.env.flush_all()
        if hasattr(self, 'registry_enter_test_mode'):
            self.registry_enter_test_mode()
        else:
            self.registry.enter_test_mode(self.env.cr)
            self.addCleanup(self.registry.leave_test_mode)
        self.roster = [{'call_sid': sid, 'conference_sid': 'room-1', 'status': 'connected',
                        'account_sid': 'test-account', 'muted': False} for sid in (self.parent.sid, 'v3:host')]
        self.guest = dict(self.roster[0], call_sid='v3:guest')
        self.request = self.startPatcher(patch.object(type(self.settings), '_telnyx_api_request'))
        self.request.return_value = {'participants': self.roster}
        return service, payload

    def test_control_access_and_conference_roster_do_not_expose_provider_keys(self):
        service, payload = self._host_controls()
        for change in ({'channel_sid': self.parent.sid}, {'code': 'wrong'}, {'extra': 1}):
            with self.assertRaises(AccessError):
                service.telnyx_conference_participants(dict(payload, **change))
        for user in [self.target.user, self.env.ref('base.user_admin')]:
            with self.assertRaises(AccessError):
                service.with_user(user).telnyx_conference_participants(payload)
        self.request.assert_not_called()
        result = service.telnyx_conference_participants(payload)
        self.assertEqual([p['key'] for p in result['participants']], ['host', 'caller'])
        self.assertTrue(result['canInvite'])
        self.assertNotIn('room-1', str(result))
        self.assertNotIn('v3:', str(result))
        self.assertNotIn(self.call.caller, str(result))
        self.operator.telnyx_host_conference = False
        with self.assertRaises(AccessError):
            service.telnyx_conference_participants(payload)
        self.request.assert_called_once()

    def test_refresh_recovers_a_missing_second_join_only_with_a_verified_roster(self):
        service, payload = self._host_controls()
        self.child.telnyx_consult_stage = 'uncertain'
        with self.assertRaises(AccessError):
            service.telnyx_conference_mute(payload, 'caller', True)
        self.request.return_value = {'participants': self.roster[:1]}
        with self.assertRaises(UserError):
            service.telnyx_conference_participants(payload)
        self.assertEqual(self.child.telnyx_consult_stage, 'uncertain')
        self.request.return_value = {'participants': self.roster}
        self.assertTrue(service.telnyx_conference_participants(payload)['canInvite'])
        self.assertEqual(self.child.telnyx_consult_stage, 'connected')
        self.assertTrue(all(c.args[0] == 'GET' for c in self.request.call_args_list))

    def test_completed_unknown_participant_still_blocks_commands(self):
        service, payload = self._host_controls()
        self.request.return_value = {'participants': self.roster + [dict(self.guest, status='completed')]}
        result = service.telnyx_conference_participants(payload)
        self.assertEqual(result['unidentified'], 1)
        self.assertFalse(result['canInvite'])
        with self.assertRaises(UserError):
            service.telnyx_conference_mute(payload, 'caller', True)
        self.assertTrue(all(c.args[0] == 'GET' for c in self.request.call_args_list))

    def test_control_rechecks_participant_before_mute_and_checks_response(self):
        service, payload = self._host_controls()
        for key, mute in [('host', True), ('v3:parent', False), ('caller', 1)]:
            with self.assertRaises(AccessError):
                service.telnyx_conference_mute(payload, key, mute)
        self.request.assert_not_called()
        for result in [{'participants': []}, {'participants': self.roster * 2},
                       {'participants': self.roster, 'next_page_uri': 'another'},
                       {'participants': self.roster, 'previous_page_uri': 'earlier'},
                       {'participants': self.roster, 'errors': ['partial']},
                       {'participants': [dict(self.roster[0], account_sid='another'), self.roster[1]]},
                       {'participants': [dict(self.roster[0], conference_sid='foreign'), self.roster[1]]},
                       {'participants': [self.guest] + self.roster}]:
            self.request.return_value = result
            with self.assertRaises(UserError):
                service.telnyx_conference_mute(payload, 'caller', True)
        self.assertTrue(all(c.args[0] == 'GET' for c in self.request.call_args_list))
        roster = {'participants': self.roster}
        self.request.side_effect = [roster, dict(self.guest, muted=True), roster, dict(self.roster[0], muted=True)]
        self.assertFalse(service.telnyx_conference_mute(payload, 'caller', True))
        self.assertTrue(service.telnyx_conference_mute(payload, 'caller', True))
        command = self.request.call_args
        self.assertTrue(command.args[1].endswith('/Participants/v3%3Aparent'))
        self.assertEqual(command.kwargs['payload'], {'Muted': 'true'})
        self.assertTrue(command.kwargs['form'])

    def test_error_prevents_confirmation_of_mute_or_guest_invitation(self):
        service, payload = self._host_controls()
        roster = {'participants': self.roster}
        self.request.side_effect = [roster, dict(self.roster[0], muted=True, errors=['rejected']),
                                    roster, dict(self.guest, error='rejected')]
        self.assertFalse(service.telnyx_conference_mute(payload, 'caller', True))
        self.assertFalse(service.telnyx_conference_invite(payload, '+12025550188'))
        self.child.invalidate_recordset()
        self.assertFalse(self.child.telnyx_guests[0].get('sid'))
        self.assertEqual([c.args[0] for c in self.request.call_args_list], ['GET', 'POST', 'GET', 'POST'])

    def test_guest_calls_are_bounded_masked_and_never_automatically_repeated(self):
        service, payload = self._host_controls()
        self.operator.telnyx_external_transfer = False
        self.env.flush_all()
        with self.assertRaises(AccessError):
            service.telnyx_conference_invite(payload, '+12025550188')
        self.operator.telnyx_external_transfer = True
        self.env.flush_all()
        for number in ['8250', '+1', self.parent.caller, self.parent.called, '+12025550144']:
            with self.assertRaises(UserError):
                service.telnyx_conference_invite(payload, number)
        self.request.assert_not_called()
        numbers = ['+1202555018%d' % index for index in range(4)]
        roster = {'participants': self.roster}
        for index, number in enumerate(numbers):
            self.request.side_effect = [roster, dict(self.guest, call_sid='v3:guest%d' % index)]
            self.assertTrue(service.telnyx_conference_invite(payload, number))
            command = self.request.call_args
            self.assertEqual(command.args[0], 'POST')
            self.assertEqual(command.kwargs['payload']['To'], number)
            self.assertEqual(command.kwargs['payload']['From'], '+12025550144')
            self.assertEqual(command.kwargs['payload']['EndConferenceOnExit'], 'false')
            self.assertEqual(command.kwargs['payload']['Label'], command.kwargs['idempotency_key'])
            self.assertTrue(command.kwargs['form'])
            with self.assertRaises(UserError):
                service.telnyx_conference_invite(payload, number)
        with self.assertRaises(UserError):
            service.telnyx_conference_invite(payload, '+12025550185')
        self.child.invalidate_recordset()
        self.assertNotIn(numbers[0], str(self.child.telnyx_guests))
        self.request.side_effect = [roster]
        result = service.telnyx_conference_participants(payload)
        self.assertFalse(result['canInvite'])
        self.assertEqual(result['participants'][2]['suffix'], '0180')

    def test_lost_dial_reply_recovers_by_label_and_never_dials_twice(self):
        service, payload = self._host_controls()
        number = '+12025550180'
        self.request.side_effect = [{'participants': self.roster}, UserError('Timeout')]
        self.assertFalse(service.telnyx_conference_invite(payload, number))
        label = self.request.call_args.kwargs['payload']['Label']
        with self.assertRaises(UserError):
            service.telnyx_conference_invite(payload, number)
        self.child.invalidate_recordset()
        roster = {'participants': self.roster + [self.guest]}
        self.request.side_effect = [roster, self.guest]
        result = service.telnyx_conference_participants(payload)
        self.assertEqual(self.request.call_args.args[0], 'GET')
        self.assertTrue(self.request.call_args.args[1].endswith('/' + label))
        self.assertEqual(result['participants'][2]['status'], 'connected')
        self.assertEqual(len([c for c in self.request.call_args_list if c.args[0] == 'POST']), 1)
        self.request.side_effect = [roster, dict(self.guest, muted=True)]
        self.assertTrue(service.telnyx_conference_mute(payload, label, True))
        self.assertTrue(self.request.call_args.args[1].endswith('/v3%3Aguest'))

    def _prepare_pair(self):
        from ..models.queue_agent import SIGNED_DOMAIN
        self.settings.set_param('telnyx_verify_requests', True)
        service = self.channels.with_user(self.operator.user)
        webhook = self.channels.with_user(self.env.ref('connect.user_connect_webhook')).with_context(
            telnyx_signed_domain=SIGNED_DOMAIN)
        payload = {'channel_sid': self.child.sid, 'number': '8250'}
        payload['code'] = service.telnyx_prepare_consultation(payload)
        data = {'Caller': self.operator._telnyx_credential_uri(self.operator.telnyx_client_username),
                'Direction': 'inbound', 'CallSid': 'v3:consult', 'CallStatus': 'in-progress',
                'To': f"sip:{payload['code']}@{self.domain.domain_name}"}
        return service, webhook, payload, data

    def _connected_pair(self):
        service, webhook, payload, data = self._prepare_pair()
        result = webhook._dial_consultation(payload['code'], self.domain.subdomain, data)
        self.assertIn(self.target.telnyx_client_username, result)
        parent = self.child.telnyx_consult_parent
        self.assertEqual(parent.caller_pbx_user, self.operator)
        self.assertEqual(parent.call, self.call.telnyx_consultation_id)
        self.assertEqual(parent.called, '8250')
        peer = self.channels.create({
            'call': parent.call.id, 'parent_channel': parent.id, 'sid': 'v3:peer',
            'status': 'in-progress', 'called_pbx_user': self.target.id})
        return service, webhook, payload, peer

    def test_consultation_bound_to_browser_leg_and_domain(self):
        service, webhook, payload, data = self._prepare_pair()
        code = payload['code']
        self.assertRegex(code, r'^\*97\*[0-9]{15}$')
        self.assertNotIn('<Dial', self.channels._dial_consultation(code, self.domain.subdomain, data))
        self.assertNotIn('<Dial', webhook._dial_consultation(code, 'another', data))
        for values in ({'Caller': 'sip:other@sip.telnyx.com'}, {'ParentCallSid': 'v3:other'},
                       {'Direction': 'outbound'}):
            self.assertNotIn('<Dial', webhook._dial_consultation(code, self.domain.subdomain, dict(data, **values)))
        with self.assertRaises(AccessError):
            service.with_user(self.target.user).telnyx_consultation_status(payload)
        with self.assertRaises(AccessError):
            service.telnyx_consultation_status(dict(payload, code='expired'))
        self.assertIn('<Dial', webhook._dial_consultation(code, self.domain.subdomain, data))
        self.assertNotIn('<Dial', webhook._dial_consultation(code, self.domain.subdomain, data))
        self.assertEqual(service.telnyx_consultation_status(payload), 'dialing')
        with self.assertRaises(UserError):
            service.telnyx_complete_consultation(payload)

    def test_consultation_requires_two_confirmed_participants(self):
        service, webhook, payload, peer = self._connected_pair()
        self.assertEqual(service.telnyx_consultation_status(payload), 'ready')
        with patch.object(type(self.settings), '_telnyx_api_request', return_value={'status': 'accepted'}) as send:
            self.assertTrue(service.telnyx_complete_consultation(payload))
            with self.assertRaises(UserError):
                service.telnyx_complete_consultation(payload)
            self.assertEqual(send.call_count, 1)
            self.assertIn('v3%3Apeer', send.call_args.args[1])
            conf = ElementTree.fromstring(send.call_args.kwargs['payload']['Texml']).find('Dial/Conference')
            self.assertEqual(conf.get('maxParticipants'), '2')
            self.assertEqual(conf.get('endConferenceOnExit'), 'true')
            self.assertEqual(conf.get('startConferenceOnEnter'), 'false')
            self.assertEqual(service.telnyx_consultation_status(payload), 'waiting')
            event = {'FriendlyName': conf.text, 'StatusCallbackEvent': 'participant-join', 'CallSid': peer.sid}
            self.channels._consultation_event(self.child.id, event)
            webhook._consultation_event(self.child.id, dict(event, FriendlyName='wrong'))
            webhook._consultation_event(self.child.id, dict(event, CallSid=self.parent.sid))
            self.assertEqual(send.call_count, 1)
            webhook._consultation_event(self.child.id, event)
            webhook._consultation_event(self.child.id, event)
            self.assertEqual(send.call_count, 2)
            self.assertIn('v3%3Aparent', send.call_args.args[1])
            self.assertIn(conf.text, send.call_args.kwargs['payload']['Texml'])
            self.assertEqual(service.telnyx_consultation_status(payload), 'joining')
            webhook._consultation_event(self.child.id, dict(event, CallSid=self.parent.sid))
            self.assertEqual(service.telnyx_consultation_status(payload), 'connected')
            self.assertEqual(self.child.telnyx_forward_status, 'answered')
            webhook._consultation_event(self.child.id, dict(event, StatusCallbackEvent='participant-leave'))
            webhook._consultation_event(self.child.id, event)
            self.assertEqual(send.call_count, 2)
            self.assertEqual(service.telnyx_consultation_status(payload), 'ended')

    def test_consultation_abort_on_hangup_or_missing_event(self):
        service, webhook, payload, peer = self._connected_pair()
        with patch.object(type(self.settings), '_telnyx_api_request', side_effect=UserError('timeout')) as send:
            self.assertTrue(service.telnyx_complete_consultation(payload))
            self.child.telnyx_consult_deadline = fields.Datetime.now() - timedelta(seconds=1)
            self.channels._expire_telnyx_consultations()
            self.assertEqual(send.call_count, 2)
            self.assertIn('v3%3Apeer', send.call_args.args[1])
            self.assertIn('<Hangup', send.call_args.kwargs['payload']['Texml'])
            self.assertEqual(service.telnyx_consultation_status(payload), 'failed')
            webhook._consultation_event(self.child.id, {
                'FriendlyName': self.child.telnyx_consult_room, 'CallSid': peer.sid,
                'StatusCallbackEvent': 'participant-join'})
            self.assertEqual(send.call_count, 2)

    def test_consultation_not_ready_for_a_different_or_ended_target(self):
        service, webhook, payload, peer = self._connected_pair()
        peer.called_pbx_user = self.operator
        self.assertEqual(service.telnyx_consultation_status(payload), 'dialing')
        peer.called_pbx_user = self.target
        peer.status = 'completed'
        with self.assertRaises(UserError):
            service.telnyx_complete_consultation(payload)

    def _check_consultation_recording(self, initial, changed):
        _, webhook, payload, data = self._prepare_pair()
        self.settings.set_param('telnyx_recording_policy', 'mandatory')
        self.settings.set_param('telnyx_recording_redaction', initial)
        self.parent._telnyx_capture_leg({})
        self.settings.set_param('telnyx_recording_redaction', changed)
        self.settings.set_param('telnyx_recording_policy', 'off')
        if initial == 'off':
            webhook.env['connect.call']._on_telnyx_call_status(dict(data, CallStatus='initiated'))
        xml = webhook._dial_consultation(payload['code'], self.domain.subdomain, data)
        dial = ElementTree.fromstring(xml).find('Dial')
        self.assertTrue(dial.get('record'))
        scope = initial if initial != 'off' else False
        self.assertEqual(dial.get('recordingRedaction') or False, scope)
        leg = self.child.telnyx_consult_parent
        self.assertEqual(leg.telnyx_capture_policy, 'mandatory')
        webhook.env['connect.recording']._on_telnyx_recording_status({
            'CallSid': leg.sid, 'RecordingSid': 'consult-segment', 'RecordingStatus': 'completed'})
        recording = leg.call.recording_ids.ensure_one()
        self.assertEqual(recording.telnyx_redaction_scope, scope)
        if scope:
            self.assertEqual(recording._telnyx_analysis_mode(), 'off')
            self.assertFalse(recording._archive_eligible())

    def test_consultation_keeps_original_redaction(self):
        self._check_consultation_recording('pci', 'off')

    def test_consultation_does_not_mark_unfiltered_audio(self):
        self._check_consultation_recording('off', 'pci')

    def test_transfer_and_conference_preserve_initial_recording_policy(self):
        cid = self.env['connect.telnyx.outgoing_callerid'].create({
            'number': '+12025550144', 'friendly_name': 'Outbound'})
        self.operator.write({'telnyx_external_transfer': True, 'telnyx_outgoing_callerid': cid.id})
        for initial, changed in [('mandatory', 'off'), ('off', 'mandatory')]:
            self.parent.telnyx_capture_policy = initial
            self.child.telnyx_capture_policy = initial
            self.settings.set_param('telnyx_recording_policy', changed)
            for response, path in [(self.child._telnyx_transfer_dial(self.target), 'Dial'),
                                   (self.child._external_transfer_dial('+12025550148'), 'Dial'),
                                   (self.child._conference_texml(False), 'Dial/Conference')]:
                verb = ElementTree.fromstring(str(response)).find(path)
                self.assertEqual(bool(verb.get('record')), initial == 'mandatory')
            self.assertEqual(self.child._telnyx_capture_snapshot()['state'],
                             'automatic' if initial == 'mandatory' else 'off')

    def test_external_forward_requires_permission_and_owned_caller_id(self):
        cid = self.env['connect.telnyx.outgoing_callerid'].create({
            'number': '+12025550144', 'friendly_name': 'Outbound'})
        user = self.operator.with_user(self.operator.user)
        self.assertFalse(user.telnyx_transfer_contacts('Test'))
        self.operator.write({'telnyx_external_transfer': True, 'telnyx_outgoing_callerid': cid.id})
        contact = self.env['res.partner'].create({'name': 'Transfer Contact 42', 'phone': '+12025550148'})
        self.assertIn(contact.id, [p['id'] for p in user.telnyx_transfer_contacts('Transfer Contact 42')])
        self.assertIn(contact.id, [p['id'] for p in user.telnyx_transfer_contacts('+1 (202) 555-0148')])
        self.env['connect.telnyx.number'].with_context(skip_telnyx_sync=True).create({
            'phone_number': '+12025550166', 'active': False})
        with patch.object(type(self.settings), '_telnyx_api_request', return_value={'status': 'accepted'}) as send:
            for number in (cid.number, '+1800invalid', '+1202&s=3', '+12025550166'):
                with self.assertRaises(UserError):
                    self.transfer(number)
            self.transfer('+12025550148')
            dial = ElementTree.fromstring(send.call_args.kwargs['payload']['Texml']).find('Dial')
            self.assertEqual(dial.findtext('Number'), '+12025550148')
            self.assertEqual(dial.get('callerId'), cid.number)
            send.assert_called_once()
        self.assertFalse(self.call.routing_company_id or self.call.partner)
        event = {'CallSid': 'v3:external', 'ParentCallSid': self.parent.sid,
                 'Direction': 'outbound-dial', 'From': cid.number, 'To': contact.phone}
        for status in ('initiated', 'in-progress', 'completed'):
            self.call._on_telnyx_call_status(dict(event, CallStatus=status))
            self.assertFalse(self.call.partner)
        leg = self.call.channels.filtered(lambda channel: channel.sid == event['CallSid'])
        self.assertEqual(leg.called, contact.phone)
        self.assertFalse(leg.partner)
        recordings = self.env['connect.recording']
        with patch.object(type(recordings), '_queue_telnyx_archive'):
            recordings._on_telnyx_recording_status({
                'CallSid': leg.sid, 'RecordingSid': 'v3:external-recording', 'RecordingStatus': 'completed'})
        self.assertTrue(self.call.recording_ids)
        self.assertFalse(self.call.recording_ids.partner)

    def test_multiple_consultations_keep_history_and_ignore_old_end(self):
        from ..models.utils import format_telnyx_debug_payload
        service, webhook, payload, data = self._prepare_pair()
        self.assertNotIn(payload['code'], format_telnyx_debug_payload(data))
        self.assertFalse(self.channels._map_telnyx_params(data)['to'])
        self.target.telnyx_dnd_until = fields.Datetime.now() + timedelta(days=1)
        self.assertIn('<Hangup', webhook._dial_consultation(payload['code'], self.domain.subdomain, data))
        first = self.call.telnyx_consultation_id
        self.assertEqual(first.called, '8250')
        self.assertEqual(first.telnyx_route_reason, 'busy')
        self.assertEqual(first.telnyx_consult_source, self.call)
        finished = dict(data, CallStatus='completed')
        self.call._on_telnyx_call_status(finished)
        self.assertEqual(first.telnyx_result, 'busy')
        self.target.telnyx_dnd_until = False
        service, webhook, payload, second = self._prepare_pair()
        second['CallSid'] = 'v3:retry'
        self.assertIn('<Dial', webhook._dial_consultation(payload['code'], self.domain.subdomain, second))
        self.assertEqual(self.call.telnyx_consultation_ids, first | self.call.telnyx_consultation_id)
        self.call._on_telnyx_call_status(finished)
        self.assertEqual(service.telnyx_consultation_status(payload), 'dialing')
        self.call._on_telnyx_call_status(dict(second, CallStatus='completed'))
        self.assertEqual(service.telnyx_consultation_status(payload), 'canceled')
        self.assertEqual(self.call.status, 'in-progress')

    def test_unreachable_consultation_has_real_extension(self):
        service, webhook, payload, data = self._prepare_pair()
        with patch.object(type(self.channels), '_telnyx_transfer_dial', return_value=None):
            self.assertIn('<Hangup', webhook._dial_consultation(payload['code'], self.domain.subdomain, data))
        self.call._on_telnyx_call_status(dict(data, CallStatus='completed'))
        attempt = self.call.telnyx_consultation_ids
        self.assertEqual(attempt.called, '8250')
        self.assertEqual(attempt.telnyx_result, 'unreachable')
        self.assertEqual(service.telnyx_consultation_status(payload), 'failed')

    def test_consultation_destination_survives_an_earlier_status_event(self):
        _, webhook, payload, data = self._prepare_pair()
        for status in ('initiated', 'in-progress'):
            webhook.env['connect.call']._on_telnyx_call_status(dict(data, CallStatus=status))
        # The routing request can still report the previous progress.
        xml = webhook._dial_consultation(payload['code'], self.domain.subdomain, dict(data, CallStatus='ringing'))
        self.assertIn(self.target.telnyx_client_username, xml)
        attempt = self.call.telnyx_consultation_ids.ensure_one()
        self.assertEqual(attempt.called, '8250')
        self.assertEqual(attempt.channels.called, '8250')

    def _waiting_for_caller(self):
        service, webhook, payload, peer = self._connected_pair()
        event = {'FriendlyName': '', 'CallSid': peer.sid,
                 'StatusCallbackEvent': 'participant-join', 'ConferenceSid': 'conf-19'}
        with patch.object(type(self.settings), '_telnyx_api_request', return_value={}):
            service.telnyx_complete_consultation(payload)
            event['FriendlyName'] = self.child.telnyx_consult_room
            webhook._consultation_event(self.child.id, event)
            webhook._consultation_event(self.child.id, dict(event, ConferenceSid='wrong', CallSid=self.parent.sid))
        self.assertEqual(service.telnyx_consultation_status(payload), 'joining')
        self.child.telnyx_consult_deadline = fields.Datetime.now() - timedelta(seconds=1)
        return service, webhook, payload, peer, event

    def test_missing_join_verified_connect_does_not_hang_up(self):
        service, webhook, payload, peer, event = self._waiting_for_caller()
        parties = [{'account_sid': 'test-account', 'conference_sid': 'conf-19',
                    'call_sid': ch.sid, 'status': 'connected'}
                   for ch in [peer, self.parent]]
        with patch.object(type(self.settings), '_telnyx_api_request',
                          return_value={'participants': parties}) as send:
            self.assertEqual(service.telnyx_consultation_status(payload), 'connected')
            send.assert_called_once()
            self.assertEqual(send.call_args.args[0], 'GET')
            self.assertIn('/Conferences/conf-19/Participants', send.call_args.args[1])
            self.assertEqual(self.child.telnyx_forward_status, 'answered')

    def test_partial_roster_cannot_disconnect_consultation_peer(self):
        service, webhook, payload, peer, event = self._waiting_for_caller()
        member = {'account_sid': 'test-account', 'conference_sid': 'conf-19',
                  'call_sid': peer.sid, 'status': 'connected'}
        for result in ({'participants': [member], 'next_page_uri': '/page2'},
                       {'participants': [member], 'previous_page_uri': '/page1'},
                       {'participants': [member], 'errors': ['partial']}):
            self.child.telnyx_consult_deadline = fields.Datetime.now() - timedelta(seconds=1)
            with patch.object(type(self.settings), '_telnyx_api_request', return_value=result) as send:
                self.channels._expire_telnyx_consultations()
                self.assertEqual([c.args[0] for c in send.call_args_list], ['GET'])
        self.assertEqual(service.telnyx_consultation_status(payload), 'uncertain')
        webhook._consultation_event(self.child.id, dict(event, CallSid=self.parent.sid))
        self.assertEqual(service.telnyx_consultation_status(payload), 'connected')

    def test_roster_with_singular_error_never_disconnects_the_peer(self):
        service, _, payload, peer, _ = self._waiting_for_caller()
        member = {'account_sid': 'test-account', 'conference_sid': 'conf-19',
                  'call_sid': peer.sid, 'status': 'connected'}
        with patch.object(type(self.settings), '_telnyx_api_request',
                          return_value={'participants': [member], 'error': 'incomplete'}) as send:
            self.assertEqual(service.telnyx_consultation_status(payload), 'joining')
            self.assertEqual([c.args[0] for c in send.call_args_list], ['GET'])
        self.assertGreater(self.child.telnyx_consult_deadline, fields.Datetime.now())

    def test_malformed_conference_participants_retry_without_disconnect(self):
        service, _, payload, peer, _ = self._waiting_for_caller()
        member = {'account_sid': 'test-account', 'conference_sid': 'conf-19',
                  'call_sid': peer.sid, 'status': 'connected'}
        for members in ([None], [dict(member, call_sid=['invalid'])]):
            self.child.telnyx_consult_deadline = fields.Datetime.now() - timedelta(seconds=1)
            with patch.object(type(self.settings), '_telnyx_api_request', return_value={'participants': members}) as send:
                self.channels._expire_telnyx_consultations()
                self.assertEqual([c.args[0] for c in send.call_args_list], ['GET'])
        self.assertEqual(service.telnyx_consultation_status(payload), 'joining')

    def test_different_account_cannot_disconnect_the_peer(self):
        service, _, payload, peer, _ = self._waiting_for_caller()
        member = {'account_sid': 'another', 'conference_sid': 'conf-19', 'call_sid': peer.sid,
                  'status': 'connected'}
        with patch.object(type(self.settings), '_telnyx_api_request',
                          return_value={'participants': [member]}) as send:
            self.assertEqual(service.telnyx_consultation_status(payload), 'joining')
            self.assertEqual([c.args[0] for c in send.call_args_list], ['GET'])
        self.assertGreater(self.child.telnyx_consult_deadline, fields.Datetime.now())

    def test_incomplete_room_releases_only_confirmed_lone_participant(self):
        service, webhook, payload, peer, event = self._waiting_for_caller()
        parties = [{'account_sid': 'test-account', 'conference_sid': 'conf-19',
                    'call_sid': peer.sid, 'status': 'connected'}]
        with patch.object(type(self.settings), '_telnyx_api_request',
                          return_value={'participants': parties}) as send:
            self.assertEqual(service.telnyx_consultation_status(payload), 'failed')
            self.assertEqual(send.call_count, 2)
            self.assertIn('v3%3Apeer', send.call_args.args[1])
            self.assertIn('<Hangup', send.call_args.kwargs['payload']['Texml'])

    def test_uncertain_handoff_preserves_legs_and_accepts_late_confirmation(self):
        service, webhook, payload, peer, event = self._waiting_for_caller()
        with patch.object(type(self.settings), '_telnyx_api_request', side_effect=UserError('timeout')) as send:
            for _ in range(3):
                self.child.telnyx_consult_deadline = fields.Datetime.now() - timedelta(seconds=1)
                self.channels._expire_telnyx_consultations()
            self.assertEqual(service.telnyx_consultation_status(payload), 'uncertain')
            self.assertEqual([c.args[0] for c in send.call_args_list], ['GET'] * 3)
            webhook._consultation_event(self.child.id, dict(event, CallSid=self.parent.sid))
            self.assertEqual(service.telnyx_consultation_status(payload), 'connected')

    def test_recipient_sees_the_party_on_the_line(self):
        self.env['connect.telnyx.exten'].create({
            'number': '8251', 'dst': f'connect.user,{self.operator.id}'})
        third = self._create_web_phone_user('tnx_third')
        self.env['connect.telnyx.exten'].create({'number': '8252', 'dst': f'connect.user,{third.id}'})

        def shown(**kwargs):
            dial = ElementTree.fromstring(str(self.child._telnyx_transfer_dial(self.target, **kwargs))).find('Dial')
            return dial.get('callerId'), dial.findtext('Sip').partition('?')[2], dial.get('fromDisplayName')

        with patch.object(type(self.target), '_telnyx_registration_status', return_value={'registered': True}):
            self.assertEqual(shown(), ('+12025550129', 'X-From=%2B12025550129', None))
            self.assertEqual(shown(consulting=True), ('8251', 'X-From=%2B12025550129', 'Ext 8251'))
            self.parent.write({'caller': '8252', 'caller_pbx_user': third.id})
            self.assertEqual(shown(), ('8252', 'X-From=8252', 'Ext 8252'))
            self.assertEqual(shown(returning=True), ('8252', 'X-From=8252', 'Ext 8252'))
