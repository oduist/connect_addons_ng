# -*- coding: utf-8 -*-
from odoo.tests import TransactionCase, new_test_user, tagged


@tagged("post_install", "-at_install")
class TestInitiationPayload(TransactionCase):
    """`build_initiation_payload` is what the conversation-initiation webhook
    returns to ElevenLabs. It must always yield a valid envelope and resolve
    dynamic variables without a provider or an ElevenLabs API call.
    """

    def _payload(self, **kw):
        return self.env["connect.elevenlabs_agent"].sudo().build_initiation_payload(**kw)

    def test_envelope_and_variables(self):
        payload = self._payload(caller="+15551234567", called="+15559999999")
        self.assertEqual(payload["type"], "conversation_initiation_client_data")
        dyn = payload["dynamic_variables"]
        for key in ("call_id", "caller_number", "called_number", "partner_name",
                    "existing_partner", "partner_phone", "greeting",
                    "previous_topics", "available_extensions", "users_directory"):
            self.assertIn(key, dyn)
        self.assertEqual(dyn["caller_number"], "+15551234567")
        self.assertEqual(dyn["called_number"], "+15559999999")

    def test_unknown_caller_is_not_registered(self):
        dyn = self._payload(caller="+19998887777", called="+15559999999")["dynamic_variables"]
        self.assertEqual(dyn["existing_partner"], "No")
        self.assertEqual(dyn["partner_name"], "Not registered")

    def test_known_partner_resolved(self):
        self.env["res.partner"].create({"name": "Jane Caller", "phone": "+15551110000"})
        dyn = self._payload(caller="+15551110000", called="+15559999999")["dynamic_variables"]
        self.assertEqual(dyn["existing_partner"], "Yes")
        self.assertEqual(dyn["partner_name"], "Jane Caller")

    def test_contact_stored_in_a_national_format_is_recognised(self):
        swiss = self.env.ref("base.ch")
        contacts = self.env["res.partner"]
        local = contacts.create({"name": "Swiss Caller", "phone": "079 500 09 92", "country_id": swiss.id})
        company = self.env.company
        lookup = self.env["connect.call"]._elevenlabs_partner
        self.assertEqual(lookup("+41795000992", company), local)
        dyn = self._payload(caller="+41795000992", called="+15559999999")["dynamic_variables"]
        self.assertEqual((dyn["existing_partner"], dyn["partner_name"]), ("Yes", "Swiss Caller"))
        # A carrier may deliver the national form of a number stored in E.164.
        company.country_id = swiss
        stored = contacts.create({"name": "Second Caller", "phone": "+41445000993"})
        self.assertEqual(lookup("044 500 09 93", company), stored)
        # One number on two contacts must not disclose either of them.
        contacts.create({"name": "Same number", "phone": "+41795000992"})
        self.assertFalse(lookup("+41795000992", company))

    def test_hidden_and_short_numbers_identify_nobody(self):
        lookup = self.env["connect.call"]._elevenlabs_partner
        for number in ("+266696687", "anonymous"):
            self.env["res.partner"].create({"name": "Hidden " + number, "phone": number})
            self.assertFalse(lookup(number, self.env.company))
        # Odoo rejects such a short search. It must not fail the delivery.
        self.assertFalse(lookup("12", self.env.company))

    def test_language_override_requires_permission_and_empty_values_are_text(self):
        self.env['res.partner'].create({'name': 'Language Caller', 'phone': '+15551110777', 'tz': False,
                                        'lang': 'en_US'})
        agent = self.env['connect.elevenlabs_agent'].sudo().create({
            'name': 'Imported', 'agent_uid': 'agent_language_initiation', 'use_context': False})
        args = dict(caller='+15551110777', called='+15559999999', agent_uid=agent.agent_uid)
        payload = self._payload(**args)
        self.assertEqual(payload['dynamic_variables']['partner_tz'], '')
        self.assertNotIn('conversation_config_override', payload)
        agent.use_context = True
        self.assertEqual(self._payload(**args)['conversation_config_override'], {'agent': {'language': 'en'}})
        agent.remote_details = '{"platform_settings": {}}'
        self.assertNotIn('conversation_config_override', self._payload(**args))

    def test_recognised_caller_is_linked_for_the_tools(self):
        partner = self.env['res.partner'].create({'name': 'Late Match', 'phone': '+15551110999'})
        agent = self.env['connect.elevenlabs_agent'].sudo().create({
            'name': 'Linking agent', 'agent_uid': 'agent_links_caller'})
        call = self.env['connect.call'].sudo().create({
            'caller': partner.phone, 'called': '+15559999999', 'direction': 'incoming',
            'status': 'in-progress', 'elevenlabs_agent': agent.id})
        call.partner = False
        self.env['connect.channel'].sudo().create({'call': call.id, 'sid': 'CAlinks'})
        dyn = self._payload(caller=partner.phone, agent_uid=agent.agent_uid,
                            call_ref=str(call.id), parent_sid='CAlinks')['dynamic_variables']
        self.assertEqual(dyn['partner_id'], str(partner.id))
        self.assertEqual(call.partner, partner)

    def test_forwarded_customer_leg_keeps_its_tools_after_the_colleague_hangs_up(self):
        agent = self.env['connect.elevenlabs_agent'].sudo().create({
            'name': 'Forward agent', 'agent_uid': 'agent_forwarded_leg'})
        call = self.env['connect.call'].sudo().create({
            'caller': '+15559999999', 'called': '+15551110777', 'direction': 'outgoing',
            'status': 'in-progress', 'elevenlabs_agent': agent.id})
        channels = self.env['connect.channel'].sudo()
        colleague = channels.create({'call': call.id, 'sid': 'CAcolleague', 'status': 'in-progress'})
        channels.create({'call': call.id, 'sid': 'CAcustomer', 'status': 'in-progress',
                         'parent_sid': colleague.sid, 'parent_channel': colleague.id})
        for source in ({'call_ref': str(call.id), 'parent_sid': 'CAcustomer'}, {'call_sid': 'CAcustomer'}):
            colleague.status = call.status = 'in-progress'
            dyn = self._payload(agent_uid=agent.agent_uid, **source)['dynamic_variables']
            self.assertEqual(dyn['sip_connect_channel_sid'], 'CAcustomer')
            colleague.status = call.status = 'completed'
            self.assertEqual(call._elevenlabs_tool_call(dyn), call)

    def test_called_number_never_identifies_a_caller_without_a_number(self):
        owner = self.env['res.partner'].create({'name': 'Number owner', 'phone': '+15551110666'})
        agent = self.env['connect.elevenlabs_agent'].sudo().create({
            'name': 'Hidden caller agent', 'agent_uid': 'agent_hidden_caller'})
        call = self.env['connect.call'].sudo().create({
            'caller': False, 'called': owner.phone, 'direction': 'incoming',
            'status': 'in-progress', 'elevenlabs_agent': agent.id})
        self.env['connect.channel'].sudo().create({'call': call.id, 'sid': 'CAhidden'})
        # The SIP leg reports the dialled number as the caller.
        dyn = self._payload(caller=owner.phone, called=agent.agent_uid, agent_uid=agent.agent_uid,
                            call_ref=str(call.id), parent_sid='CAhidden')['dynamic_variables']
        self.assertEqual((dyn['call_id'], dyn['caller_number']), (str(call.id), ''))
        self.assertEqual((dyn['partner_id'], dyn['existing_partner']), ('', 'No'))
        self.assertFalse(call.partner)

    def test_outgoing_call_identifies_the_called_contact(self):
        contacts = self.env['res.partner']
        contacts.create({'name': 'Own number', 'phone': '+15551110444'})
        customer = contacts.create({'name': 'Called Customer', 'phone': '+15551110445'})
        employee = new_test_user(self.env, login='el_outgoing_employee', groups='base.group_user')
        agent = self.env['connect.elevenlabs_agent'].sudo().create({
            'name': 'Outgoing agent', 'agent_uid': 'agent_outgoing_contact'})
        for called, partner, linked in (
                (customer.phone, customer, customer),
                ('+15551110446', employee.partner_id, contacts)):
            call = self.env['connect.call'].sudo().create({
                'caller': '+15551110444', 'called': called, 'direction': 'outgoing', 'status': 'in-progress',
                'caller_user': employee.id, 'elevenlabs_agent': agent.id})
            call.partner = False
            sid = 'CAoutgoing%s' % call.id
            self.env['connect.channel'].sudo().create({'call': call.id, 'sid': sid})
            dyn = self._payload(agent_uid=agent.agent_uid, call_ref=str(call.id), parent_sid=sid)['dynamic_variables']
            self.assertEqual(dyn['partner_id'], str(partner.id))
            self.assertEqual(call.partner, linked)

    def test_sip_call_finds_the_previous_conversation_by_the_dialled_number(self):
        partner = self.env['res.partner'].create({'name': 'Repeat Caller', 'phone': '+15551110888'})
        agent = self.env['connect.elevenlabs_agent'].sudo().create({
            'name': 'SIP agent', 'agent_uid': 'agent_sip_history'})
        values = {'partner': partner.id, 'elevenlabs_agent': agent.id, 'caller': partner.phone,
                  'called': '+15559999999', 'direction': 'incoming'}
        calls = self.env['connect.call'].sudo()
        calls.create(dict(values, status='completed', elevenlabs_conversation_id='conv_sip_before',
                          elevenlabs_summary='<p>Prices &amp; delivery</p>'))
        call = calls.create(dict(values, status='in-progress'))
        self.env['connect.channel'].sudo().create({'call': call.id, 'sid': 'CAsiphistory'})
        # ElevenLabs reports the DID as the caller and the agent ID as the called number.
        dyn = self._payload(caller='+15559999999', called=agent.agent_uid, agent_uid=agent.agent_uid,
                            call_ref=str(call.id), parent_sid='CAsiphistory')['dynamic_variables']
        self.assertEqual((dyn['caller_number'], dyn['called_number']), (partner.phone, '+15559999999'))
        self.assertEqual(dyn['previous_conversation_id'], 'conv_sip_before')
        self.assertEqual(dyn['previous_topics'], 'Prices & delivery')

    def test_zero_retention_and_completed_native_call_have_no_personal_context(self):
        agent = self.env['connect.elevenlabs_agent'].sudo().create({
            'name': 'Private agent', 'agent_uid': 'agent_private_initiation', 'zero_retention': True})
        args = dict(caller='+15551110999', called='+15559999999', call_sid='CAprivate', agent_uid=agent.agent_uid)
        calls = self.env['connect.call'].sudo()
        self.assertEqual(self._payload(**args)['dynamic_variables'], {})
        self.assertFalse(calls.search([('elevenlabs_call_sid', '=', args['call_sid'])]))
        agent.zero_retention = False
        dynamic = self._payload(**args)['dynamic_variables']
        call = calls.browse(int(dynamic['call_id']))
        self.assertEqual(self._payload(**args)['dynamic_variables']['call_id'], str(call.id))
        call.status = 'completed'
        self.assertEqual(self._payload(**args)['dynamic_variables'], {})
        self.assertFalse(calls._elevenlabs_tool_call(dynamic))
