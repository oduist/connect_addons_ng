# -*- coding: utf-8 -*-
from unittest.mock import patch

from odoo.tests import tagged

from .common import BirdTestCommon


def voice_data(call_id='call-1', status='ringing', direction='inbound',
               from_='+31612345678', to='+15550100', duration=0):
    return {
        'id': call_id,
        'from': from_,
        'to': to,
        'direction': direction,
        'status': status,
        'duration': duration,
    }


@tagged('at_install', '-post_install')
class TestBirdVoiceEvents(BirdTestCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.connect_user = cls._create_connect_user(
            'bird_agent', bird_phone_number='+15550100')

    def test_inbound_call_chain(self):
        Call = self.env['connect.call']
        for status, duration in (
                ('ringing', 0), ('ongoing', 0), ('completed', 42)):
            Call._on_bird_call_event(
                voice_data(status=status, duration=duration),
                'voice.call.updated')
        channels = self.env['connect.channel'].search(
            [('sid', '=', 'call-1')])
        self.assertEqual(len(channels), 1)
        channel = channels[0]
        self.assertEqual(channel.technical_direction, 'inbound')
        self.assertEqual(channel.status, 'completed')
        self.assertEqual(channel.duration, 42)
        self.assertEqual(channel.called_pbx_user, self.connect_user)
        call = channel.call
        self.assertTrue(call)
        self.assertEqual(call.status, 'completed')
        self.assertEqual(call.direction, 'incoming')
        self.assertEqual(call.duration, 42)
        self.assertEqual(call.bird_call_id, 'call-1')
        self.assertTrue(call.bird_recording_pending)

    def test_status_normalization(self):
        self.env['connect.call']._on_bird_call_event(
            voice_data(call_id='call-cancel', status='cancelled',
                       direction='outbound'),
            'voice.call.updated')
        channel = self.env['connect.channel'].search(
            [('sid', '=', 'call-cancel')])
        self.assertEqual(channel.status, 'canceled')

    def test_status_from_event_suffix(self):
        # No explicit status in data: the event name suffix is used.
        self.env['connect.call']._on_bird_call_event({
            'id': 'call-suffix',
            'from': '+31612345678',
            'to': '+15550100',
            'direction': 'inbound',
        }, 'voice.call.completed')
        channel = self.env['connect.channel'].search(
            [('sid', '=', 'call-suffix')])
        self.assertEqual(channel.status, 'completed')

    def test_failed_call_error_data(self):
        self.env['connect.call']._on_bird_call_event({
            'id': 'call-failed',
            'from': '+31612345678',
            'to': '+15550100',
            'direction': 'inbound',
            'status': 'failed',
            'error': {'code': '486', 'description': 'Busy everywhere'},
        }, 'voice.call.updated')
        channel = self.env['connect.channel'].search(
            [('sid', '=', 'call-failed')])
        call = channel.call
        self.assertTrue(call.has_error)
        self.assertEqual(call.error_code, '486')
        self.assertEqual(call.error_message, 'Busy everywhere')

    def test_events_are_idempotent_on_sid(self):
        data = voice_data(call_id='call-dup', status='ringing')
        self.env['connect.call']._on_bird_call_event(data, 'voice.call.updated')
        self.env['connect.call']._on_bird_call_event(data, 'voice.call.updated')
        self.assertEqual(self.env['connect.channel'].search_count(
            [('sid', '=', 'call-dup')]), 1)
        self.assertEqual(self.env['connect.call'].search_count(
            [('bird_call_id', '=', 'call-dup')]), 1)

    def test_terminal_event_is_registered_once(self):
        Call = self.env['connect.call']
        data = voice_data(call_id='call-terminal', status='completed', duration=42)
        with patch.object(type(Call), 'register_call') as register:
            first = Call._on_bird_call_event(data, 'voice.call.completed')
            again = Call._on_bird_call_event(data, 'voice.call.completed')
            Call._on_bird_call_event(
                voice_data(call_id='call-terminal', status='ringing'),
                'voice.call.updated')
        register.assert_called_once()
        self.assertEqual(first, again)
        self.assertEqual(Call.browse(first).status, 'completed')
        self.assertEqual(Call.browse(first).duration, 42)

    def test_published_outcomes(self):
        Call = self.env['connect.call']
        for outcome, status in (
                ('answered', 'completed'), ('no_answer', 'no-answer'),
                ('failed', 'failed'), ('rejected', 'failed'), ('unknown', 'failed')):
            sid = 'vcl_%s' % outcome
            call = Call.browse(Call._on_bird_call_event({
                'call_id': sid, 'session_id': 'vcs_%s' % outcome,
                'direction': 'inbound', 'from': '+31612345678', 'to': '+15550100',
                'status': outcome, 'sip_response_code': 603, 'duration_ms': 9000,
                'billable_ms': 5000 if outcome == 'answered' else 0,
            }, 'voice_call.ended'))
            self.assertEqual(call.status, status)
            self.assertEqual(call.duration, 5 if outcome == 'answered' else 0)
            self.assertEqual(call.error_code or '', '603' if status == 'failed' else '')

    def test_sparse_update_keeps_status_and_duration(self):
        Call = self.env['connect.call']
        Call._on_bird_call_event(
            voice_data(call_id='call-sparse', status='ongoing', duration=7),
            'voice.call.updated')
        Call._on_bird_call_event({'id': 'call-sparse'}, 'voice.call.updated')
        channel = self.env['connect.channel'].search([('sid', '=', 'call-sparse')])
        self.assertEqual(channel.status, 'in-progress')
        Call._on_bird_call_event({'id': 'call-sparse'}, 'voice.call.completed')
        self.assertEqual(channel.status, 'completed')
        self.assertEqual(channel.duration, 7)

    def _session_leg(self, sid, direction, from_, to, event, **extra):
        call = self.env['connect.call']
        return call.browse(call._on_bird_call_event(dict({
            'call_id': sid, 'session_id': 'vcs_in', 'direction': direction,
            'from': from_, 'to': to}, **extra), 'voice_call.%s' % event))

    def test_inbound_legs_in_any_order(self):
        Partner = self.env['res.partner']
        customer = Partner.create({'name': 'Bird Customer', 'phone': '+31612345678'})
        # Our own number, which the forwarded leg can show as the caller.
        Partner.create({'name': 'Bird Office', 'phone': '+15550001'})
        first = ('vcl_in', 'inbound', '+31612345678', '+15550001')
        agent = ('vcl_agent', 'outbound', '+15550001', '+15550100')
        outcome = {'status': 'answered', 'duration_ms': 9000, 'billable_ms': 5000}
        orders = (
            ((first, 'initiated'), (agent, 'initiated'), (agent, 'answered'),
             (first, 'answered'), (agent, 'ended'), (first, 'ended')),
            ((agent, 'initiated'), (agent, 'answered'), (first, 'initiated'),
             (first, 'ended'), (agent, 'ended')),
            ((agent, 'ended'), (first, 'ended')),
        )
        for number, order in enumerate(orders):
            for leg, event in order:
                call = self._session_leg(
                    '%s_%s' % (leg[0], number), *leg[1:], event,
                    session_id='vcs_in_%s' % number,
                    **(outcome if event == 'ended' else {}))
            self.assertEqual(len(call.channels), 2)
            self.assertEqual(call.direction, 'incoming')
            self.assertEqual(call.status, 'completed')
            self.assertEqual(call.duration, 5)
            self.assertEqual((call.caller, call.called), ('+31612345678', '+15550001'))
            self.assertEqual(call.partner, customer)
            self.assertEqual(call.answered_user, self.connect_user.user)
            root = call.channels.filtered(lambda leg: not leg.parent_channel)
            self.assertEqual(root.technical_direction, 'inbound')

    def test_forwarded_leg_does_not_set_own_company(self):
        self.env['res.partner'].create({'name': 'Bird Office', 'phone': '+15550001'})
        self._session_leg('vcl_u1', 'inbound', '+31612340000', '+15550001', 'initiated')
        call = self._session_leg(
            'vcl_u2', 'outbound', '+15550001', '+15550100', 'initiated')
        self.assertEqual(len(call.channels), 2)
        self.assertFalse(call.partner)

    def test_missed_call_outcomes(self):
        for code, status in ((486, 'busy'), (487, 'canceled'), (404, 'failed')):
            call = self._session_leg(
                'vcl_%s' % code, 'inbound', '+31612345678', '+15550100', 'ended',
                session_id='vcs_%s' % code, status='failed', sip_response_code=code,
                duration_ms=9000, billable_ms=0)
            self.assertEqual(call.status, status)
            self.assertEqual(call.has_error, status == 'failed')
