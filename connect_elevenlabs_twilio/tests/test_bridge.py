from unittest.mock import patch

from odoo import Command
from odoo.exceptions import AccessError
from odoo.tests import TransactionCase, new_test_user, tagged
from psycopg2 import sql


@tagged('post_install', '-at_install')
class TestBridge(TransactionCase):
    def setUp(self):
        super().setUp()
        self.settings = self.env['connect.settings'].sudo()
        self.agents = self.env['connect.elevenlabs_agent'].sudo()
        self.calls = self.env['connect.call'].sudo()

    def test_legacy_view_alias_waits_for_the_bridge_fields(self):
        name = 'elevenlabs_user_form'
        view = self.env.ref('connect_elevenlabs_twilio.' + name)
        if not self.env.ref('connect_elevenlabs.' + name, raise_if_not_found=False):
            self.env['ir.model.data'].create({
                'module': 'connect_elevenlabs', 'name': name, 'model': 'ir.ui.view',
                'res_id': view.id, 'noupdate': True})
        self.assertEqual(self.env.ref('connect_elevenlabs.' + name), view)
        parent = self.env.ref('connect_elevenlabs.connect_elevenlabs_agent_form')
        query = self.env['ir.ui.view']._get_filter_xmlid_query()
        modules = ('connect', 'connect_elevenlabs', 'connect_twilio', None)
        for loaded in (False, True):
            selected = modules + (('connect_elevenlabs_twilio',) if loaded else ())
            self.env.cr.execute(query, {'res_ids': (parent.id, view.id), 'modules': selected})
            ids = {row[0] for row in self.env.cr.fetchall()}
            self.assertIn(parent.id, ids)
            self.assertEqual(view.id in ids, loaded)

    def test_transfer_requires_authenticated_webhook(self):
        reader = new_test_user(self.env, login='el_bridge_reader', groups='connect.group_user')
        with self.assertRaises(AccessError):
            self.agents.with_user(reader).transfer('CAexample', '123')
        tool = self.env.ref('connect_elevenlabs_twilio.agent_tool_transfer_to_exten')
        schema = tool._compute_agent_tools_config()['api_schema']
        self.assertEqual(schema['request_body_schema']['properties']['channel_sid']['dynamic_variable'],
                         'sip_connect_channel_sid')

    def test_published_extension_listed(self):
        # is_published is the field the add-on re-adds to connect.twilio.exten.
        self.env["connect.twilio.exten"].create({
            "number": "7001", "is_published": True,
        })
        dyn = self.agents.build_initiation_payload(caller="+15551234567", called="+15559999999")["dynamic_variables"]
        self.assertIn("7001", dyn["available_extensions"])

    def test_agent_routing_and_publication(self):
        voice = self.env['connect.elevenlabs_voice'].create({'name': 'Test', 'voice_id': 'test-route'})
        agent = self.agents.with_context(skip_elevenlabs=True).create({
            'name': 'Reception', 'voice': voice.id, 'prompt': 'Hello',
            'agent_uid': 'agent_test', 'el_virtual_number_uid': 'virtual_test',
            'additional_languages': [Command.set([self.env['res.lang'].search([], limit=1).id])],
            'model': 'eleven_turbo_v2_5', 'turn_timeout': 5, 'silence_end_call_timeout': 20,
        })
        duplicate = agent.copy()
        self.assertFalse(duplicate.el_virtual_number_uid)
        self.assertFalse(duplicate.agent_uid)
        call = self.calls.create({'caller': '+15552220000', 'called': '+15559990000'})
        leg = self.env['connect.channel'].create({'sid': 'CAparent', 'call': call.id})
        xml = str(agent.render({'CallSid': leg.sid, 'Caller': call.caller, 'Called': call.called}))
        self.assertIn('sip:agent_test@', xml)
        self.assertIn('X-Connect-Channel-Sid=CAparent', xml)
        dyn = agent.build_initiation_payload(call_ref=call.id, call_sid='CAchild')['dynamic_variables']
        self.assertEqual(dyn['sip_connect_channel_sid'], leg.sid)
        self.assertEqual(dyn['sip_connect_call_ref'], str(call.id))
        config = agent._build_conversational_config()
        self.assertEqual(config['tts']['model_id'], agent.model)
        self.assertEqual(config['turn'], {'turn_timeout': 5, 'silence_end_call_timeout': 20, 'turn_eagerness': 'normal'})
        exten = self.env['connect.twilio.exten'].create({'number': '7983'})
        with patch.object(type(self.settings), 'get_client') as client:
            agent.transfer(leg.sid, exten.number)
            client.assert_not_called()
            exten.is_published = True
            self.assertEqual(agent.transfer(leg.sid, exten.number), 'Transfer Successful')
            client.return_value.calls.assert_called_once_with(leg.sid)
            call.status = 'completed'
            self.assertIn('not found', agent.transfer(leg.sid, exten.number))
            client.return_value.calls.assert_called_once_with(leg.sid)

    def test_register_call_is_opt_in_and_returns_provider_twiml(self):
        agent = self.agents.create({'name': 'Register', 'agent_uid': 'agent_register', 'twilio_ingress': 'register'})
        call = self.calls.create({'caller': '+12125550101', 'called': '+12125550102'})
        channel = self.env['connect.channel'].create({'sid': 'CAregister', 'call': call.id})
        with patch.object(type(self.settings), '_elevenlabs_api') as factory:
            factory.return_value.request.return_value = b'<Response><Connect/></Response>'
            result = agent.render({'CallSid': channel.sid})
            self.assertEqual(result, '<Response><Connect/></Response>')
            invocation = factory.return_value.request.call_args
            self.assertEqual(invocation.args[0], 'register_twilio_call')
            self.assertTrue(invocation.kwargs['binary'])
            init = invocation.kwargs['body']['conversation_initiation_client_data']
            self.assertEqual(init['dynamic_variables']['sip_connect_channel_sid'], channel.sid)
