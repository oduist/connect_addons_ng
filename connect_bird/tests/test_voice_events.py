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
