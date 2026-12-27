# -*- coding: utf-8 -*-
"""Event-driven voice machine tests: param mapping, inbound routing,
idempotency guards, ring-step advance (ADR-036). All HTTP is mocked."""
from unittest.mock import patch

from odoo.tests import tagged

from .common import InfobipTestCommon, make_response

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
        self.assertEqual(params['caller'], '15550002222')
        self.assertEqual(params['to'], '15550001111')
        self.assertNotIn('duration', params)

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
        with patch.object(type(Call), 'register_call') as register:
            Call._on_infobip_voice_event(call_status_event(
                'child-1', 'CALL_FINISHED', direction='OUTBOUND'))
            for _ in range(2):
                Call._on_infobip_voice_event(call_status_event(
                    'call-1', 'CALL_FINISHED', duration=7))
            Call._on_infobip_voice_event(call_status_event('call-1', 'CALL_RINGING'))
            self.assertEqual(register.call_count, 1)
        self.assertEqual(channel.caller, '15550002222')
        self.assertEqual(channel.called, '15550001111')
        self.assertEqual(channel.to, '15550001111')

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
            self.assertEqual(payload['endpoint']['phoneNumber'], dest)
            self.assertEqual(payload['from'], '+15550001111')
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
            self.assertEqual(payload['from'], callerid.number)
            self.assertEqual(channel.technical_direction, 'outbound-api')
            self.assertEqual(channel.called, '+15550002222')
