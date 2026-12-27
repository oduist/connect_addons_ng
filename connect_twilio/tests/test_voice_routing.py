"""Outbound AMD and opt-in Twilio call routing."""

from unittest.mock import MagicMock, patch
from xml.etree import ElementTree

from odoo.addons.connect.system_parameters import set_system_param
from odoo.exceptions import ValidationError
from odoo.tests import tagged

from ..models.twilio_api import TwilioTransport
from .common import TwilioTestCommon, response


@tagged('at_install', '-post_install')
class TestVoiceRouting(TwilioTestCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.settings = cls.env['connect.settings'].sudo()
        set_system_param(cls.env, 'connect.api_url', 'https://pbx.example.com/')
        cls.settings.invalidate_model(['api_url'])
        cls.settings.set_param('account_sid', 'AC' + 'a' * 32)
        cls.settings.set_param('auth_token', 'voice_test_token')
        cls.settings.set_param('twilio_verify_requests', True)
        cls.domain = cls.env['connect.twilio.domain'].with_context(no_twilio_create=True).create({
            'friendly_name': 'Voice test', 'subdomain': 'voicetest'})
        cls.agent = cls._create_connect_user(
            'tw_salesperson', username='twvoiceagenttest', domain=cls.domain.id, sip_enabled=True,
            client_enabled=True, sip_priority='1', client_priority='2', originate_provider='twilio')
        cls.env['connect.twilio.outgoing_callerid'].with_context(skip_validation=True).create({
            'friendly_name': 'Office', 'number': '+12025550129',
            'callerid_type': 'number', 'is_default': True})
        cls.flow = cls.env['connect.twilio.callflow'].create({
            'name': 'Main', 'ring_contact_manager': True, 'ring_contact_manager_timeout': 11,
            'gather_input': True, 'prompt_message': 'Press one for sales.'})
        cls.data = {'Caller': '+12025550128', 'Called': '+12025550129', 'Direction': 'inbound',
                    'CallStatus': 'in-progress'}

    def test_record_with_profile_omits_composition_and_callbacks(self):
        from .voice_profile_http import VoiceHTTP
        self.agent.record_calls = True
        self.settings.set_param('twilio_conference_outbound', False)
        self.settings.set_param('twilio_publish_voice_profiles', True)
        service = VoiceHTTP(self.settings.get_param('account_sid'))
        profile = self.env['connect.twilio.recording.configuration'].create({
            'name': 'calls', 'kind': 'Recording', 'change_note': 'Costs reviewed'})
        with patch.object(TwilioTransport, 'request', side_effect=service):
            profile.action_review()
            profile.with_context(twilio_review_revision=profile.review_revision).action_publish()
        self.settings.set_param('twilio_capture_profile_id', profile)
        result = {'sid': 'CA' + '8' * 32, 'account_sid': service.account}
        with patch.object(TwilioTransport, 'request', return_value=response(result, 201)) as http:
            self.settings.with_user(self.agent.user).originate_call(self.data['Caller'])
        data = http.call_args.kwargs['data']
        self.assertEqual(data['RecordingConfigurationId'], profile.remote_id)
        self.assertFalse(set(data).intersection({'RecordingChannels', 'RecordingTrack', 'RecordingStatusCallback'}))

    def test_sdk_originating_call_preserves_leg_and_recording_parameters(self):
        self.settings.set_param('twilio_recording_trim', 'trim-silence')
        self.agent.record_calls = True
        self.settings.set_param('twilio_conference_outbound', False)
        result = {'sid': 'CA' + '8' * 32, 'account_sid': self.settings.get_param('account_sid')}
        with patch.object(TwilioTransport, 'request', return_value=response(result, 201)) as http:
            self.settings.with_user(self.agent.user).originate_call(self.data['Caller'])
        http.assert_called_once()
        data = http.call_args.kwargs['data']
        self.assertEqual(data['To'], 'sip:' + self.agent.uri)
        self.assertEqual(data['RecordingChannels'], 'dual')
        self.assertEqual(str(data['Record']).lower(), 'true')
        self.assertEqual(data['RecordingStatusCallbackEvent'], ['completed', 'absent'])
        self.assertIn('/twilio/webhook/recordingstatus#', data['RecordingStatusCallback'])
        # The endpoint answers 503 until the media is confirmed.
        self.assertTrue(data['RecordingStatusCallback'].endswith('&rp=ct,rt,5xx&rc=2'))
        self.assertEqual(ElementTree.fromstring(data['Twiml']).find('Dial/Number').text, self.data['Caller'])
        self.assertNotIn('Url', data)

    def test_click_to_call_keeps_the_leading_zero_of_an_extension(self):
        for number, text in (('0830', 'Right'), ('830', 'Wrong')):
            app = self.env['connect.twilio.twiml'].create({
                'name': text, 'twiml': '<Response><Say>%s</Say></Response>' % text})
            self.env['connect.twilio.exten'].create({
                'number': number, 'model': 'connect.twilio.twiml', 'res_id': app.id})
        client = MagicMock()
        client.calls.create.return_value.sid = 'CA' + 'e' * 32
        client.calls.create.return_value.account_sid = self.settings.get_param('account_sid')
        with patch.object(type(self.settings), 'get_client', return_value=client):
            self.settings.with_user(self.agent.user).originate_call('0830')
        self.assertIn('Right', client.calls.create.call_args.kwargs['twiml'])
        leg = self.env['connect.channel'].search([('sid', '=', client.calls.create.return_value.sid)])
        self.assertEqual(leg.called, '0830')

    def test_unrelated_call_response_cannot_create_a_channel(self):
        client = MagicMock()
        client.calls.create.return_value.sid = 'CA' + 'c' * 32
        client.calls.create.return_value.account_sid = 'AC' + 'd' * 32
        with patch.object(type(self.settings), 'get_client', return_value=client), self.assertRaises(ValidationError):
            self.settings.with_user(self.agent.user).originate_call(self.data['Caller'])
        self.assertFalse(self.env['connect.channel'].search_count([('sid', '=', client.calls.create.return_value.sid)]))

    def test_customer_only_detection_and_agent_only_auto_answer(self):
        client = MagicMock()
        client.calls.create.return_value.sid = 'CA' + 'b' * 32
        client.calls.create.return_value.account_sid = self.settings.get_param('account_sid')
        self.assertNotIn('X-AUTOANSWER', self.settings.compute_sip_uri(self.agent.user))
        self.assertNotIn('machineDetection', self.settings.get_external_call_route(
            self.data['Caller'], self.data['Called'], 'https://pbx.example.com/'))
        self.agent.twilio_sip_auto_answer = True
        self.settings.set_param('twilio_amd', 'DetectMessageEnd')
        self.settings.set_param('twilio_amd_timeout', 14)
        with patch.object(type(self.settings), 'get_client', return_value=client):
            self.settings.with_user(self.agent.user).originate_call(self.data['Caller'])
        kwargs = client.calls.create.call_args.kwargs
        self.assertEqual(kwargs['to'], 'sip:' + self.agent.uri + '?X-AUTOANSWER=TRUE')
        self.assertNotIn('machine_detection', kwargs)
        self.assertNotIn('X-AUTOANSWER', self.agent.render(self.data))
        leg = self.env['connect.channel'].search([('sid', '=', client.calls.create.return_value.sid)])
        self.assertEqual(leg.call.status, 'queued')
        self.assertEqual(leg.call.called, self.data['Caller'])
        self.assertEqual(leg.call.caller_user, self.agent.user)
        for xml in (kwargs['twiml'], str(self.domain.originate_external_call(
                self.data['Caller'], {'Caller': 'sip:' + self.agent.uri}))):
            number = ElementTree.fromstring(xml).find('Dial/Number')
            self.assertEqual(number.get('machineDetection'), 'DetectMessageEnd')
            self.assertEqual(number.get('machineDetectionTimeout'), '14')
            self.assertIn('/twilio/webhook/amd#', number.get('amdStatusCallback'))
            self.assertEqual(number.get('amdStatusCallbackMethod'), 'POST')

    def test_detection_requires_verified_webhooks(self):
        self.settings.set_param('twilio_amd', 'Enable')
        with self.assertRaises(ValidationError):
            self.settings.set_param('twilio_verify_requests', False)
        # Settings saved before that check must not stop a customer call.
        self.env.flush_all()
        self.env.cr.execute('UPDATE connect_settings SET twilio_verify_requests = FALSE')
        self.env.invalidate_all()
        with self.assertLogs('odoo.addons.connect_twilio.models.settings', 'WARNING'):
            options = self.settings._twilio_number_options('https://pbx.example.com/')
            xml = self.settings.get_external_call_route(
                self.data['Caller'], self.data['Called'], 'https://pbx.example.com/')
        self.assertEqual(options['status_callback'], 'https://pbx.example.com/')
        self.assertFalse({'machine_detection', 'amd_status_callback'} & set(options))
        self.assertNotIn('machineDetection', xml)
        self.assertEqual(ElementTree.fromstring(xml).find('Dial/Number').text, self.data['Caller'])

    def test_mobile_leg_belongs_to_the_agent_not_to_a_contact(self):
        self.settings.set_param('fetch_call_prices', False)
        self.agent.write({'twilio_mobile_number': '+12025550127', 'twilio_mobile_fallback': True})
        # Neither the operator's own contact nor the office caller ID is the customer.
        self.env['res.partner'].create([{'name': 'Agent at home', 'phone': '+12025550127'},
                                        {'name': 'Office', 'phone': '+12025550129'}])
        inbound = dict(self.data, Caller='+12025550143')
        account = self.settings.get_param('account_sid')
        calls = self.env['connect.call'].sudo()
        root, leg = 'CA' + 'e' * 32, 'CA' + 'f' * 32
        mobile = dict(AccountSid=account, CallSid=leg, ParentCallSid=root, Direction='outbound-dial',
                      Caller='+12025550129', Called='+12025550127', To='+12025550127')
        calls.on_call_status(dict(inbound, AccountSid=account, CallSid=root, CallStatus='ringing'))
        calls.on_call_status(dict(mobile, CallStatus='in-progress'))
        channel = self.env['connect.channel'].sudo().search([('sid', '=', leg)])
        self.assertEqual((channel.called_pbx_user, channel.called_user), (self.agent, self.agent.user))
        self.assertFalse(channel.partner)
        self.assertFalse(channel.call.partner)
        self.assertIn(self.agent.user, channel.call.called_users)
        calls.on_call_status(dict(mobile, CallStatus='completed', CallDuration='9'))
        calls.on_call_status(dict(inbound, AccountSid=account, CallSid=root, CallStatus='completed',
                                  CallDuration='12'))
        self.assertEqual(channel.call.answered_user, self.agent.user)
        self.assertEqual((channel.call.direction, channel.call.status), ('incoming', 'completed'))
        self.assertFalse(channel.call.partner)

    def test_unique_manager_one_attempt_then_ivr(self):
        self.assertIn('<Gather', str(self.flow.render(self.data)))
        partner = self.env['res.partner'].create({
            'name': 'Customer', 'phone': self.data['Caller'], 'user_id': self.agent.user.id})
        xml = str(self.flow.render(self.data))
        dial = ElementTree.fromstring(xml).find('Dial')
        self.assertEqual(dial.find('Sip').text, 'sip:' + self.agent.uri)
        self.assertEqual(dial.get('timeout'), '11')
        self.assertIn('/callflow/%s/manager' % self.flow.id, dial.get('action'))
        self.assertNotIn('<Gather', xml)
        for status in ('busy', 'no-answer', 'failed'):
            xml = str(self.flow._manager_result(dict(self.data, DialCallStatus=status)))
            self.assertIn('<Gather', xml)
            self.assertNotIn('/manager', xml)
        for status in ('completed', 'canceled'):
            self.assertIn('Hangup', str(self.flow._manager_result(dict(self.data, DialCallStatus=status))))
        self.agent.client_priority = '1'
        self.agent.sip_priority = '2'
        self.assertIn('<Client', str(self.flow.render(self.data)))
        partner.copy({'name': 'Other customer', 'phone': self.data['Caller']})
        self.assertIn('<Gather', str(self.flow.render(self.data)))

    def test_mobile_between_devices_and_voicemail(self):
        self.agent.write({'twilio_mobile_number': '+12025550127', 'twilio_mobile_fallback': True,
                          'twilio_mobile_timeout': 19, 'voicemail_enabled': True})
        flows = self.env['connect.twilio.user_callflow'].search(
            [('user', '=', self.agent.id)], order='prio')
        self.assertEqual(flows.mapped('callflow_type'), ['sip', 'client', 'mobile', 'voicemail'])
        done = ','.join(map(str, flows[:2].ids))
        callback = dict(self.data, DialCallStatus='no-answer', done_callflows=done)
        xml = self.agent.on_call_action(self.agent.id, callback)
        dial = ElementTree.fromstring(xml).find('Dial')
        self.assertEqual(dial.get('timeout'), '19')
        self.assertEqual(dial.get('callerId'), '+12025550129')
        self.assertEqual(dial.find('Number').text, '+12025550127')
        self.assertNotIn('machineDetection', xml)
        self.assertIn('done_callflows=%s,%s' % (done, flows[2].id), dial.get('action'))
        for source in ('whatsapp:+12025550128', '+12025550127'):
            xml = self.agent.on_call_action(self.agent.id, dict(callback, Caller=source))
            self.assertIn('<Record', xml)
            self.assertNotIn('<Number', xml)
        self.agent.twilio_mobile_number = '+12025550129'
        xml = self.agent.on_call_action(self.agent.id, dict(callback, Called='+12025550123'))
        self.assertNotIn('<Number', xml)
        self.agent.twilio_mobile_fallback = False
        self.assertFalse(flows[2].exists())

    def test_invalid_fallback(self):
        with self.assertRaises(ValidationError):
            self.agent.write({'twilio_mobile_number': '123', 'twilio_mobile_fallback': True})
