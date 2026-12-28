# -*- coding: utf-8 -*-
"""User call steps, web phone calls and dialplans on retried and sparse events."""
from odoo.exceptions import AccessError, ValidationError
from odoo.models import check_method_name
from odoo.tests import new_test_user, tagged

from .common import VonageTestCommon, make_channel_event


@tagged('at_install', '-post_install')
class TestVonageVoiceRouting(VonageTestCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.agent = cls._create_connect_user(
            'vonage_agent', voicemail_enabled=True, record_calls=False)
        cls.caller = cls._create_connect_user('vonage_caller', record_calls=False)
        cls.exten = cls.env['connect.vonage.exten'].create({
            'number': '10001', 'model': 'connect.user', 'res_id': cls.agent.id})
        cls.env['connect.vonage.number'].create({
            'phone_number': '+15550001111', 'destination': 'user', 'user': cls.agent.id})

    def _leg_event(self, status, uuid='leg-client', **kwargs):
        return make_channel_event(
            uuid=uuid, from_='15550001111', to=self.agent.vonage_username,
            status=status, direction='outbound', **kwargs)

    def _actions(self, ncco):
        return [action['action'] for action in ncco]

    def _client_call(self, to, **kwargs):
        return self.env['connect.user']._vonage_on_client_call(dict({
            'uuid': 'leg-web', 'conversation_uuid': 'conv-1',
            'from_user': self.caller.vonage_username, 'to': to}, **kwargs))

    def test_retried_answer_request_rings_the_user_again(self):
        Number = self.env['connect.vonage.number']
        self.assertIn('connect', self._actions(Number._route_call(make_channel_event())))
        retried = self._actions(Number._route_call(make_channel_event()))
        self.assertIn('connect', retried)
        self.assertNotIn('record', retried)

    def test_repeated_leg_failure_keeps_the_voicemail(self):
        self.env['connect.vonage.number']._route_call(make_channel_event())
        User = self.env['connect.user']
        first = User._on_vonage_call_action(self.agent.id, self._leg_event('timeout'))
        self.assertIn('record', self._actions(first))
        # Vonage repeats the event when it did not receive the answer.
        retried = User._on_vonage_call_action(self.agent.id, self._leg_event('timeout'))
        self.assertEqual(retried, first)
        # Another final status of the leg must not replace the voicemail.
        self.assertIsNone(
            User._on_vonage_call_action(self.agent.id, self._leg_event('unanswered')))

    def test_internal_call_rings_once_before_voicemail(self):
        first = self._client_call('10001')
        self.assertEqual(self._actions(first), ['connect'])
        self.env['connect.call']._vonage_on_voice_event(make_channel_event(
            uuid='leg-web', from_=self.caller.vonage_username, to='10001'))
        after = self.env['connect.user']._on_vonage_call_action(
            self.agent.id, self._leg_event('timeout'))
        self.assertNotIn('connect', self._actions(after))
        self.assertIn('record', self._actions(after))

    def test_web_phone_number_survives_an_earlier_status_event(self):
        self.env['connect.call']._vonage_on_voice_event(make_channel_event(
            uuid='leg-web', from_=self.caller.vonage_username, to=''))
        self.env['connect.vonage.outgoing_callerid'].create({
            'friendly_name': 'Main', 'number': '+15550001111', 'is_default': True})
        ncco = self._client_call('+1 (555) 999-8888')
        self.assertEqual(ncco[-1]['endpoint'], [{'type': 'phone', 'number': '15559998888'}])
        channel = self.env['connect.channel'].search([('sid', '=', 'leg-web')])
        self.assertEqual(len(channel), 1)
        self.assertEqual(channel.called, '+15559998888')
        self.assertEqual(channel.caller_pbx_user, self.caller)

    def test_own_number_is_not_the_contact_of_the_call(self):
        # Vonage needs a phone number, so an internal call shows our own one.
        self.env['res.partner'].create({'name': 'Own company', 'phone': '+15550001111'})
        self._client_call('10001')
        Call = self.env['connect.call']
        Call._vonage_on_voice_event(make_channel_event(
            uuid='leg-web', from_=self.caller.vonage_username, to='10001'))
        Call._vonage_on_voice_event(self._leg_event('ringing'))
        leg = self.env['connect.channel'].search([('sid', '=', 'leg-client')])
        self.assertEqual(leg.called_pbx_user, self.agent)
        self.assertFalse(leg.partner)
        self.assertEqual(leg.call.direction, 'internal')
        self.assertFalse(leg.call.partner)

    def test_contact_saved_while_phones_ring_is_kept(self):
        Call = self.env['connect.call']
        number = '+15550007771'
        Call._vonage_on_voice_event(make_channel_event(
            uuid='in-1', conversation_uuid='conv-new', from_=number[1:]))
        saved = self.env['res.partner'].create({'name': 'Saved', 'phone': number})
        Call._vonage_on_voice_event(make_channel_event(
            uuid='in-2', conversation_uuid='conv-new', from_=number[1:],
            to=self.agent.vonage_username, direction='outbound', status='ringing'))
        leg = self.env['connect.channel'].search([('sid', '=', 'in-2')])
        self.assertEqual((leg.partner, leg.call.partner), (saved, saved))

    def test_number_is_stored_in_e164(self):
        # A call to a number without the plus would find no destination.
        with self.assertRaises(ValidationError):
            self.env['connect.vonage.number'].create({'phone_number': '15550009999'})

    def test_custom_data_as_text(self):
        self.assertEqual(
            self._actions(self._client_call('', custom_data='{"to": "10001"}')), ['connect'])

    def test_empty_or_broken_voicemail_prompt_still_records(self):
        for prompt in (False, '{{ user.env.cr }}', '{% broken'):
            self.agent.voicemail_prompt = prompt
            ncco = []
            self.agent._vonage_render_voicemail(ncco, {}, {})
            self.assertEqual(self._actions(ncco), ['record'], prompt)
        self.agent.write({'voicemail_prompt': 'Call {{ user.name }}', 'language': 'de-DE'})
        ncco = []
        self.agent._vonage_render_voicemail(ncco, {}, {})
        self.assertEqual(ncco[0]['text'], 'Call {}'.format(self.agent.name))
        self.assertEqual(ncco[0]['language'], 'de-DE')

    def test_ring_timeout_stays_in_the_accepted_range(self):
        for value, expected in ((0, 1), (45, 45), (300, 120)):
            self.agent.vonage_client_ring_timeout = value
            ncco = []
            self.agent._vonage_render_client(ncco, make_channel_event(), {})
            self.assertEqual(ncco[-1]['timeout'], expected)

    def test_sip_address_is_not_a_caller_number(self):
        ncco = []
        self.agent._vonage_render_client(
            ncco, {'from': 'sip:+15551234567@10.0.0.1'}, {})
        self.assertNotEqual(ncco[-1].get('from'), '1555123456710001')

    def test_callflow_uses_a_real_caller_number(self):
        self.env['connect.vonage.outgoing_callerid'].search([]).unlink()
        self.env['connect.vonage.outgoing_callerid'].create({
            'friendly_name': 'Main', 'number': '+15550001111', 'is_default': True})
        flow = self.env['connect.vonage.callflow'].create({
            'name': 'Ring', 'prompt_message': False, 'ring_users': [(6, 0, self.agent.ids)]})
        self.assertEqual(flow._render({})[0]['from'], '15550001111')

    def test_callflow_rings_a_withheld_caller_without_a_default_number(self):
        self.env['connect.vonage.outgoing_callerid'].search([]).unlink()
        flow = self.env['connect.vonage.callflow'].create({
            'name': 'Ring', 'prompt_message': False, 'ring_users': [(6, 0, self.agent.ids)],
            'voicemail_enabled': True, 'voicemail_prompt': 'Leave a message'})
        ncco = flow._render({})
        self.assertEqual(self._actions(ncco), ['connect', 'talk', 'record'])
        self.assertTrue(ncco[0]['randomFromNumber'])
        # The voicemail must wait until nobody has answered.
        self.assertEqual(ncco[0]['eventType'], 'synchronous')
        self.assertNotIn('from', ncco[0])

    def test_web_phone_number_is_normalized_or_refused(self):
        self.env['connect.vonage.outgoing_callerid'].search([]).unlink()
        self.env['connect.vonage.outgoing_callerid'].create({
            'friendly_name': 'Main', 'number': '+15550001111', 'is_default': True})
        ncco = self._client_call('4402079460958', uuid='leg-zero')
        self.assertEqual(ncco[-1]['endpoint'][0]['number'], '442079460958')
        self.assertEqual(
            self._actions(self._client_call('#31#442079460958', uuid='leg-code')), ['talk'])

    def test_web_phone_national_number_uses_the_company_country(self):
        self.env['connect.vonage.outgoing_callerid'].search([]).unlink()
        self.env['connect.vonage.outgoing_callerid'].create({
            'friendly_name': 'Main', 'number': '+15550001111', 'is_default': True})
        company = self.caller.user.company_id
        company.country_id = self.env.ref('base.uk')
        ncco = self._client_call('02079460958', uuid='leg-national')
        self.assertEqual(ncco[-1]['endpoint'][0]['number'], '442079460958')
        company.country_id = False
        self.env.user.company_id.country_id = False
        self.assertEqual(
            self._actions(self._client_call('02079460958', uuid='leg-unknown')), ['talk'])

    def test_call_limit_stays_in_the_accepted_range(self):
        for value, expected in (('0', 7200), ('600', 600), ('14400', 7200)):
            self.env['ir.config_parameter'].sudo().set_param(
                'connect.call_duration_limit', value)
            self.settings.invalidate_cache(['call_duration_limit'])
            self.assertEqual(self.settings._vonage_call_limit(), expected)

    def test_gather_timeout_stays_in_the_accepted_range(self):
        flow = self.env['connect.vonage.callflow'].create({
            'name': 'Slow', 'gather_input': True})
        for value, expected in ((0, 1), (30, 30), (900, 600)):
            flow.gather_timeout = value
            self.assertEqual(flow._render({})[-1]['dtmf']['timeOut'], expected)

    def test_extension_is_not_sent_as_a_caller_number(self):
        self.env['connect.vonage.outgoing_callerid'].search([]).unlink()
        self.env['connect.vonage.outgoing_callerid'].create({
            'friendly_name': 'Main', 'number': '+15550001111', 'is_default': True})
        self.env['connect.vonage.exten'].create({
            'number': '10009', 'model': 'connect.user', 'res_id': self.caller.id})
        ncco = []
        self.agent._vonage_render_client(
            ncco, {'from': self.caller.vonage_username}, {})
        self.assertEqual(ncco[-1]['from'], '15550001111')

    def test_web_phone_call_logs_a_long_extension(self):
        self._client_call('10001', uuid='leg-exten')
        self.assertEqual(self.env['connect.channel'].search(
            [('sid', '=', 'leg-exten')]).called, '10001')

    def test_greeting_is_played_on_an_internal_call(self):
        self.agent.greeting_message = 'Welcome'
        self.assertEqual(
            self._actions(self._client_call('10001')), ['talk', 'connect'])

    def test_user_can_be_created_before_the_first_sync(self):
        self.settings.set_param('vonage_auto_sync', True)
        self.settings.set_param('vonage_application_id', False)
        odoo_user = new_test_user(self.env, login='vonage_early')
        with self.mock_vonage_client() as client:
            user = self.env['connect.user'].create({
                'user': odoo_user.id, 'vonage_username': 'vonageearly'})
            client.users.create_user.assert_not_called()
        self.assertFalse(user.vonage_user_id)

    def test_callflow_without_a_reachable_phone_takes_voicemail(self):
        self.agent.vonage_client_enabled = False
        flow = self.env['connect.vonage.callflow'].create({
            'name': 'Ring', 'prompt_message': False, 'ring_users': [(6, 0, self.agent.ids)],
            'voicemail_enabled': True, 'voicemail_prompt': 'Leave a message'})
        self.assertEqual(self._actions(flow._render(make_channel_event())), ['talk', 'record'])

    def test_speech_choice_ignores_case(self):
        flow = self.env['connect.vonage.callflow'].create({
            'name': 'IVR', 'gather_input': True, 'gather_input_type': 'speech',
            'invalid_input_message': False,
            'choices': [(0, 0, {'choice_digits': '1', 'speech': 'Agent', 'exten': self.exten.id})]})
        result = flow._gather_action(
            flow.id, {'speech': {'results': [{'text': 'the agent please'}]}})
        self.assertIn('connect', self._actions(result))
        result = flow._gather_action(flow.id, {'dtmf': {'digits': '9'}})
        self.assertTrue(all(a['text'] for a in result if a['action'] == 'talk'))

    def test_python_app_functions_see_the_request(self):
        app = self.env['connect.ncco'].create({
            'name': 'Function', 'code_type': 'nccopy',
            'nccopy': "def pick():\n    return request['from']\n"
                      "ncco = [{'action': 'talk', 'text': pick()}]"})
        self.assertEqual(app._render({'from': '1555'})[0]['text'], '1555')

    def test_extension_form_does_not_run_code(self):
        app = self.env['connect.ncco'].create({
            'name': 'Writer', 'code_type': 'nccopy',
            'nccopy': "env['res.partner'].create({'name': 'Vonage side effect'})\nncco = []"})
        exten = self.env['connect.vonage.exten'].create({
            'number': '10002', 'model': 'connect.ncco', 'res_id': app.id})
        self.assertTrue(exten.dialplan)
        self.assertFalse(self.env['res.partner'].search_count(
            [('name', '=', 'Vonage side effect')]))

    def test_block_template_is_saved_and_static_json_is_checked(self):
        app = self.env['connect.ncco'].create({
            'name': 'Blocks',
            'ncco': '[{% if vip %}{"action": "talk", "text": "Hi"}{% endif %}]'})
        self.assertEqual(app._render({}), [])
        script = self.env['connect.ncco'].create({
            'name': 'Script', 'code_type': 'nccopy', 'ncco': 'not json'})
        with self.assertRaises(ValidationError):
            script.code_type = 'ncco'

    def test_duplicated_records_do_not_keep_the_extension(self):
        self.env['connect.vonage.exten'].create([{'number': '999'}, {'number': '1000'}])
        numbers = [exten.copy().number for exten in self.env['connect.vonage.exten'].search(
            [('number', 'in', ['999', '1000'])])]
        self.assertEqual(sorted(numbers), ['1001', '1002'])
        flow = self.env['connect.vonage.callflow'].create({'name': 'Original'})
        self.env['connect.vonage.exten'].create({
            'number': '10003', 'model': flow._name, 'res_id': flow.id})
        self.assertTrue(flow.exten)
        self.assertFalse(flow.copy().exten)

    def test_vonage_account_follows_the_user(self):
        user = self._create_connect_user('vonage_late', vonage_username=False)
        self.settings.set_param('vonage_auto_sync', True)
        with self.mock_vonage_client() as client:
            client.users.create_user.return_value.id = 'USR-late'
            user.vonage_username = 'vonagelate'
            self.assertEqual(user.vonage_user_id, 'USR-late')
            user.unlink()
            client.users.delete_user.assert_called_once_with('USR-late')

    def test_webhook_handlers_are_not_callable_over_rpc(self):
        for model, names in {
            'connect.call': ['_vonage_on_voice_event'],
            'connect.channel': ['_vonage_on_voice_event'],
            'connect.recording': ['_vonage_on_recording_event', '_vonage_on_vm_recording_event'],
            'connect.user': ['_vonage_on_client_call', '_on_vonage_call_action', '_render_vonage'],
            'connect.vonage.number': ['_route_call', '_render', '_sync'],
            'connect.vonage.callflow': ['_gather_action', '_on_call_action', '_render'],
            'connect.vonage.exten': ['_render'],
            'connect.ncco': ['_render', '_render_ncco', '_render_python'],
        }.items():
            for name in names:
                with self.subTest(model=model, name=name):
                    self.assertTrue(callable(getattr(self.env[model], name)))
                    self.assertFalse(hasattr(self.env[model], name[1:]))
                    with self.assertRaises(AccessError):
                        check_method_name(name)
