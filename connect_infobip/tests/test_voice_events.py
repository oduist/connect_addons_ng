# -*- coding: utf-8 -*-
"""Event-driven voice machine tests: param mapping, inbound routing,
idempotency guards, ring-step advance (ADR-036). All HTTP is mocked."""
from unittest.mock import patch

import requests
from jinja2.exceptions import SecurityError
from psycopg2.extensions import TransactionRollbackError

from odoo.addons.connect import compat
from odoo.sql_db import db_connect
from odoo.tests import tagged

from ..controllers.infobip_webhooks import ConnectInfobipController
from .common import InfobipTestCommon, call_log_event, make_response

REQUESTS_PATH = 'odoo.addons.connect_infobip.models.settings.requests.request'


def call_received_event(call_id='call-1', from_='15550002222',
                        to='15550001111', endpoint=None, custom=None):
    call = {
        'id': call_id,
        'direction': 'INBOUND',
        'from': from_,
        'to': to,
        'endpoint': endpoint or {'type': 'PHONE', 'phoneNumber': from_},
    }
    if custom:
        call['customData'] = custom
    return {
        'callId': call_id,
        'timestamp': '2026-07-11T10:00:00.000Z',
        'type': 'CALL_RECEIVED',
        'properties': {'call': call},
    }


def call_status_event(call_id, etype, direction='INBOUND', duration=0,
                      error_name=None, custom=None, timestamp=None):
    call = {
        'id': call_id,
        'direction': direction,
        'duration': duration,
    }
    if custom:
        call['customData'] = custom
    event = {
        'callId': call_id,
        'timestamp': timestamp or '2026-07-11T10:01:00.000Z',
        'type': etype,
        'properties': {'call': call},
    }
    if error_name:
        event['properties']['errorCode'] = {'name': error_name}
    return event


