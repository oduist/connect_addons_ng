# -*- coding: utf-8 -*-
from odoo.tests import TransactionCase, tagged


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
