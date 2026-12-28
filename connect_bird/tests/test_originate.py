# -*- coding: utf-8 -*-
from odoo.tests import tagged
from odoo.exceptions import ValidationError

from .common import BirdTestCommon, BirdApiMock, patch_bird_request


@tagged('at_install', '-post_install')
class TestBirdOriginate(BirdTestCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.voice_number = cls._make_number(
            '+15550200', 'voice', is_default=True)
        cls.connect_user = cls._create_connect_user(
            'bird_caller', originate_provider='bird',
            bird_phone_number='+15550100')

    def _destination(self, payload):
        sequence = payload['sequence']
        nodes = {node['id']: node for node in sequence['definition']['nodes']}
        entry = nodes[sequence['entry_node_id']]
        dial = nodes[entry['connections']['event']['node_id']]
        return dial['input']['pstn']['dest']

    def test_originate_links_destination_leg(self):
        mock = BirdApiMock(default={'id': 'vcs_1', 'initial_leg_id': 'vcl_1'})
        with patch_bird_request(mock):
            self.env['connect.settings'].originate_call(
                '+31612345678', user=self.connect_user.user)
        Call = self.env['connect.call']
        agent = {'call_id': 'vcl_1', 'session_id': 'vcs_1', 'direction': 'outbound',
                 'from': '+15550200', 'to': '+15550100'}
        customer = dict(agent, call_id='vcl_2', to='+31612345678')
        Call._on_bird_call_event(agent, 'voice_call.answered')
        Call._on_bird_call_event(customer, 'voice_call.initiated')
        Call._on_bird_call_event(customer, 'voice_call.answered')
        for leg in (customer, agent):
            Call._on_bird_call_event(
                dict(leg, status='answered', duration_ms=65000, billable_ms=60000),
                'voice_call.ended')
        call = Call.search([('bird_call_id', '=', 'vcs_1')])
        self.assertEqual(len(call), 1)
        self.assertEqual(set(call.channels.mapped('sid')), {'vcl_1', 'vcl_2'})
        self.assertEqual(call.status, 'completed')
        self.assertEqual(call.called, '+31612345678')
        self.assertEqual(call.duration, 60)
        self.assertTrue(call.bird_recording_pending)

    def test_originate_payload_and_ledger(self):
        mock = BirdApiMock(
            default={'id': 'call-orig-1', 'status': 'accepted'})
        with patch_bird_request(mock):
            self.env['connect.settings'].originate_call(
                '+31612345678', user=self.connect_user.user)
        calls = mock.calls_to('POST', '/voice/calls')
        self.assertEqual(len(calls), 1)
        payload = calls[0]['payload']
        self.assertEqual(payload['to'], '+15550100')
        self.assertEqual(payload['from'], '+15550200')
        self.assertEqual(payload['ringing_timeout_seconds'], 30)
        self.assertEqual(self._destination(payload), '+31612345678')
        # Bird refuses fields outside its schema.
        self.assertEqual(set(payload), {
            'to', 'from', 'ringing_timeout_seconds', 'sequence'})
        channel = self.env['connect.channel'].search(
            [('sid', '=', 'call-orig-1')])
        self.assertEqual(len(channel), 1)
        self.assertEqual(channel.technical_direction, 'outbound-api')
        self.assertEqual(channel.called, '+31612345678')
        self.assertEqual(channel.caller_pbx_user, self.connect_user)
        call = channel.call
        self.assertTrue(call)
        self.assertEqual(call.direction, 'outgoing')
        self.assertEqual(call.called, '+31612345678')

    def test_originate_requires_agent_phone(self):
        self.connect_user.bird_phone_number = False
        mock = BirdApiMock(default={'id': 'x', 'status': 'accepted'})
        with patch_bird_request(mock):
            with self.assertRaises(ValidationError):
                self.env['connect.settings'].originate_call(
                    '+31612345678', user=self.connect_user.user)
        self.assertEqual(mock.calls, [])

    def test_webhook_update_keeps_outbound_api_direction(self):
        mock = BirdApiMock(
            default={'id': 'call-orig-2', 'status': 'accepted'})
        with patch_bird_request(mock):
            self.env['connect.settings'].originate_call(
                '+31612345678', user=self.connect_user.user)
        # Subsequent voice events update the pre-created leg without
        # flipping its technical_direction.
        self.env['connect.call']._on_bird_call_event({
            'id': 'call-orig-2',
            'from': '+15550200',
            'to': '+15550100',
            'direction': 'outbound',
            'status': 'ongoing',
        }, 'voice.call.updated')
        channel = self.env['connect.channel'].search(
            [('sid', '=', 'call-orig-2')])
        self.assertEqual(len(channel), 1)
        self.assertEqual(channel.technical_direction, 'outbound-api')
        self.assertEqual(channel.status, 'in-progress')
        self.assertEqual(channel.called, '+31612345678')
        self.assertEqual(channel.to, '+15550100')

    def test_originate_national_number(self):
        partner = self.env['res.partner'].create({
            'name': 'Bird NL', 'country_id': self.env.ref('base.nl').id})
        mock = BirdApiMock(default={'id': 'call-national'})
        with patch_bird_request(mock):
            self.env['connect.settings'].originate_call(
                '06 1234.5678', res_model='res.partner', res_id=partner.id,
                user=self.connect_user.user)
        payload = mock.calls_to('POST', '/voice/calls')[0]['payload']
        self.assertEqual(self._destination(payload), '+31612345678')

    def test_originate_keeps_the_called_contact(self):
        partners = self.env['res.partner'].create([
            {'name': name, 'phone': '+31612345670'} for name in ('First', 'Second')])
        for partner in partners:
            sid = 'call-shared-%s' % partner.id
            with patch_bird_request(BirdApiMock(default={'id': sid})):
                self.env['connect.settings'].originate_call(
                    partner.phone, res_model='res.partner', res_id=partner.id,
                    user=self.connect_user.user)
            channel = self.env['connect.channel'].search([('sid', '=', sid)])
            self.assertEqual(channel.partner, partner)
            self.assertEqual(channel.call.partner, partner)

    def test_originate_rejects_empty_number_and_missing_id(self):
        user = self.connect_user.user
        mock = BirdApiMock(default={})
        with patch_bird_request(mock):
            for number in (False, '', '+'):
                with self.assertRaises(ValidationError):
                    self.env['connect.settings'].originate_call(number, user=user)
            self.assertFalse(mock.calls)
            with self.assertRaises(ValidationError):
                self.env['connect.settings'].originate_call('+31612345678', user=user)

    def test_agent_phone_matches_with_formatting(self):
        self.connect_user.bird_phone_number = '+1 555-0100'
        self.assertEqual(
            self.env['connect.user'].get_user_by_bird_number('15550100'),
            self.connect_user)

    def test_originate_rejects_national_agent_phone(self):
        self.connect_user.bird_phone_number = '06 12345678'
        mock = BirdApiMock(default={'id': 'x'})
        with patch_bird_request(mock), self.assertRaises(ValidationError):
            self.env['connect.settings'].originate_call(
                '+31612345678', user=self.connect_user.user)
        self.assertFalse(mock.calls)

    def test_originate_skips_unusable_voice_number(self):
        mock = BirdApiMock(default={'id': 'call-caller-id'})
        for number in (
                self._make_number('+15550201', 'voice', status='removed'),
                self._make_number('+15550202', 'whatsapp')):
            self.connect_user.bird_voice_number = number
            with patch_bird_request(mock):
                self.env['connect.settings'].originate_call(
                    '+31612345678', user=self.connect_user.user)
            self.assertEqual(mock.calls[-1]['payload']['from'], '+15550200')

    def test_ring_timeout_stays_in_accepted_range(self):
        Settings = self.env['connect.settings'].sudo()
        for value, sent in ((1, 5), (45, 45), (600, 120), (0, 30)):
            Settings.set_param('bird_ring_timeout', value)
            payload = Settings._build_bird_originate_payload(
                '+15550100', '+15550200', '+31612345678')
            self.assertEqual(payload['ringing_timeout_seconds'], sent)