@tagged('at_install', '-post_install')
class TestInfobipVoiceEvents(InfobipTestCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.connect_user = cls._create_connect_user(
            'ib_voiceuser1', infobip_webrtc_enabled=True,
            infobip_identity='ib-voiceuser1')
        cls.number = cls.env['connect.infobip.number'].with_context(
            skip_infobip_sync=True).create({
                'phone_number': '+15550001111',
                'number_key': 'NK1',
                'capabilities': 'SMS,VOICE',
                'destination': 'user',
                'user': cls.connect_user.id,
            })

    def test_map_inbound_params(self):
        params = self.env['connect.channel']._map_infobip_params(
            call_received_event())
        self.assertEqual(params['sid'], 'call-1')
        self.assertEqual(params['technical_direction'], 'inbound')
        self.assertEqual(params['status'], 'ringing')
        self.assertEqual(params['caller'], '+15550002222')
        self.assertEqual(params['to'], '+15550001111')
        self.assertNotIn('duration', params)

    def test_foreign_caller_is_matched_with_the_contact(self):
        # Infobip sends numbers without the plus.
        self.env.company.country_id = self.env.ref('base.us')
        partner = self.env['res.partner'].create({
            'name': 'Foreign customer', 'phone': '+41446681800'})
        with patch(REQUESTS_PATH, return_value=make_response(json_data={'id': 'dlg-1'})):
            self.env['connect.call']._on_infobip_voice_event(
                call_received_event(from_='41446681800'), 'received')
        channel = self.env['connect.channel'].search([('sid', '=', 'call-1')])
        self.assertEqual(channel.partner, partner)
        self.assertEqual(channel.call.caller, '+41446681800')

    def test_map_keeps_short_and_web_phone_numbers(self):
        Channel = self.env['connect.channel']
        params = Channel._map_infobip_params(call_received_event(from_='8201'))
        self.assertEqual(params['caller'], '8201')
        event = call_status_event('call-2', 'CALL_RINGING', direction='OUTBOUND')
        event['properties']['call'].update({
            'from': '12345678', 'endpoint': {'type': 'WEBRTC', 'identity': 'ib-voiceuser1'}})
        params = Channel._map_infobip_params(event)
        self.assertEqual(params['caller'], '12345678')
        self.assertEqual(params['called'], 'client:ib-voiceuser1@infobip')

    def test_events_of_one_conversation_share_a_lock(self):
        key = ConnectInfobipController._voice_lock_key
        for event in (
                call_received_event(),
                call_log_event('child-1', 'CALL_FAILED', customData={'parent_sid': 'call-1'}),
                {'type': 'CALL_FINISHED', 'properties': {'callLog': {'callId': 'call-1'}}},
                {'type': 'DIALOG_FAILED', 'dialogId': 'dlg-1',
                 'properties': {'dialog': {'id': 'dlg-1', 'parentCallId': 'call-1'}}},
                {'type': 'SAY_FINISHED', 'callId': 'call-1', 'call': 'call-1'}):
            self.assertEqual(key(event), 'call-1')

    def test_map_failed_codes(self):
        event = call_status_event('call-9', 'CALL_FAILED',
                                  error_name='NO_ANSWER')
        params = self.env['connect.channel']._map_infobip_params(event)
        self.assertEqual(params['status'], 'no-answer')
        event = call_status_event('call-9', 'CALL_FAILED', error_name='BUSY')
        params = self.env['connect.channel']._map_infobip_params(event)
        self.assertEqual(params['status'], 'busy')

    def test_map_outbound_custom_data(self):
        event = call_status_event(
            'call-2', 'CALL_RINGING', direction='OUTBOUND',
            custom={'parent_sid': 'call-1', 'technical_direction':
                    'outbound-dial', 'called_pbx_user_id': '7'})
        params = self.env['connect.channel']._map_infobip_params(event)
        self.assertEqual(params['technical_direction'], 'outbound-dial')
        self.assertEqual(params['parent_sid'], 'call-1')
        self.assertEqual(params['called_pbx_user_id'], 7)

    def test_map_ignores_non_status_events(self):
        params = self.env['connect.channel']._map_infobip_params(
            {'callId': 'call-1', 'type': 'SAY_FINISHED'})
        self.assertIsNone(params)

    def test_inbound_call_rings_user(self):
        with patch(REQUESTS_PATH) as mock_request:
            mock_request.return_value = make_response(
                json_data={'id': 'dlg-1', 'childCallId': 'child-1'},
                content=b'{"id": "dlg-1"}')
            self.env['connect.call']._on_infobip_voice_event(
                call_received_event(), 'received')
        channel = self.env['connect.channel'].search(
            [('sid', '=', 'call-1')], limit=1)
        self.assertTrue(channel)
        self.assertTrue(channel.call)
        self.assertEqual(channel.call.direction, 'incoming')
        self.assertEqual(channel.infobip_dialog_id, 'dlg-1')
        self.assertEqual(channel.infobip_route_user, self.connect_user)
        child = self.env['connect.channel'].search(
            [('sid', '=', 'child-1')], limit=1)
        self.assertTrue(child)
        self.assertEqual(child.parent_channel, channel)
        self.assertEqual(child.call, channel.call)
        # The dialog child request dialed the user's WebRTC identity with
        # the platform-side ring timeout.
        args, kwargs = mock_request.call_args
        self.assertIn('/calls/1/dialogs', args[1])
        child_request = kwargs['json']['childCallRequest']
        self.assertEqual(child_request['endpoint']['type'], 'WEBRTC')
        self.assertEqual(
            child_request['endpoint']['identity'], 'ib-voiceuser1')
        self.assertEqual(
            child_request['connectTimeout'],
            self.connect_user.infobip_client_ring_timeout)

    def test_ring_exhausted_says_and_hangs_up(self):
        with patch(REQUESTS_PATH) as mock_request:
            mock_request.return_value = make_response(
                json_data={'id': 'dlg-1', 'childCallId': 'child-1'},
                content=b'{"id": "dlg-1"}')
            self.env['connect.call']._on_infobip_voice_event(
                call_received_event(), 'received')
            # The only ring step fails -> exhausted -> answer the caller
            # to play the apology.
            self.env['connect.call']._on_infobip_voice_event(
                call_status_event(
                    'child-1', 'CALL_FAILED', direction='OUTBOUND',
                    error_name='NO_ANSWER',
                    custom={'parent_sid': 'call-1', 'route_step': '0',
                            'technical_direction': 'outbound-dial'}),
                'event')
        channel = self.env['connect.channel'].search(
            [('sid', '=', 'call-1')], limit=1)
        self.assertEqual(channel.infobip_route_step, 1)
        self.assertTrue(channel.infobip_pending_say)
        called_urls = [c.args[1] for c in mock_request.call_args_list]
        self.assertTrue(any(
            u.endswith('/calls/1/calls/call-1/answer') for u in called_urls))
        # A benign NO_ANSWER never marks the call as errored.
        self.assertFalse(channel.call.has_error)

    def test_ring_exhausted_voicemail_prompt_language(self):
        """The user's prompt language is persisted on the channel and sent
        with the flushed /say request (ADR-037)."""
        self.connect_user.write({
            'voicemail_enabled': True,
            'voicemail_prompt': 'Deixe uma mensagem.',
            'language': 'pt-BR',
        })
        with patch(REQUESTS_PATH) as mock_request:
            mock_request.return_value = make_response(
                json_data={'id': 'dlg-1', 'childCallId': 'child-1'},
                content=b'{"id": "dlg-1"}')
            self.env['connect.call']._on_infobip_voice_event(
                call_received_event(), 'received')
            self.env['connect.call']._on_infobip_voice_event(
                call_status_event(
                    'child-1', 'CALL_FAILED', direction='OUTBOUND',
                    error_name='NO_ANSWER',
                    custom={'parent_sid': 'call-1', 'route_step': '0',
                            'technical_direction': 'outbound-dial'}),
                'event')
        channel = self.env['connect.channel'].search(
            [('sid', '=', 'call-1')], limit=1)
        self.assertEqual(channel.infobip_pending_say, 'Deixe uma mensagem.')
        self.assertEqual(channel.infobip_pending_say_language, 'pt-br')
        with patch(REQUESTS_PATH) as mock_request:
            mock_request.return_value = make_response()
            channel._infobip_flush_pending_say()
        args, kwargs = mock_request.call_args
        self.assertTrue(args[1].endswith('/calls/1/calls/call-1/say'))
        self.assertEqual(
            kwargs['json'],
            {'text': 'Deixe uma mensagem.', 'language': 'pt-br'})

    def test_infobip_say_language_mapping(self):
        """Regional codes Infobip distinguishes are mapped; the rest fall
        back to the base subtag."""
        self.connect_user.language = 'en-GB'
        self.assertEqual(self.connect_user.infobip_say_language(), 'en-gb')
        # Infobip has no plain 'pt'.
        self.connect_user.language = 'pt-PT'
        self.assertEqual(self.connect_user.infobip_say_language(), 'pt-pt')
        self.connect_user.language = 'uk-UA'
        self.assertEqual(self.connect_user.infobip_say_language(), 'uk')
        self.connect_user.language = 'en-US'
        self.assertEqual(self.connect_user.infobip_say_language(), 'en')

    def test_terminal_status_not_downgraded(self):
        self.env['connect.call']._on_infobip_voice_event(
            call_status_event('call-5', 'CALL_FINISHED', duration=42),
            'event')
        channel = self.env['connect.channel'].search(
            [('sid', '=', 'call-5')], limit=1)
        self.assertEqual(channel.status, 'completed')
        self.assertEqual(channel.duration, 42)
        # A late RINGING replay must not resurrect the ended leg.
        self.env['connect.call']._on_infobip_voice_event(
            call_status_event('call-5', 'CALL_RINGING',
                              timestamp='2026-07-11T09:59:00.000Z'),
            'event')
        channel = self.env['connect.channel'].search(
            [('sid', '=', 'call-5')], limit=1)
        self.assertEqual(channel.status, 'completed')

    def test_unknown_event_is_ignored(self):
        result = self.env['connect.call']._on_infobip_voice_event(
            {'type': 'SOMETHING_NEW', 'callId': 'call-x'}, 'event')
        self.assertTrue(result)

    def test_webphone_internal_dial_rings_exten_user(self):
        target = self._create_connect_user(
            'ib_voiceuser2', infobip_webrtc_enabled=True,
            infobip_identity='ib-voiceuser2')
        self.env['connect.infobip.exten'].create({
            'number': '8201',
            'model': 'connect.user',
            'res_id': target.id,
        })
        event = call_received_event(
            call_id='app-1', endpoint={'type': 'WEBRTC',
                                       'identity': 'ib-voiceuser1'},
            custom={'dialed_number': '8201'})
        event['properties']['call'].pop('to')
        with patch(REQUESTS_PATH) as mock_request:
            mock_request.return_value = make_response(
                json_data={'id': 'dlg-2', 'childCallId': 'child-2'},
                content=b'{"id": "dlg-2"}')
            self.env['connect.call']._on_infobip_voice_event(event, 'received')
        channel = self.env['connect.channel'].search(
            [('sid', '=', 'app-1')], limit=1)
        self.assertEqual(channel.caller_pbx_user, self.connect_user)
        self.assertEqual(channel.infobip_route_user, target)
        args, kwargs = mock_request.call_args
        child_request = kwargs['json']['childCallRequest']
        self.assertEqual(
            child_request['endpoint']['identity'], 'ib-voiceuser2')

    def test_colleague_sees_who_calls(self):
        """Click-to-call from a colleague's contact links that contact."""
        target = self._create_connect_user('ib_voiceuser4', infobip_webrtc_enabled=True)
        channel = self.env['connect.channel'].create({
            'sid': 'agent-5', 'infobip_leg': True, 'status': 'in-progress',
            'technical_direction': 'outbound-api', 'caller': '8401', 'called': '8402',
            'caller_pbx_user': self.connect_user.id, 'caller_user': self.connect_user.user.id,
            'partner': target.user.partner_id.id})
        with patch(REQUESTS_PATH) as request:
            request.return_value = make_response(json_data={'id': 'dlg-5'})
            channel._infobip_start_user_ring(target)
        custom = request.call_args.kwargs['json']['childCallRequest']['customData']
        self.assertEqual(custom['CallerName'], self.connect_user.name)
        self.assertEqual(custom['Partner'], str(self.connect_user.user.partner_id.id))

    def test_formatted_forwarding_number_is_dialed(self):
        self.number.with_context(skip_infobip_sync=True).write({
            'destination': 'external', 'external_number': '+44 (0)20 7946-0018'})
        with patch(REQUESTS_PATH) as request:
            request.return_value = make_response(json_data={'id': 'dlg-1'})
            self.env['connect.call']._on_infobip_voice_event(
                call_received_event(), 'received')
        self.assertEqual(
            request.call_args.kwargs['json']['childCallRequest']['endpoint']['phoneNumber'],
            '442079460018')

    def test_receive_and_terminal_replays_do_not_repeat_actions(self):
        Call = self.env['connect.call']
        with patch(REQUESTS_PATH) as request:
            request.return_value = make_response(json_data={
                'id': 'dlg-1', 'childCallId': 'child-1'})
            for _ in range(2):
                Call._on_infobip_voice_event(call_received_event(), 'received')
            self.assertEqual(request.call_count, 1)
        channel = self.env['connect.channel'].search([('sid', '=', 'call-1')])
        self.assertEqual(channel.infobip_dialog_id, 'dlg-1')
        with patch(REQUESTS_PATH, return_value=make_response()), patch.object(
                type(Call), 'register_call', autospec=True) as register:
            Call._on_infobip_voice_event(call_status_event(
                'child-1', 'CALL_FINISHED', direction='OUTBOUND'))
            for _ in range(2):
                Call._on_infobip_voice_event(call_status_event(
                    'call-1', 'CALL_FINISHED', duration=7))
            Call._on_infobip_voice_event(call_status_event('call-1', 'CALL_RINGING'))
            self.assertEqual(register.call_count, 1)
        self.assertEqual(channel.caller, '+15550002222')
        self.assertEqual(channel.called, '+15550001111')
        self.assertEqual(channel.to, '+15550001111')

    def test_nested_failed_dialog_advances_once(self):
        Call = self.env['connect.call']
        with patch(REQUESTS_PATH) as request:
            request.return_value = make_response(json_data={
                'id': 'dlg-1', 'childCallId': 'child-1'})
            Call._on_infobip_voice_event(call_received_event(), 'received')
            for _ in range(2):
                Call._on_infobip_voice_event({
                    'type': 'DIALOG_FAILED',
                    'properties': {'dialog': {'id': 'dlg-1'}},
                })
            self.assertEqual(request.call_count, 2)
            self.assertTrue(request.call_args.args[1].endswith('/call-1/answer'))

    def test_webhook_recovers_agent_leg(self):
        dest = '+15550009999'
        event = call_status_event(
            'agent-leg', 'CALL_ESTABLISHED', direction='OUTBOUND',
            custom={'technical_direction': 'outbound-api',
                    'caller_pbx_user_id': str(self.connect_user.id),
                    'originate_dest': dest})
        event['properties']['call'].update({
            'from': '+15550001111',
            'endpoint': {'type': 'PHONE', 'phoneNumber': '+15550004444'},
        })
        with patch(REQUESTS_PATH) as request:
            request.return_value = make_response(json_data={'id': 'dlg-out'})
            self.env['connect.call']._on_infobip_voice_event(event)
            request.assert_called_once()
            payload = request.call_args.kwargs['json']['childCallRequest']
            self.assertEqual(payload['endpoint']['phoneNumber'], '15550009999')
            self.assertEqual(payload['from'], '15550001111')
        channel = self.env['connect.channel'].search([('sid', '=', 'agent-leg')])
        self.assertEqual(channel.infobip_originate_dest, dest)
        self.assertEqual(channel.call.called, dest)

    def test_click_to_call_keeps_caller_id_on_sparse_event(self):
        callerid = self.env['connect.infobip.outgoing_callerid'].create({
            'number': '+15550001111', 'friendly_name': 'Main'})
        self.connect_user.write({
            'originate_provider': 'infobip',
            'infobip_outgoing_callerid': callerid.id,
        })
        with patch(REQUESTS_PATH) as request:
            request.return_value = make_response(json_data={'id': 'agent-1'})
            self.settings.originate_call(
                '+15550002222', user=self.connect_user.user)
            channel = self.env['connect.channel'].search([('sid', '=', 'agent-1')])
            self.assertTrue(channel.infobip_leg)
            request.return_value = make_response(json_data={'id': 'dlg-1'})
            self.env['connect.call']._on_infobip_voice_event(call_status_event(
                'agent-1', 'CALL_ESTABLISHED', direction='OUTBOUND'))
            payload = request.call_args.kwargs['json']['childCallRequest']
            self.assertEqual(payload['from'], '15550001111')
            self.assertEqual(channel.technical_direction, 'outbound-api')
            self.assertEqual(channel.called, '+15550002222')

    def _failed(self, sid, error='BUSY', **custom):
        return call_status_event(
            sid, 'CALL_FAILED', direction='OUTBOUND', error_name=error, custom=custom or None)

    def _said_and_answered(self, request):
        return [c.args[1].rsplit('/', 1)[-1] for c in request.call_args_list]

    def test_failed_forwarding_answers_the_caller_once(self):
        self.number.with_context(skip_infobip_sync=True).write({
            'destination': 'external', 'external_number': '+15550007777'})
        Call = self.env['connect.call']
        with patch(REQUESTS_PATH) as request:
            request.return_value = make_response(json_data={
                'id': 'dlg-1', 'childCallId': 'child-1'})
            Call._on_infobip_voice_event(call_received_event(), 'received')
            Call._on_infobip_voice_event(self._failed('child-1', parent_sid='call-1'))
            Call._on_infobip_voice_event({
                'type': 'DIALOG_FAILED', 'properties': {'dialog': {'id': 'dlg-1'}}})
        self.assertEqual(self._said_and_answered(request), ['dialogs', 'answer'])

    def test_late_dialog_event_does_not_skip_a_ring_step(self):
        self.connect_user.write({
            'infobip_phone_enabled': True, 'infobip_phone_number': '+15550004444'})
        Call = self.env['connect.call']
        with patch(REQUESTS_PATH) as request:
            request.return_value = make_response(json_data={
                'id': 'dlg-1', 'childCallId': 'child-1'})
            Call._on_infobip_voice_event(call_received_event(), 'received')
            request.return_value = make_response(json_data={
                'id': 'dlg-2', 'childCallId': 'child-2'})
            Call._on_infobip_voice_event(
                self._failed('child-1', 'NO_ANSWER', parent_sid='call-1', route_step='0'))
            dialog = {'id': 'dlg-1', 'parentCallId': 'call-1', 'childCallId': 'child-1'}
            for etype in ('DIALOG_CREATED', 'DIALOG_FAILED'):
                Call._on_infobip_voice_event({
                    'type': etype, 'properties': {'dialog': dialog}})
        channel = self.env['connect.channel'].search([('sid', '=', 'call-1')])
        self.assertEqual(channel.infobip_dialog_id, 'dlg-2')
        self.assertEqual(channel.infobip_route_step, 1)
        self.assertEqual(self._said_and_answered(request), ['dialogs', 'dialogs'])

    def test_database_conflict_is_replayed(self):
        Call = self.env['connect.call']
        with patch.object(type(Call), '_dispatch_infobip_voice_event',
                          autospec=True, side_effect=TransactionRollbackError):
            with self.assertRaises(TransactionRollbackError):
                Call._on_infobip_voice_event(call_received_event(), 'received')

    def test_stale_check_ignores_404_inside_call_id(self):
        channel = self.env['connect.channel'].create({
            'sid': 'leg-404', 'infobip_leg': True, 'status': 'in-progress'})
        self.env.cr.execute(
            "UPDATE connect_channel SET create_date = now() - interval '2 days' WHERE id = %s",
            [channel.id])
        compat.invalidate_recordset(channel)
        Channel = self.env['connect.channel']
        with patch(REQUESTS_PATH, side_effect=requests.ConnectionError('/calls/leg-404')):
            Channel.infobip_close_stale()
        self.assertEqual(channel.status, 'in-progress')
        with patch(REQUESTS_PATH, return_value=make_response(status_code=404)):
            Channel.infobip_close_stale()
        self.assertEqual(channel.status, 'completed')

    def test_voicemail_prompt_is_sandboxed(self):
        self.connect_user.voicemail_prompt = '{{ user.name }}'
        self.assertEqual(
            self.connect_user.infobip_render_voicemail_prompt(), self.connect_user.name)
        self.connect_user.voicemail_prompt = '{{ user.env.cr }}'
        with self.assertRaises(SecurityError):
            self.connect_user.infobip_render_voicemail_prompt()

    def test_identity_is_restored_and_fits(self):
        self.connect_user.infobip_identity = False
        self.assertTrue(self.connect_user.infobip_identity)
        user = self._create_connect_user('a' * 80, infobip_webrtc_enabled=True)
        self.assertLessEqual(len(user.infobip_identity), 64)

    def _receive_call(self):
        """An inbound call that rings the user as leg child-1."""
        with patch(REQUESTS_PATH) as request:
            request.return_value = make_response(json_data={
                'id': 'dlg-1', 'childCall': {'id': 'child-1'}})
            self.env['connect.call']._on_infobip_voice_event(
                call_received_event(), 'received')
        return self.env['connect.channel'].search([('sid', '=', 'call-1')])

    def test_final_events_read_the_call_log(self):
        channel = self._receive_call()
        Call = self.env['connect.call']
        child = channel.search([('sid', '=', 'child-1')])
        with patch(REQUESTS_PATH, return_value=make_response()):
            Call._on_infobip_voice_event(call_log_event(
                'child-1', 'CALL_FAILED', direction='OUTBOUND',
                errorCode={'id': 1, 'name': 'BUSY'}))
        self.assertEqual(child.status, 'busy')
        self.assertFalse(channel.call.has_error)
        Call._on_infobip_voice_event(call_log_event(
            'call-1', 'CALL_FINISHED', duration=37))
        self.assertEqual(channel.duration, 37)
        self.assertEqual(channel.call.duration, 37)

    def test_technical_failure_in_call_log_is_reported(self):
        channel = self._receive_call()
        with patch(REQUESTS_PATH, return_value=make_response()):
            self.env['connect.call']._on_infobip_voice_event(call_log_event(
                'child-1', 'CALL_FAILED', direction='OUTBOUND',
                errorCode={'name': 'DESTINATION_NOT_FOUND', 'description': 'No device'}))
        self.assertEqual(channel.call.error_code, 'DESTINATION_NOT_FOUND')
        self.assertEqual(channel.call.error_message, 'No device')

    def test_failed_step_is_not_a_call_error_while_another_rings(self):
        self.connect_user.write({
            'infobip_phone_enabled': True, 'infobip_phone_number': '+15550004444'})
        channel = self._receive_call()
        with patch(REQUESTS_PATH) as request:
            request.return_value = make_response(json_data={
                'id': 'dlg-2', 'childCall': {'id': 'child-2'}})
            self.env['connect.call']._on_infobip_voice_event(call_log_event(
                'child-1', 'CALL_FAILED', direction='OUTBOUND',
                errorCode={'name': 'DESTINATION_UNAVAILABLE'}))
        self.assertFalse(channel.call.has_error)
        self.assertEqual(channel.infobip_route_step, 1)

    def test_recording_ready_events(self):
        channel = self._receive_call()
        child = channel.search([('sid', '=', 'child-1')])
        Call = self.env['connect.call']
        events = [
            {'type': 'CALL_RECORDING_READY', 'callId': 'call-1', 'properties': {
                'recording': {'callId': 'call-1', 'files': [{'id': 'file-1', 'duration': 5}]}}},
            {'type': 'DIALOG_RECORDING_READY', 'dialogId': 'dlg-1', 'properties': {
                'recording': {'dialogId': 'dlg-1', 'composedFiles': [],
                              'callRecordings': [
                                  {'callId': 'call-1', 'files': [{'id': 'file-2'}]},
                                  {'callId': 'child-1', 'files': [{'id': 'file-3'}]}]}}},
            {'type': 'DIALOG_RECORDING_READY', 'dialogId': 'dlg-1', 'properties': {
                'recording': {'dialogId': 'dlg-1', 'composedFiles': [{'id': 'file-4'}],
                              'callRecordings': [
                                  {'callId': 'child-1', 'files': [{'id': 'file-5'}]}]}}},
        ]
        for event in events + events:
            Call._on_infobip_voice_event(event)
        recordings = self.env['connect.recording'].search(
            [('call', '=', channel.call.id)], order='id')
        self.assertEqual(
            recordings.mapped('infobip_file_id'), ['file-1', 'file-2', 'file-3', 'file-4'])
        self.assertEqual(recordings[2].channel, child)
        self.assertEqual(
            (recordings - recordings[2]).channel, channel)
        self.assertEqual(recordings[0].duration, 5)
        self.assertTrue(all(recordings.mapped('infobip_download_pending')))

    def test_empty_recording_is_downloaded_again(self):
        recording = self.env['connect.recording'].with_context(
            skip_transcription=True).create({
                'sid': 'file-9', 'infobip_file_id': 'file-9', 'infobip_download_pending': True})
        # Only this recording: other rows would also reach the mock.
        self.env['connect.recording'].search([
            ('infobip_download_pending', '=', True), ('id', '!=', recording.id),
        ]).infobip_download_pending = False
        with patch(REQUESTS_PATH) as request, patch.object(self.env.cr, 'commit'):
            request.return_value = make_response(content=b'')
            self.env['connect.recording'].infobip_fetch_pending()
            self.assertTrue(recording.infobip_download_pending)
            self.assertEqual(recording.infobip_download_attempts, 1)
            request.return_value = make_response(content=b'RIFF')
            self.env['connect.recording'].infobip_fetch_pending()
        self.assertEqual(request.call_args.kwargs['headers']['Accept'], '*/*')
        self.assertFalse(recording.infobip_download_pending)
        self.assertTrue(recording.recording_attachment)

    def test_download_that_kills_the_worker_is_given_up(self):
        Recording = self.env['connect.recording'].with_context(skip_transcription=True)
        Recording.search([('infobip_download_pending', '=', True)]).infobip_download_pending = False
        stuck, fresh = Recording.create([
            {'sid': 'file-10', 'infobip_file_id': 'file-10', 'infobip_download_pending': True,
             'infobip_download_attempts': 10},
            {'sid': 'file-11', 'infobip_file_id': 'file-11', 'infobip_download_pending': True}])
        requested = []

        def download(method, url, **kwargs):
            # The attempt is stored before the file is requested.
            requested.append((url.rsplit('/', 1)[-1], fresh.infobip_download_attempts))
            return make_response(content=b'RIFF')

        with patch(REQUESTS_PATH, side_effect=download), patch.object(self.env.cr, 'commit'), \
                self.assertLogs('odoo.addons.connect_infobip.models.recording', level='ERROR'):
            Recording.infobip_fetch_pending()
        self.assertEqual(requested, [('file-11', 1)])
        self.assertFalse(stuck.infobip_download_pending)
        self.assertTrue(fresh.recording_attachment)

    def test_archived_user_is_not_called(self):
        self.connect_user.active = False
        channel = self.env['connect.channel'].create({
            'sid': 'call-archived', 'infobip_leg': True, 'status': 'ringing',
            'technical_direction': 'inbound', 'caller': '+15550002222'})
        with patch(REQUESTS_PATH, return_value=make_response()) as request:
            channel._infobip_start_user_ring(self.connect_user)
        self.assertEqual(self._said_and_answered(request), ['answer'])
        self.assertIn('unavailable', channel.infobip_pending_say)

    def test_own_company_is_not_the_contact_of_a_call(self):
        """The external phone rings with our own number as the caller."""
        self.env['res.partner'].create({'name': 'Own company', 'phone': '+15550001111'})
        self.connect_user.write({
            'infobip_webrtc_enabled': False, 'infobip_phone_enabled': True,
            'infobip_phone_number': '+15550004444'})
        channel = self._receive_call()
        child = channel.search([('sid', '=', 'child-1')])
        self.assertEqual(child.called_pbx_user, self.connect_user)
        self.assertFalse(child.partner)
        self.assertFalse(channel.call.partner)

    def test_forwarding_destination_is_not_the_contact_of_a_call(self):
        self.env['res.partner'].create({'name': 'Answering service', 'phone': '+15550007777'})
        self.number.with_context(skip_infobip_sync=True).write({
            'destination': 'external', 'external_number': '+15550007777'})
        channel = self._receive_call()
        self.assertFalse(channel.call.partner)

    def test_click_to_call_event_keeps_the_clicked_contact(self):
        """The webhook can log the leg before the API answers."""
        contacts = self.env['res.partner'].create([
            {'name': name, 'phone': '+15550009999'} for name in ('First', 'Second')])
        for index, contact in enumerate(contacts):
            event = call_status_event(
                'agent-c%d' % index, 'CALL_RINGING', direction='OUTBOUND', custom={
                    'technical_direction': 'outbound-api', 'Partner': str(contact.id),
                    'caller_pbx_user_id': str(self.connect_user.id),
                    'originate_dest': '+15550009999'})
            self.env['connect.call']._on_infobip_voice_event(event)
            channel = self.env['connect.channel'].search([('sid', '=', 'agent-c%d' % index)])
            self.assertEqual(channel.partner, contact)
            self.assertEqual(channel.call.partner, contact)

    def test_duration_limit_is_set_on_the_dialog(self):
        self.settings.set_param('call_duration_limit', 600)
        with patch(REQUESTS_PATH) as request:
            request.return_value = make_response(json_data={'id': 'dlg-1'})
            self.env['connect.call']._on_infobip_voice_event(
                call_received_event(), 'received')
        payload = request.call_args.kwargs['json']
        self.assertEqual(payload['maxDuration'], 600)
        self.assertNotIn('maxDuration', payload['childCallRequest'])

    def test_dialog_event_with_nested_legs(self):
        channel = self._receive_call()
        channel.infobip_dialog_id = False
        self.env['connect.call']._on_infobip_voice_event({
            'type': 'DIALOG_ESTABLISHED', 'dialogId': 'dlg-1',
            'properties': {'dialog': {
                'id': 'dlg-1', 'parentCall': {'id': 'call-1'},
                'childCall': {'id': 'child-1'}}}})
        self.assertEqual(channel.infobip_dialog_id, 'dlg-1')
        self.assertEqual(channel.call.infobip_dialog_id, 'dlg-1')

    def _callerid(self):
        callerid = self.env['connect.infobip.outgoing_callerid'].create({
            'number': '+15550001111', 'friendly_name': 'Main'})
        self.connect_user.write({
            'originate_provider': 'infobip', 'infobip_outgoing_callerid': callerid.id})
        return callerid

    def test_originate_keeps_the_leg_logged_by_a_webhook(self):
        self._callerid()
        with patch(REQUESTS_PATH) as request, patch.object(
                type(self.settings), '_infobip_leg_logged', autospec=True, return_value=True):
            request.return_value = make_response(json_data={'id': 'agent-2'})
            self.settings.originate_call('+15550002222', user=self.connect_user.user)
        self.assertFalse(self.env['connect.channel'].search([('sid', '=', 'agent-2')]))

    def test_extension_call_rings_external_phone_from_owned_number(self):
        self._callerid()
        target = self._create_connect_user('ib_voiceuser3')
        for number, user in (('8301', self.connect_user), ('8302', target)):
            self.env['connect.infobip.exten'].create({
                'number': number, 'model': 'connect.user', 'res_id': user.id})
        self.connect_user.write({
            'infobip_webrtc_enabled': False, 'infobip_phone_enabled': True,
            'infobip_phone_number': '+15550004444'})
        with patch(REQUESTS_PATH) as request:
            request.return_value = make_response(json_data={'id': 'agent-3'})
            self.settings.originate_call('8302', user=self.connect_user.user)
        payload = request.call_args.kwargs['json']
        self.assertEqual(
            payload['endpoint'], {'type': 'PHONE', 'phoneNumber': '15550004444'})
        self.assertEqual(payload['from'], '15550001111')

    def test_repeated_established_does_not_dial_after_a_failed_bridge(self):
        channel = self.env['connect.channel'].create({
            'sid': 'agent-4', 'infobip_leg': True, 'status': 'in-progress',
            'infobip_originate_dest': '+15550002222', 'infobip_hangup_after_say': True})
        with patch(REQUESTS_PATH) as request:
            channel._infobip_on_established()
        request.assert_not_called()

    def test_empty_voicemail_prompt_uses_the_default_text(self):
        self.connect_user.write({
            'voicemail_enabled': True, 'voicemail_prompt': '{% if false %}x{% endif %} '})
        channel = self._receive_call()
        with patch(REQUESTS_PATH, return_value=make_response()):
            channel._infobip_ring_exhausted()
        self.assertIn('unavailable', channel.infobip_pending_say)

    def test_equal_priorities_ring_in_a_fixed_order(self):
        self.connect_user.write({
            'infobip_phone_enabled': True, 'infobip_phone_number': '+15550004444',
            'infobip_phone_priority': '1'})
        steps = self.env['connect.infobip.user_callflow'].search(
            [('user', '=', self.connect_user.id)])
        self.assertEqual(steps.ids, sorted(steps.ids))
        self.assertEqual(self.env['connect.infobip.user_callflow']._order, 'prio, id')

    def test_whole_second_timestamp_is_not_stale(self):
        Call = self.env['connect.call']
        for etype, timestamp in (
                ('CALL_RINGING', '2026-07-11T10:01:00Z'),
                ('CALL_ESTABLISHED', '2026-07-11T10:01:00.300Z')):
            Call._on_infobip_voice_event(call_status_event('call-ts', etype, timestamp=timestamp))
        channel = self.env['connect.channel'].search([('sid', '=', 'call-ts')])
        self.assertEqual(channel.status, 'in-progress')
        # A final event closes the leg even with an earlier time.
        Call._on_infobip_voice_event(call_status_event(
            'call-ts', 'CALL_FINISHED', timestamp='2026-07-11T10:00:59.000Z'))
        self.assertEqual(channel.status, 'completed')

    def test_caller_without_a_name_rings_the_user(self):
        company = self.env['res.partner'].create({'name': 'Acme', 'is_company': True})
        partner = self.env['res.partner'].create({
            'type': 'invoice', 'parent_id': company.id, 'name': False})
        channel = self.env['connect.channel'].create({
            'sid': 'call-noname', 'status': 'ringing', 'caller': '15550002222',
            'partner': partner.id})
        with patch(REQUESTS_PATH) as request:
            request.return_value = make_response(json_data={'id': 'dlg-1'})
            channel._infobip_start_user_ring(self.connect_user)
        custom = request.call_args.kwargs['json']['childCallRequest']['customData']
        self.assertTrue(all(isinstance(value, str) for value in custom.values()))

    def test_step_failure_after_dialog_failed_is_not_a_call_error(self):
        self.connect_user.write({
            'infobip_phone_enabled': True, 'infobip_phone_number': '+15550004444'})
        channel = self._receive_call()
        Call = self.env['connect.call']
        with patch(REQUESTS_PATH) as request:
            request.return_value = make_response(json_data={
                'id': 'dlg-2', 'childCall': {'id': 'child-2'}})
            Call._on_infobip_voice_event({
                'type': 'DIALOG_FAILED', 'properties': {'dialog': {'id': 'dlg-1'}}})
            Call._on_infobip_voice_event(self._failed(
                'child-1', 'DESTINATION_UNAVAILABLE', parent_sid='call-1', route_step='0'))
        self.assertEqual(request.call_count, 1)
        self.assertEqual(channel.infobip_route_step, 1)
        self.assertFalse(channel.call.has_error)

    def test_dialog_keeps_the_caller_for_the_next_step(self):
        """Infobip ends the parent with the child and plays no ringing by default."""
        self.connect_user.infobip_client_ring_timeout = 90
        with patch(REQUESTS_PATH) as request:
            request.return_value = make_response(json_data={'id': 'dlg-1'})
            self.env['connect.call']._on_infobip_voice_event(call_received_event(), 'received')
        payload = request.call_args.kwargs['json']
        self.assertEqual(payload['propagationOptions'], {
            'childCallHangup': False, 'childCallRinging': True})
        self.assertEqual(payload['childCallRequest']['connectTimeout'], 60)
        # An outbound parent refuses childCallRinging.
        agent = self.env['connect.channel'].create({
            'sid': 'agent-5', 'infobip_leg': True, 'status': 'in-progress',
            'technical_direction': 'outbound-api', 'caller': '+15550001111',
            'infobip_originate_dest': '+15550002222'})
        with patch(REQUESTS_PATH) as request:
            request.return_value = make_response(json_data={'id': 'dlg-2'})
            agent._infobip_on_established()
        self.assertEqual(
            request.call_args.kwargs['json']['propagationOptions'], {'childCallHangup': False})

    def test_callee_hangup_ends_the_caller_leg(self):
        channel = self._receive_call()
        Call = self.env['connect.call']
        with patch(REQUESTS_PATH, return_value=make_response()) as request:
            Call._on_infobip_voice_event(call_status_event(
                'child-1', 'CALL_ESTABLISHED', direction='OUTBOUND'))
            Call._on_infobip_voice_event(call_status_event('call-1', 'CALL_ESTABLISHED'))
            request.assert_not_called()
            Call._on_infobip_voice_event(call_log_event(
                'child-1', 'CALL_FINISHED', direction='OUTBOUND', duration=30))
            request.assert_called_once()
            self.assertTrue(request.call_args.args[1].endswith('/calls/call-1/hangup'))
            # Infobip requires a JSON body here.
            self.assertEqual(request.call_args.kwargs['json'], {})
            Call._on_infobip_voice_event(call_log_event('call-1', 'CALL_FINISHED', duration=31))
            request.assert_called_once()
        self.assertEqual(channel.call.status, 'completed')
        self.assertEqual(channel.call.duration, 31)
        self.assertEqual(channel.call.answered_pbx_user, self.connect_user)

    def test_caller_hangup_first_sends_no_request(self):
        channel = self._receive_call()
        Call = self.env['connect.call']
        with patch(REQUESTS_PATH) as request:
            Call._on_infobip_voice_event(call_status_event(
                'child-1', 'CALL_ESTABLISHED', direction='OUTBOUND'))
            Call._on_infobip_voice_event(call_log_event('call-1', 'CALL_FINISHED', duration=31))
            Call._on_infobip_voice_event(call_log_event(
                'child-1', 'CALL_FINISHED', direction='OUTBOUND', duration=30))
        request.assert_not_called()
        self.assertEqual(channel.call.status, 'completed')

    def test_stale_check_reads_the_call_history(self):
        channel = self.env['connect.channel'].create({
            'sid': 'leg-old', 'infobip_leg': True, 'status': 'ringing'})
        self.env.cr.execute(
            "UPDATE connect_channel SET create_date = now() - interval '2 days' WHERE id = %s",
            [channel.id])
        compat.invalidate_recordset(channel)

        def respond(method, url, **kwargs):
            if url.endswith('/calls/leg-old/history'):
                return make_response(json_data={'state': 'FINISHED', 'duration': 25})
            return make_response(status_code=404)

        with patch(REQUESTS_PATH, side_effect=respond):
            self.env['connect.channel'].infobip_close_stale()
        self.assertEqual((channel.status, channel.duration), ('completed', 25))

    def test_originate_does_not_wait_for_a_webhook(self):
        """The webhook that holds the lock is logging the same leg."""
        self._callerid()
        with db_connect(self.env.cr.dbname).cursor() as cr, patch(REQUESTS_PATH) as request:
            cr.execute("SELECT pg_advisory_lock(hashtext('agent-6'))")
            try:
                request.return_value = make_response(json_data={'id': 'agent-6'})
                self.settings.originate_call('+15550002222', user=self.connect_user.user)
            finally:
                cr.execute("SELECT pg_advisory_unlock(hashtext('agent-6'))")
        request.assert_called_once()
        self.assertFalse(self.env['connect.channel'].search([('sid', '=', 'agent-6')]))
