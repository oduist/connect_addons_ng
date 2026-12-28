from unittest.mock import patch

from jinja2.exceptions import UndefinedError

from odoo import Command
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import HttpCase, TransactionCase, new_test_user, tagged
from psycopg2 import sql

from odoo.addons.connect_elevenlabs.api.client import ProviderError
from twilio.base.exceptions import TwilioRestException

from ..models.agent import REGISTER_TIMEOUT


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
        extens = self.env["connect.twilio.exten"]
        flow = self.env["connect.twilio.callflow"].create({"name": "Sales line"})
        extens.create({
            "number": "7001", "is_published": True, "model": flow._name, "res_id": flow.id,
        })
        extens.create({"number": "7002", "is_published": True})
        other = self.env["connect.twilio.callflow"].create({"name": "WhatsApp line"})
        extens.create({
            "number": "+15557770003", "is_published": True, "model": other._name, "res_id": other.id,
        })
        dyn = self.agents.build_initiation_payload(caller="+15551234567", called="+15559999999")["dynamic_variables"]
        self.assertIn('<7001> "Sales line"', dyn["available_extensions"])
        # The transfer tool can reach neither of these.
        self.assertNotIn("7002", dyn["available_extensions"])
        self.assertNotIn("+15557770003", dyn["available_extensions"])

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
        self.assertIn('connect_elevenlabs/dial_result', xml)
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
            self.assertIn('unavailable', agent.transfer(leg.sid, exten.number))
            client.assert_not_called()
            flow = self.env['connect.twilio.callflow'].create({'name': 'Transfer target'})
            exten.write({'model': flow._name, 'res_id': flow.id})
            self.assertEqual(agent.transfer(leg.sid, exten.number), 'Transfer Successful')
            client.return_value.calls.assert_called_once_with(leg.sid)
            update = client.return_value.calls.return_value.update
            update.side_effect = TwilioRestException(400, 'https://api.twilio.com/', 'private')
            result = agent.transfer(leg.sid, exten.number)
            self.assertIn('not confirmed', result)
            self.assertNotIn('private', result)
            with patch.object(type(flow), 'render', autospec=True, side_effect=UndefinedError('private')):
                result = agent.transfer(leg.sid, exten.number)
            self.assertIn('not confirmed', result)
            self.assertNotIn('private', result)
            client.return_value.calls.reset_mock()
            call.status = 'completed'
            self.assertIn('not found', agent.transfer(leg.sid, exten.number))
            client.return_value.calls.assert_not_called()

    def test_agent_reached_after_a_colleague_has_the_live_call(self):
        agent = self.agents.create({'name': 'Second', 'agent_uid': 'agent_second'})
        for outcome in ('completed', 'no-answer'):
            root, leg = 'CAroot' + outcome, 'CAleg' + outcome

            def event(sid, status, **values):
                self.calls.on_call_status(dict({
                    'CallSid': sid, 'CallStatus': status, 'Direction': 'inbound',
                    'Caller': '+15552220000', 'Called': '+15559990000'}, **values))

            event(root, 'in-progress')
            event(leg, outcome, ParentCallSid=root, Direction='outbound-dial', Called='client:nobody')
            call = self.env['connect.channel'].search([('sid', '=', root)]).call
            self.assertEqual(call.status, outcome)
            agent.render({'CallSid': root, 'Caller': '+15552220000'})
            self.assertEqual(call.status, 'in-progress')
            dyn = agent.build_initiation_payload(
                agent_uid=agent.agent_uid, call_ref=str(call.id), parent_sid=root)['dynamic_variables']
            self.assertEqual(dyn['sip_connect_channel_sid'], root)
            event(root, 'completed')
            self.assertEqual(call.status, outcome)
            # A late request must not reopen the finished call.
            agent.render({'CallSid': root, 'Caller': '+15552220000'})
            self.assertEqual(call.status, outcome)

    def test_caller_id_belongs_to_the_active_account(self):
        agent = self.agents.create({'name': 'Caller ID', 'agent_uid': 'agent_caller_id'})
        self.settings.set_param('twilio_auto_sync', False)
        self.settings.set_param('account_sid', 'AC' + 'a' * 32)
        callerids = self.env['connect.twilio.outgoing_callerid']
        number = callerids.create({
            'number': '+12125550190', 'friendly_name': 'DID', 'callerid_type': 'number', 'is_default': True,
            'twilio_account_sid': 'AC' + 'b' * 32})
        self.env['connect.twilio.exten'].create({'number': '8101'})
        self.assertEqual(agent._resolve_caller_id({'Caller': '+12125550101'}), '+12125550101')
        self.assertEqual(agent._resolve_caller_id({'Caller': 'client:ann'}), 'anonymous')
        number.twilio_account_sid = 'AC' + 'a' * 32
        self.assertEqual(agent._resolve_caller_id({'Caller': 'client:ann'}), number.number)
        # Twilio adds a plus to the calling extension.
        self.assertEqual(agent._resolve_caller_id({'Caller': '+8101'}), number.number)

    def test_number_without_destination_forgets_the_agent(self):
        agent = self.agents.create({'name': 'Number', 'agent_uid': 'agent_number'})
        number = self.env['connect.twilio.number'].create({
            'phone_number': '+12125550191', 'destination': 'elevenlabs_agent', 'elevenlabs_agent': agent.id})
        number.destination = False
        self.assertFalse(number.elevenlabs_agent)

    def test_click_to_call_asks_for_the_route_again_with_the_call_id(self):
        for ingress in ("sip", "register"):
            agent = self.agents.create({
                "name": "Click", "agent_uid": "agent_click_" + ingress, "twilio_ingress": ingress})
            exten = self.env["connect.twilio.exten"].create({
                "number": "810" + str(len(ingress)), "model": agent._name, "res_id": agent.id})
            # The phone leg does not exist yet when an originated call is rendered.
            xml = str(exten.render(request={"Caller": "101", "Called": exten.number}))
            self.assertIn("connect_elevenlabs/agent_call/%s#e=" % agent.id, xml)
            self.assertIn("<Redirect", xml)
            self.assertNotIn("<Dial", xml)

    def test_manager_extension_can_be_transferred_to(self):
        account = new_test_user(self.env, login="el_bridge_manager", groups="base.group_user")
        manager = self.env["connect.user"].create({"user": account.id, "client_enabled": False})
        exten = self.env["connect.twilio.exten"].create({
            "number": "7985", "is_published": True, "model": manager._name, "res_id": manager.id})
        self.assertEqual(self.agents._manager_extension(account), "7985")
        exten.number = "+12125550177"
        self.assertFalse(self.agents._manager_extension(account))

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
            self.assertEqual(invocation.kwargs['timeout'], REGISTER_TIMEOUT)

    def test_register_call_failure_tells_the_caller_instead_of_failing_the_webhook(self):
        agent = self.agents.create({'name': 'Register', 'agent_uid': 'agent_register', 'twilio_ingress': 'register'})
        call = self.calls.create({'caller': '+12125550101', 'called': '+12125550102'})
        channel = self.env['connect.channel'].create({'sid': 'CAregisterdown', 'call': call.id})
        # Twilio stops waiting at 15 seconds, including connecting and reading.
        self.assertLess(REGISTER_TIMEOUT * 1.5, 15)
        with patch.object(type(self.settings), '_elevenlabs_api') as factory:
            for failure in (ProviderError('register_twilio_call', 503), ProviderError('register_twilio_call'),
                            ValidationError('Set an ElevenLabs API key first.')):
                factory.return_value.request.side_effect = failure
                xml = str(agent.render({'CallSid': channel.sid}))
                self.assertIn('<Say>The assistant is unavailable.', xml)
                self.assertNotIn('<Dial', xml)
            factory.return_value.request.side_effect = None
            for empty in (b'', b' \n', b'\xff'):
                factory.return_value.request.return_value = empty
                self.assertIn('<Say>', str(agent.render({'CallSid': channel.sid})))
        # A disabled integration fails before any request. The caller hears the same message.
        self.settings.set_param('elevenlabs_enabled', False)
        self.assertIn('<Say>', str(agent.render({'CallSid': channel.sid})))
        with self.assertRaises(AccessError):
            agent.render({'CallSid': 'CAunknownleg'})


