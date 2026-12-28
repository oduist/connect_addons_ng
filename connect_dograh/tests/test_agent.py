# -*- coding: utf-8 -*-
"""Tests for connect.dograh.agent: extension linking and dialplan
generation against a mocked Dograh inbound-run webhook (ADR-041)."""
from unittest.mock import patch

from lxml import etree

from odoo.tests import new_test_user, tagged

from .common import DograhTestCommon, TEST_TOKEN, make_response

DIALPLAN_PARAMS = {
    'Caller-Unique-ID': 'uuid-test-1234',
    'Caller-Caller-ID-Number': '+37120000001',
    'Caller-Destination-Number': '9001',
}

RUN_REPLY = {
    'websocket_url':
        'wss://dograh.example.com/api/v1/telephony/ws/7/1/42',
    'workflow_run_id': 42,
}


@tagged('post_install', '-at_install', 'connect_dograh')
class TestDograhAgent(DograhTestCommon):

    def test_extension_links_agent(self):
        agent = self._create_agent()
        exten = self._create_extension(agent, '9001')
        self.assertEqual(agent.exten, exten)
        self.assertEqual(agent.exten_number, '9001')
        self.assertEqual(exten.dst, agent)

    def test_extension_dst_selection_contains_agent(self):
        selection = dict(
            self.env['connect.freeswitch.exten']._fields['dst'].selection)
        self.assertIn('connect.dograh.agent', selection)

    def test_dialplan_success(self):
        agent = self._create_agent(record_calls=False)
        exten = self._create_extension(agent, '9001')
        with patch('odoo.addons.connect_dograh.models.agent'
                   '.requests.post') as post:
            post.return_value = make_response(200, RUN_REPLY)
            dialplan = exten._generate_dialplan(DIALPLAN_PARAMS)
        # The inbound webhook carried the call identity and auth.
        args, kwargs = post.call_args
        self.assertEqual(
            args[0],
            'https://dograh.example.com/api/v1/telephony/inbound/run')
        self.assertEqual(kwargs['headers']['Authorization'],
                         'Bearer {}'.format(TEST_TOKEN))
        payload = kwargs['json']
        self.assertEqual(payload['provider'], 'freeswitch')
        self.assertEqual(payload['account_id'], 'odoo-test')
        self.assertEqual(payload['call_id'], 'uuid-test-1234')
        self.assertEqual(payload['from_number'], '+37120000001')
        self.assertEqual(payload['to_number'], '9001')
        # The dialplan forks audio to the returned media WebSocket.
        self.assertIn('dograh_agent_{}'.format(agent.id), dialplan)
        self.assertIn('expression="^9001$"', dialplan)
        self.assertIn(
            'uuid_audio_fork(${uuid} start %s mono 16k dograh {} true '
            'true 16000)' % RUN_REPLY['websocket_url'], dialplan)
        self.assertIn('odoo_dograh_run_id=42', dialplan)
        self.assertIn('<action application="park"/>', dialplan)
        self.assertNotIn('record_session', dialplan)
        self.assertIn('park_timeout=1800', dialplan)
        self.assertNotIn('sched_api', dialplan)

    def test_click_to_call_reports_the_real_caller(self):
        exten = self._create_extension(self._create_agent())
        with patch('odoo.addons.connect_dograh.models.agent.requests.post') as post:
            post.return_value = make_response(200, RUN_REPLY)
            for presented, own_number in (
                    ('9001', '1001'),
                    # A web phone user without an extension has no number. After
                    # a menu the leg presents its own address.
                    ('9001', ''), ('0a1b2c3d-web-phone', '')):
                with self.subTest(presented=presented, own_number=own_number):
                    exten._generate_dialplan({
                        **DIALPLAN_PARAMS, 'Caller-Caller-ID-Number': presented,
                        'Channel-HIT-Dialplan': 'false',
                        'variable_odoo_destination_number': '9001',
                        **({'variable_odoo_caller_id_number': own_number}
                           if own_number else {})})
                    self.assertEqual(
                        post.call_args[1]['json']['from_number'], own_number)

    def test_transferred_customer_is_the_caller(self):
        exten = self._create_extension(self._create_agent())
        # The leg to the customer still presents the company number.
        for hit, callee, expected in (
                ('false', '+37120000002', '+37120000002'),
                ('false', 'web-phone', '+37120000001'),
                ('true', '9001', '+37120000001')):
            with self.subTest(hit=hit, callee=callee), \
                    patch('odoo.addons.connect_dograh.models.agent.requests.post') as post:
                post.return_value = make_response(200, RUN_REPLY)
                exten._generate_dialplan({
                    **DIALPLAN_PARAMS, 'Channel-HIT-Dialplan': hit,
                    'Caller-Callee-ID-Number': callee})
                self.assertEqual(post.call_args[1]['json']['from_number'], expected)

    def test_handset_reports_its_extension(self):
        exten = self._create_extension(self._create_agent())
        for owner, effective, expected in (
                ({'variable_odoo_connect_user_id': '5'}, '1005', '1005'),
                # An endpoint without a user has only its own ID.
                ({'variable_odoo_connect_user_id': '',
                  'variable_odoo_endpoint_id': '7'}, '1005', '1005'),
                # The directory has a name for a web phone without a number.
                ({'variable_odoo_connect_user_id': '5'}, 'Test User', 'test-login'),
                # An outgoing route can leave the company number on other legs.
                ({}, '+37167777777', 'test-login')):
            with self.subTest(owner=owner, effective=effective), \
                    patch('odoo.addons.connect_dograh.models.agent.requests.post') as post:
                post.return_value = make_response(200, RUN_REPLY)
                exten._generate_dialplan({
                    **DIALPLAN_PARAMS, **owner, 'Caller-Caller-ID-Number': 'test-login',
                    'variable_effective_caller_id_number': effective})
                self.assertEqual(post.call_args[1]['json']['from_number'], expected)

    def test_archived_agent_does_not_start_a_run(self):
        agent = self._create_agent()
        exten = self._create_extension(agent)
        agent.active = False
        with patch('odoo.addons.connect_dograh.models.agent.requests.post') as post:
            dialplan = exten._generate_dialplan(DIALPLAN_PARAMS)
        post.assert_not_called()
        self.assertIn('hangup" data="USER_BUSY"', dialplan)

    def test_invalid_run_replies_fail_busy(self):
        exten = self._create_extension(self._create_agent())
        with patch('odoo.addons.connect_dograh.models.agent.requests.post') as post:
            for body in (None, [], 'ok', {'websocket_url': ['bad']},
                         {'websocket_url': 'https://dograh.example.com'},
                         dict(RUN_REPLY, workflow_run_id='42,invalid')):
                with self.subTest(body=body):
                    post.return_value.json.return_value = body
                    post.return_value.status_code = 200
                    dialplan = exten._generate_dialplan(DIALPLAN_PARAMS)
                    self.assertIn('hangup" data="USER_BUSY"', dialplan)
                    self.assertNotIn('uuid_audio_fork', dialplan)

    def test_media_timeout_precedes_fork(self):
        exten = self._create_extension(self._create_agent())
        with patch('odoo.addons.connect_dograh.models.agent.requests.post') as post:
            post.return_value = make_response(200, dict(RUN_REPLY, media_watchdog=True))
            dialplan = exten._generate_dialplan(DIALPLAN_PARAMS)
        self.assertLess(dialplan.index('sched_api(+30 dograh_${uuid} uuid_kill ${uuid})'),
                        dialplan.index('uuid_audio_fork'))

    def test_parked_channel_sends_frames(self):
        # mod_audio_fork plays Dograh's audio by replacing sent frames.
        exten = self._create_extension(self._create_agent())
        with patch('odoo.addons.connect_dograh.models.agent.requests.post') as post:
            post.return_value = make_response(200, RUN_REPLY)
            inbound = exten._generate_dialplan(DIALPLAN_PARAMS)
        outbound = self.env['connect.freeswitch.template']._render(
            'dialplan_dograh_outbound', {'media_watchdog': False})
        for dialplan in (inbound, outbound):
            self.assertLess(dialplan.index('data="send_silence_when_idle=-1"'),
                            dialplan.index('application="park"'))

    def test_create_extension_button_is_for_admins(self):
        view = self.env.ref('connect_dograh.view_dograh_agent_form')
        for group, visible in (('connect.group_user', False), ('connect.group_admin', True)):
            with self.subTest(group=group):
                user = new_test_user(self.env, login=group, groups='base.group_user,' + group)
                arch = self.env['connect.dograh.agent'].with_user(user).fields_view_get(
                    view_id=view.id)['arch']
                button = etree.fromstring(arch).find('.//button[@name="create_extension"]')
                # Odoo 15 keeps the node of a missing group and hides it.
                self.assertEqual(button.get('invisible') != '1', visible)

    def test_dialplan_recording_enabled(self):
        self.env['ir.config_parameter'].sudo().set_param(
            'web.base.url', 'https://odoo.example.com')
        agent = self._create_agent(record_calls=True)
        exten = self._create_extension(agent, '9002')
        with patch('odoo.addons.connect_dograh.models.agent'
                   '.requests.post') as post:
            post.return_value = make_response(200, RUN_REPLY)
            dialplan = exten._generate_dialplan(DIALPLAN_PARAMS)
        token = self.settings.get_param('freeswitch_webhook_token')
        self.assertIn('record_session', dialplan)
        self.assertIn(
            'https://odoo.example.com/freeswitch/webhook/recording/'
            '{}/${{uuid}}__dograh.wav'.format(token), dialplan)

    def test_dialplan_dograh_rejects(self):
        agent = self._create_agent()
        exten = self._create_extension(agent, '9003')
        with patch('odoo.addons.connect_dograh.models.agent'
                   '.requests.post') as post:
            post.return_value = make_response(
                200, {'error': 'phone_number_not_configured',
                      'message': 'not configured'})
            dialplan = exten._generate_dialplan(DIALPLAN_PARAMS)
        self.assertIn('hangup" data="USER_BUSY"', dialplan)
        self.assertNotIn('uuid_audio_fork', dialplan)

    def test_dialplan_dograh_unreachable(self):
        import requests as requests_lib
        agent = self._create_agent()
        exten = self._create_extension(agent, '9004')
        with patch('odoo.addons.connect_dograh.models.agent'
                   '.requests.post') as post:
            post.side_effect = requests_lib.ConnectionError('down')
            dialplan = exten._generate_dialplan(DIALPLAN_PARAMS)
        self.assertIn('hangup" data="USER_BUSY"', dialplan)

    def test_dialplan_settings_incomplete(self):
        self.settings.set_param('dograh_api_url', False)
        agent = self._create_agent()
        exten = self._create_extension(agent, '9005')
        with patch('odoo.addons.connect_dograh.models.agent'
                   '.requests.post') as post:
            dialplan = exten._generate_dialplan(DIALPLAN_PARAMS)
        post.assert_not_called()
        self.assertIn('hangup" data="USER_BUSY"', dialplan)

    def test_create_extension_action(self):
        agent = self._create_agent()
        action = agent.create_extension()
        self.assertEqual(action['res_model'], 'connect.freeswitch.exten')
        self.assertEqual(
            action['context']['default_dst'],
            'connect.dograh.agent,{}'.format(agent.id))

    def test_running_recording_continues_in_a_segment(self):
        self.env['ir.config_parameter'].sudo().set_param(
            'web.base.url', 'https://odoo.example.com')
        exten = self._create_extension(self._create_agent())
        with patch('odoo.addons.connect_dograh.models.agent.requests.post') as post:
            post.return_value = make_response(200, RUN_REPLY)
            dialplan = exten._generate_dialplan(DIALPLAN_PARAMS)
            self.assertIn('odoo_recording_state=on', dialplan)
            self.assertNotIn('stop_record_session', dialplan)
            dialplan = exten._generate_dialplan(
                dict(DIALPLAN_PARAMS, variable_odoo_recording_state='on'))
        # The new recording has to follow the fork to capture the agent.
        steps = [dialplan.index(step) for step in (
            'application="stop_record_session" data="${odoo_recording_path}"',
            'uuid_audio_fork', '/${uuid}__dograh.wav"', 'application="record_session"')]
        self.assertEqual(steps, sorted(steps))
        self.assertEqual(dialplan.count('application="record_session"'), 1)

    def test_recording_after_a_stopped_one_has_its_own_name(self):
        # The webhook drops a second upload of <uuid>.wav as a duplicate.
        exten = self._create_extension(self._create_agent())
        with patch('odoo.addons.connect_dograh.models.agent.requests.post') as post:
            post.return_value = make_response(200, RUN_REPLY)
            dialplan = exten._generate_dialplan(
                dict(DIALPLAN_PARAMS, variable_odoo_recording_state='off'))
        self.assertEqual(dialplan.count('application="record_session"'), 1)
        self.assertIn('/${uuid}__dograh.wav"', dialplan)
        self.assertNotIn('/${uuid}.wav', dialplan)

    def test_pattern_extension_uses_dialed_number(self):
        exten = self._create_extension(self._create_agent(), '90[0-9]{2}')
        with patch('odoo.addons.connect_dograh.models.agent.requests.post') as post:
            post.return_value = make_response(200, RUN_REPLY)
            dialplan = exten._generate_dialplan(DIALPLAN_PARAMS)
        self.assertEqual(post.call_args[1]['json']['to_number'], '9001')
        self.assertIn('expression="^9001$"', dialplan)

    def test_duplicate_has_no_extension(self):
        agent = self._create_agent()
        exten = self._create_extension(agent)
        self.assertFalse(agent.copy().exten)
        self.assertEqual(agent.exten, exten)
