# -*- coding: utf-8 -*-
from unittest.mock import patch

from odoo.exceptions import ValidationError
from odoo.tests import tagged

from odoo.addons.connect_8x8.models.settings import Settings

from .common import EightX8TestCommon


@tagged('post_install', '-at_install')
class TestEightX8Originate(EightX8TestCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env['connect.8x8.outgoing_callerid'].create({
            'number': '+15550001234',
            'friendly_name': 'Default',
            'is_default': True,
        })
        cls.caller = cls._create_phone_user(
            'eightx8_originate', phone='+15550100001',
            originate_provider='8x8')

    def _originate(self, captured, **kwargs):
        def api_response(_self, method, path, payload=None, **kw):
            captured['method'] = method
            captured['path'] = path
            captured.update(payload or {})
            return {'sessionId': 'session-test', 'sessionStatus': 'CREATED',
                    'statusCode': 1, 'statusMessage': 'Created'}

        with patch.object(Settings, 'eightx8_voice_request', autospec=True,
                          side_effect=api_response):
            self.env['connect.settings'].originate_call(
                '+15559998888', user=self.caller.user, **kwargs)

    def test_originate_posts_a_two_leg_callflow(self):
        captured = {}
        self._originate(captured)
        self.assertEqual(captured['method'], 'POST')
        self.assertEqual(captured['path'], 'callflows')
        actions = captured['callflow']
        self.assertEqual([a['action'] for a in actions], ['makeCall', 'makeCall'])
        # Agent first, destination second; both show the caller ID.
        self.assertEqual(actions[0]['params']['destination'], '+15550100001')
        self.assertEqual(actions[0]['params']['source'], '+15550001234')
        self.assertEqual(actions[1]['params']['destination'], '+15559998888')
        self.assertTrue(captured['clientRequestId'].startswith('odoo-c2c-'))
        channel = self.env['connect.channel'].search(
            [('sid', '=', 'session-test')])
        self.assertEqual(len(channel), 1)
        self.assertEqual(channel.called, '+15559998888')
        self.assertEqual(channel.technical_direction, 'outbound-api')
        self.assertEqual(channel.caller_pbx_user, self.caller)
        self.assertEqual(channel.call.eightx8_session_id, 'session-test')
        self.assertEqual(channel.call.direction, 'outgoing')

    def test_originate_records_when_the_user_records_calls(self):
        captured = {}
        self.caller.with_context(no_clear_cache=True).write({'record_calls': True})
        self._originate(captured)
        self.assertTrue(captured['callflow'][0]['params'].get('callRecording'))
        call = self.env['connect.channel'].search(
            [('sid', '=', 'session-test')]).call
        self.assertTrue(call.eightx8_recording_pending)

    def test_originate_without_agent_phone_is_refused(self):
        self.caller.with_context(no_clear_cache=True).write({
            'eightx8_phone_number': False})
        with self.assertRaises(ValidationError):
            self._originate({})

    def test_originate_links_a_partner(self):
        partner = self.env['res.partner'].create({
            'name': 'Callee', 'phone': '+15559998888'})
        captured = {}
        self._originate(captured, res_model='res.partner', res_id=partner.id)
        channel = self.env['connect.channel'].search(
            [('sid', '=', 'session-test')])
        self.assertEqual(channel.partner, partner)

    def test_status_webhooks_adopt_the_session_placeholder(self):
        self._originate({})
        Call = self._as_webhook('connect.call')
        Call.on_eightx8_call_status({
            'callId': 'call-A', 'sessionId': 'session-test',
            'callStatus': 'CALL_CONNECTED', 'callDirection': 'OUTBOUND',
            'source': '+15550001234', 'destination': '+15550100001',
        })
        self.assertFalse(self.env['connect.channel'].search(
            [('sid', '=', 'session-test')]))
        leg_a = self.env['connect.channel'].search([('sid', '=', 'call-A')])
        self.assertEqual(leg_a.status, 'in-progress')
        self.assertEqual(leg_a.technical_direction, 'outbound-api')
        # The dialled destination is kept on the agent leg.
        self.assertEqual(leg_a.called, '+15559998888')
        Call.on_eightx8_call_status({
            'callId': 'call-B', 'sessionId': 'session-test',
            'callStatus': 'CALL_INITIATED', 'callDirection': 'OUTBOUND',
            'source': '+15550001234', 'destination': '+15559998888',
        })
        leg_b = self.env['connect.channel'].search([('sid', '=', 'call-B')])
        self.assertEqual(leg_b.parent_channel, leg_a)
        self.assertEqual(leg_b.technical_direction, 'outbound-dial')
        self.assertEqual(leg_b.call, leg_a.call)
        Call.on_eightx8_session_summary({
            'sessionId': 'session-test', 'sessionStatus': 'COMPLETED',
            'lastAction': 'MAKE_CALL',
            'details': {
                'callA': {'callId': 'call-A', 'callDirection': 'OUTBOUND',
                          'initiatedTimestamp': '2026-10-20T10:00:00Z',
                          'source': '+15550001234',
                          'destination': '+15550100001',
                          'callStatus': 'COMPLETED', 'callDuration': 30},
                'callB': {'callId': 'call-B', 'callDirection': 'OUTBOUND',
                          'initiatedTimestamp': '2026-10-20T10:00:05Z',
                          'source': '+15550001234',
                          'destination': '+15559998888',
                          'callStatus': 'COMPLETED', 'callDuration': 20},
            },
        })
        call = leg_a.call
        self.assertEqual(call.status, 'completed')
        self.assertEqual(call.duration, 30)
        self.assertEqual(call.eightx8_session_status, 'COMPLETED')

    def test_session_error_marks_the_call(self):
        self._originate({})
        self._as_webhook('connect.call').on_eightx8_session_summary({
            'sessionId': 'session-test', 'sessionStatus': 'ERROR',
            'errorDetails': {'errorCode': -2008, 'errorMsg': 'not whitelisted'},
            'details': {
                'callA': {'callId': 'call-A', 'callDirection': 'OUTBOUND',
                          'source': '+15550001234',
                          'destination': '+15550100001',
                          'callStatus': 'ERROR', 'callDuration': 0},
            },
        })
        call = self.env['connect.call'].search(
            [('eightx8_session_id', '=', 'session-test')])
        self.assertTrue(call.has_error)
        self.assertEqual(call.error_code, '-2008')
        self.assertIn('whitelisted', call.error_message)
        self.assertEqual(call.status, 'failed')