@tagged('post_install', '-at_install')
class TestDialResult(HttpCase):
    def _post(self, status):
        return self.url_open('/connect_elevenlabs/dial_result', data={'DialCallStatus': status, 'CallSid': 'CAdial'})

    def test_failed_sip_call_is_announced(self):
        settings = self.env['connect.settings'].sudo()
        settings.set_param('twilio_verify_requests', True)
        self.assertEqual(self._post('failed').status_code, 403)
        settings.set_param('twilio_verify_requests', False)
        for status in ('failed', 'busy', 'no-answer'):
            self.assertIn('The assistant is unavailable.', self._post(status).text)
        completed = self._post('completed').text
        self.assertNotIn('<Say', completed)
        self.assertIn('<Hangup', completed)


@tagged('post_install', '-at_install')
class TestAgentCall(HttpCase):
    def test_answered_click_to_call_leg_reaches_the_agent_with_its_call(self):
        settings = self.env['connect.settings'].sudo()
        agent = self.env['connect.elevenlabs_agent'].sudo().create({'name': 'Click', 'agent_uid': 'agent_click'})
        call = self.env['connect.call'].sudo().create({'caller': '101', 'called': '8101'})
        self.env['connect.channel'].sudo().create({'sid': 'CAclick', 'call': call.id})
        path = '/connect_elevenlabs/agent_call/%s' % agent.id
        data = {'CallSid': 'CAclick', 'CallStatus': 'in-progress', 'Direction': 'outbound-api',
                'Caller': '+12125550101', 'Called': 'client:ann', 'To': 'client:ann'}
        settings.set_param('twilio_verify_requests', True)
        self.assertEqual(self.url_open(path, data=data).status_code, 403)
        settings.set_param('twilio_verify_requests', False)
        self.env['base'].flush()
        xml = self.url_open(path, data=data).text
        self.assertIn('sip:agent_click@', xml)
        self.assertIn('X-Connect-Channel-Sid=CAclick', xml)
        call.invalidate_cache()
        self.assertEqual(call.elevenlabs_agent, agent)
        # Without a call ID the route would redirect to itself forever.
        self.assertEqual(self.url_open(path, data={'Caller': '+12125550101'}).status_code, 404)
