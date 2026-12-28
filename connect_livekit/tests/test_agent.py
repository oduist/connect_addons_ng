from unittest.mock import MagicMock

from odoo.tests import tagged
from odoo.exceptions import ValidationError

from .common import LivekitTestCommon


@tagged('at_install', '-post_install')
class TestLivekitAgent(LivekitTestCommon):

    def test_tool_token_generated(self):
        agent = self._create_agent()
        self.assertTrue(agent.sudo().tool_token)

    def test_rotate_tool_token(self):
        agent = self._create_agent()
        old = agent.sudo().tool_token
        agent.action_rotate_tool_token()
        self.assertNotEqual(agent.sudo().tool_token, old)

    def test_time_limit_constraint(self):
        with self.assertRaises(ValidationError):
            self._create_agent(time_limit_secs=10)
        with self.assertRaises(ValidationError):
            self._create_agent(time_limit_secs=99999)

    def test_enabled_tools_contact_only(self):
        agent = self._create_agent(
            enable_contact_tools=True,
            enable_crm_tools=True, enable_helpdesk_tools=True)
        tools = agent._enabled_tools()
        self.assertIn('lookup_contact', tools)
        self.assertIn('add_contact_note', tools)
        for model, helper, tool in (
                ('crm.lead', 'get_lead_by_number', 'upsert_crm_lead'),
                ('helpdesk.ticket', 'get_ticket_by_number', 'upsert_helpdesk_ticket')):
            available = model in self.env and hasattr(self.env[model], helper)
            self.assertEqual(tool in tools, available)
            if not available:
                result = agent._execute_tool(
                    tool, {'phone': self.partner.phone, 'title': 'Demo'})
                self.assertFalse(result['ok'])

    def test_config_payload_shape(self):
        agent = self._create_agent(voice='alloy', llm_model='gpt-4o-mini')
        self.settings.sudo().set_param('deepgram_api_key', 'dg-key')
        payload = agent._agent_config_payload()
        self.assertEqual(payload['id'], agent.id)
        self.assertEqual(payload['llm_model'], 'gpt-4o-mini')
        self.assertIn('/livekit/webhook/agent/{}'.format(agent.id),
                      payload['webhook_base'])
        self.assertEqual(payload['tool_token'], agent.sudo().tool_token)
        self.assertEqual(payload['keys']['deepgram'], 'dg-key')

    def test_execute_tool_unknown(self):
        agent = self._create_agent()
        with self.assertRaises(ValidationError):
            agent._execute_tool('drop_table', {})

    def test_execute_tool_disabled_contact(self):
        agent = self._create_agent(enable_contact_tools=False)
        with self.assertRaises(ValidationError):
            agent._execute_tool('lookup_contact', {})

    def test_execute_lookup_contact(self):
        agent = self._create_agent(enable_contact_tools=True)
        result = agent._execute_tool(
            'lookup_contact', {'phone': self.partner.phone})
        self.assertTrue(result['found'])
        self.assertEqual(result['partner_id'], self.partner.id)

    def test_execute_add_contact_note(self):
        agent = self._create_agent(enable_contact_tools=True)
        result = agent._execute_tool(
            'add_contact_note',
            {'phone': self.partner.phone, 'note': 'Called about invoice'})
        self.assertTrue(result['ok'])
        messages = self.partner.message_ids.filtered(
            lambda m: 'invoice' in (m.body or ''))
        self.assertTrue(messages)

    def test_tools_fall_back_to_the_live_caller(self):
        agent = self._create_agent()
        self.env['connect.channel'].create({
            'sid': 'SIP_live', 'technical_direction': 'inbound',
            'caller': self.partner.phone, 'called': '+15550000001'})
        self.assertEqual(agent._live_phone('SIP_live'), self.partner.phone)
        result = agent._execute_tool('lookup_contact', {'phone': ''}, 'SIP_live')
        self.assertEqual(result['partner_id'], self.partner.id)
        self.env['connect.channel'].create({
            'sid': 'SIP_hidden', 'technical_direction': 'inbound',
            'caller': 'anonymous', 'called': '+15550000001'})
        self.assertEqual(agent._live_phone('SIP_hidden'), '')

    def test_new_lead_keeps_the_main_phone_of_the_contact(self):
        agent = self._create_agent(enable_crm_tools=True)
        if 'upsert_crm_lead' not in agent._enabled_tools():
            self.skipTest('Connect CRM is not installed')
        main_phone = self.partner.phone
        self.partner.mobile = '+15551230009'
        result = agent._execute_tool(
            'upsert_crm_lead', {'phone': self.partner.mobile, 'title': 'Demo'})
        lead = self.env['crm.lead'].browse(result['lead_id'])
        self.assertEqual(lead.partner_id, self.partner)
        self.assertEqual(self.partner.phone, main_phone)
        self.assertEqual(lead.mobile, '+15551230009')
        self.assertFalse(lead.user_id)

    def test_new_lead_stores_the_number_of_the_call(self):
        agent = self._create_agent(enable_crm_tools=True)
        if 'upsert_crm_lead' not in agent._enabled_tools():
            self.skipTest('Connect CRM is not installed')
        main_phone = self.partner.phone
        self.partner.mobile = '+15551230009'
        self.env['connect.channel'].create({
            'sid': 'SIP_mobile', 'technical_direction': 'inbound',
            'caller': self.partner.mobile, 'called': '+15550000001'})
        payload = {'phone': '', 'title': 'Demo'}
        result = agent._execute_tool('upsert_crm_lead', payload, 'SIP_mobile')
        lead = self.env['crm.lead'].browse(result['lead_id'])
        self.assertEqual(lead.partner_id, self.partner)
        self.assertEqual(lead.mobile, '+15551230009')
        self.assertEqual(self.partner.phone, main_phone)
        # Connect CRM looks for the lead by the number of the call.
        self.assertEqual(
            self.env['crm.lead'].get_lead_by_number('+15551230009'), lead)
        self.assertEqual(
            agent._execute_tool('upsert_crm_lead', payload, 'SIP_mobile'),
            result)

    def test_wizard_accepts_formatted_number(self):
        trunk = self._create_trunk(outbound_trunk_sid='ST_out')
        callerid = self.env['connect.livekit.outgoing_callerid'].create({
            'friendly_name': 'Main', 'number': '+15550000001',
            'trunk': trunk.id})
        wizard = self.env['connect.livekit.ai_call_wizard'].create({
            'agent': self._create_agent().id, 'caller_id': callerid.id,
            'to_number': '+1 (555) 999.88-77'})
        with self.mock_api(
                return_value=MagicMock(sip_call_id='CALL_ai')) as api:
            wizard.action_call()
            self.assertEqual(api.call_args.args[1].sip_call_to, '+15559998877')
            wizard.to_number = 'sales'
            api.reset_mock()
            with self.assertRaises(ValidationError):
                wizard.action_call()
        api.assert_not_called()

    def test_wizard_links_the_contact_by_number(self):
        trunk = self._create_trunk(outbound_trunk_sid='ST_out')
        callerid = self.env['connect.livekit.outgoing_callerid'].create({
            'friendly_name': 'Main', 'number': '+15550000001',
            'trunk': trunk.id})
        agent = self._create_agent()
        wizard = self.env['connect.livekit.ai_call_wizard'].create({
            'agent': agent.id, 'caller_id': callerid.id,
            'to_number': self.partner.phone})
        with self.mock_api(
                return_value=MagicMock(sip_call_id='CALL_known')) as api:
            wizard.action_call()
            self.assertEqual(self.env['connect.channel'].search(
                [('sid', '=', 'CALL_known')]).partner, self.partner)
            agent.active = False
            api.reset_mock()
            with self.assertRaises(ValidationError):
                wizard.action_call()
        api.assert_not_called()

    def test_failed_ai_dial_closes_the_room(self):
        trunk = self._create_trunk(outbound_trunk_sid='ST_out')
        callerid = self.env['connect.livekit.outgoing_callerid'].create({
            'friendly_name': 'Main', 'number': '+15550000001',
            'trunk': trunk.id})
        wizard = self.env['connect.livekit.ai_call_wizard'].create({
            'agent': self._create_agent().id, 'caller_id': callerid.id,
            'to_number': '+15559998877'})
        rooms = []

        def _api(path, request):
            if path == 'room.create_room':
                rooms.append(request.name)
            if path == 'sip.create_sip_participant':
                raise ValidationError('refused')
            return MagicMock()

        with self.mock_api(side_effect=_api):
            with self.assertRaises(ValidationError):
                wizard.action_call()
        undone = self.run_livekit_rollback()
        self.assertEqual([(path, request.room) for path, request in undone],
                         [('room.delete_room', rooms[0])])
