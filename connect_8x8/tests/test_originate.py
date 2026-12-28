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

        with patch.object(Settings, '_eightx8_voice_request', autospec=True,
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

    def test_clicked_contact_wins_over_another_with_the_same_number(self):
        partners = self.env['res.partner'].create([
            {'name': name, 'phone': '+15559998888'} for name in ('First', 'Second')])
        for index, partner in enumerate(partners):
            with patch.object(
                    Settings, '_eightx8_voice_request', autospec=True,
                    return_value={'sessionId': 'shared-{}'.format(index),
                                  'sessionStatus': 'CREATED'}):
                self.env['connect.settings'].originate_call(
                    '+15559998888', user=self.caller.user,
                    res_model='res.partner', res_id=partner.id)
            channel = self.env['connect.channel'].search(
                [('sid', '=', 'shared-{}'.format(index))])
            self.assertEqual(channel.partner, partner)
            self.assertEqual(channel.call.partner, partner)

    def test_status_webhooks_adopt_the_session_placeholder(self):
        self._originate({})
        Call = self._as_webhook('connect.call')
        Call._on_eightx8_call_status({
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
        Call._on_eightx8_call_status({
            'callId': 'call-B', 'sessionId': 'session-test',
            'callStatus': 'CALL_INITIATED', 'callDirection': 'OUTBOUND',
            'source': '+15550001234', 'destination': '+15559998888',
        })
        leg_b = self.env['connect.channel'].search([('sid', '=', 'call-B')])
        self.assertEqual(leg_b.parent_channel, leg_a)
        self.assertEqual(leg_b.technical_direction, 'outbound-dial')
        self.assertEqual(leg_b.call, leg_a.call)
        Call._on_eightx8_session_summary({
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
        self._as_webhook('connect.call')._on_eightx8_session_summary({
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

    def test_session_error_without_legs_closes_the_call(self):
        self._originate({})
        self._as_webhook('connect.call')._on_eightx8_session_summary({
            'sessionId': 'session-test', 'sessionStatus': 'ERROR',
            'errorDetails': {'errorCode': -2010}})
        call = self.env['connect.call'].search(
            [('eightx8_session_id', '=', 'session-test')])
        self.assertEqual(call.status, 'failed')
        self.assertEqual(call.error_code, '-2010')

    def test_event_of_the_second_leg_can_arrive_first(self):
        self._originate({})
        Call = self._as_webhook('connect.call')
        for call_id, destination in (('call-B', '+15559998888'),
                                     ('call-A', '+15550100001')):
            Call._on_eightx8_call_status({
                'callId': call_id, 'sessionId': 'session-test',
                'callStatus': 'CALL_INITIATED', 'callDirection': 'OUTBOUND',
                'source': '+15550001234', 'destination': destination})
        legs = self.env['connect.channel'].search(
            [('eightx8_session_id', '=', 'session-test')])
        leg_a = legs.filtered(lambda leg: leg.sid == 'call-A')
        leg_b = legs - leg_a
        self.assertEqual(leg_a.technical_direction, 'outbound-api')
        self.assertEqual(leg_b.technical_direction, 'outbound-dial')
        self.assertEqual(leg_b.parent_channel, leg_a)

    def test_webhook_before_the_placeholder_does_not_duplicate_the_call(self):
        Call = self._as_webhook('connect.call')
        event = {
            'callId': 'call-A', 'sessionId': 'session-test',
            'callStatus': 'CALL_INITIATED', 'callDirection': 'OUTBOUND',
            'source': '+15550001234', 'destination': '+15550100001'}
        Call._on_eightx8_call_status(event)
        self._originate({})
        Call._on_eightx8_call_status(dict(event, callStatus='CALL_CONNECTED'))
        leg = self.env['connect.channel'].search(
            [('eightx8_session_id', '=', 'session-test')])
        self.assertEqual(leg.mapped('sid'), ['call-A'])
        self.assertEqual(leg.status, 'in-progress')
        self.assertEqual(leg.caller_pbx_user, self.caller)
        self.assertEqual(self.env['connect.call'].search_count(
            [('eightx8_session_id', '=', 'session-test')]), 1)

    def test_national_number_needs_a_country(self):
        Settings = self.env['connect.settings']
        partner = self.env['res.partner'].create({
            'name': 'British', 'country_id': self.env.ref('base.uk').id})
        self.assertEqual(
            Settings._eightx8_dial_number('02079460000', partner), '+442079460000')
        for number in ('+44 (0)20 7946 0000', '+442079460000 ext. 12', '00442079460000'):
            self.assertEqual(
                Settings._eightx8_dial_number(number, partner), '+442079460000')
        with patch.object(type(partner), '_get_country', autospec=True, return_value=None):
            with self.assertRaises(ValidationError):
                Settings._eightx8_dial_number('02079460000', partner)

    def test_long_extension_is_dialled(self):
        colleague = self._create_phone_user('eightx8_long', phone='+15550100009')
        self.env['connect.8x8.exten'].create({
            'number': '10001', 'dst': 'connect.user,{}'.format(colleague.id)})
        captured = {}

        def api(_self, method, path, payload=None, **kw):
            captured.update(payload)
            return {'sessionId': 'session-long', 'sessionStatus': 'CREATED'}

        with patch.object(Settings, '_eightx8_voice_request', autospec=True,
                          side_effect=api):
            self.env['connect.settings'].originate_call(
                '10001', user=self.caller.user)
        self.assertEqual(
            captured['callflow'][1]['params']['destination'], '+15550100009')

    def test_number_routed_by_an_extension_stays_an_external_call(self):
        callflow = self.env['connect.8x8.callflow'].create({'name': 'Public line'})
        self.env['connect.8x8.exten'].create({
            'number': '15550001239',
            'dst': 'connect.8x8.callflow,{}'.format(callflow.id)})
        captured = {}

        def api(_self, method, path, payload=None, **kw):
            captured.update(payload)
            return {'sessionId': 'session-public', 'sessionStatus': 'CREATED'}

        with patch.object(Settings, '_eightx8_voice_request', autospec=True,
                          side_effect=api):
            self.env['connect.settings'].originate_call(
                '15550001239', user=self.caller.user)
        self.assertEqual(
            captured['callflow'][1]['params']['destination'], '+15550001239')

    def test_disabled_phone_is_not_dialled(self):
        colleague = self._create_phone_user(
            'eightx8_off', phone='+15550100008', eightx8_phone_enabled=False)
        self.env['connect.8x8.exten'].create({
            'number': '0100', 'dst': 'connect.user,{}'.format(colleague.id)})
        with patch.object(Settings, '_eightx8_voice_request', autospec=True) as api:
            with self.assertRaises(ValidationError):
                self.env['connect.settings'].originate_call(
                    '0100', user=self.caller.user)
        api.assert_not_called()

    def test_archived_colleague_is_not_dialled(self):
        colleague = self._create_phone_user('eightx8_left', phone='+15550100007')
        self.env['connect.8x8.exten'].create({
            'number': '0101', 'dst': 'connect.user,{}'.format(colleague.id)})
        colleague.with_context(no_clear_cache=True).write({'active': False})
        with patch.object(Settings, '_eightx8_voice_request', autospec=True) as api:
            with self.assertRaises(ValidationError):
                self.env['connect.settings'].originate_call(
                    '0101', user=self.caller.user)
        api.assert_not_called()
