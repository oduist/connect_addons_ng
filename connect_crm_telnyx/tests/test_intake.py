from odoo.tests import TransactionCase, tagged
from odoo.tests.common import new_test_user


@tagged('post_install', '-at_install')
class TestTelnyxCRMIntake(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        groups = 'base.group_user,connect.group_user,sales_team.group_sale_salesman_all_leads'
        cls.owner = new_test_user(cls.env, login='tnx_crm_owner', groups=groups)
        cls.peer = new_test_user(cls.env, login='tnx_crm_peer', groups=groups)
        cls.lead = cls.env['crm.lead'].create({
            'name': 'Bakery', 'phone': '+12025550180', 'company_id': cls.env.company.id,
            'description': 'Keep the original notes.'})
        cls.assistant = cls.env['connect.telnyx.ai_assistant'].with_context(skip_telnyx_ai_sync=True).create({
            'name': 'Sales assistant', 'sid': 'crm-test', 'enable_crm_tools': True,
            'structured_intake': True})
        cls.env['connect.settings'].sudo().set_param('telnyx_private_analysis', False)

    def call(self, sid, lead=None):
        call = self.env['connect.call'].create({
            'routing_company_id': self.env.company.id, 'lead': lead.id if lead else False,
            'caller': self.lead.phone, 'called': '+12025550181', 'direction': 'incoming',
            'answered_user': self.owner.id, 'telnyx_ai_conversation_id': sid,
            'telnyx_ai_assistant': self.assistant.id, 'status': 'completed'})
        self.env['connect.channel'].create({'sid': 'leg-' + sid, 'call': call.id,
                                            'caller': call.caller, 'status': 'completed'})
        return call

    def facts(self, call, product, owner=None):
        rec = self.env['connect.recording'].with_context(skip_transcription=True).create({
            'source': 'telnyx-ai', 'sid': call.telnyx_ai_conversation_id, 'call': call.id,
            'called_user': (owner or self.owner).id})
        rec._apply_telnyx_intake({'topic': 'Delivery', 'product': product, 'quantity': 2,
                                   'requested_date': '2027-01-21', 'next_step': 'Prepare quote'})
        return rec

    def test_latest_visible_call_and_recording(self):
        older = self.call('first', self.lead)
        newer = self.call('second', self.lead)
        source = self.facts(newer, 'Electric bike')
        self.facts(older, 'Road bike')
        lead = self.lead.with_user(self.owner)
        self.assertEqual(lead.telnyx_product, 'Electric bike')
        self.assertEqual(lead.telnyx_quantity, 2)
        self.assertEqual(str(lead.telnyx_requested_date), '2027-01-21')
        self.assertEqual(lead.telnyx_intake_recording, source)
        self.assertIn('Keep the original notes.', self.lead.description)
        self.assertFalse(self.lead.with_user(self.peer).telnyx_intake_recording)
        self.facts(self.call('third', self.lead), 'Hidden', self.peer)
        self.assertEqual(lead.telnyx_product, 'Electric bike')
        self.assertFalse(self.lead.with_user(self.peer).telnyx_topic)
        self.env['connect.settings'].sudo().set_param('telnyx_private_analysis', True)
        self.facts(self.call('private', self.lead), 'Private')
        self.assertNotEqual(self.lead.telnyx_product, 'Private')

    def test_no_facts_without_accessible_matching_conversation(self):
        call = self.call('abc', self.lead)
        rec = self.facts(call, 'Confirmed')
        rec.sid = 'unrelated'
        self.assertFalse(self.lead.telnyx_topic)

    def test_tool_link_comes_from_call_party(self):
        call = self.call('quoted')
        result = self.assistant._execute_tool('upsert_crm_lead', {'title': 'Request'}, 'leg-quoted')
        self.assertEqual(result['lead_id'], self.lead.id)
        self.assertEqual(call.lead, self.lead)
        other = self.call('other')
        self.assistant._execute_tool('upsert_crm_lead', {'title': 'Other', 'phone': '+12025550187'}, 'leg-other')
        self.assertFalse(other.lead)
