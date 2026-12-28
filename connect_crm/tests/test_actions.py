from odoo.addons.connect import compat
from odoo.tests import tagged

from .common import ConnectCrmTestCommon


@tagged('post_install', '-at_install', 'connect_crm_actions')
class TestCallActions(ConnectCrmTestCommon):

    def test_create_lead_button_for_incoming_sets_default_phone_caller(self):
        call = self._create_call(
            caller='+380671515151',
            called='100',
            direction='incoming',
        )
        action = call.create_lead_button()
        self.assertEqual(action['type'], 'ir.actions.act_window')
        self.assertEqual(action['res_model'], 'crm.lead')
        self.assertEqual(action['view_mode'], 'form')
        self.assertEqual(action['context']['default_phone'], '+380671515151')
        self.assertEqual(action['context']['connect_call_id'], call.id)

    def test_create_lead_button_for_outgoing_sets_default_phone_called(self):
        call = self._create_call(
            caller='200',
            called='+380671616161',
            direction='outgoing',
        )
        action = call.create_lead_button()
        self.assertEqual(action['context']['default_phone'], '+380671616161')

    def test_create_lead_button_reuses_existing_lead_by_number(self):
        existing = self._create_lead(name='Existing', phone='+380671717171')
        call = self._create_call(caller='+380671717171')
        action = call.create_lead_button()
        compat.invalidate_recordset(call, ['lead'])
        self.assertEqual(call.lead, existing)
        self.assertEqual(action['res_id'], existing.id)

    def test_create_lead_button_returns_empty_res_id_when_no_lead(self):
        call = self._create_call(caller='+380671818181')
        action = call.create_lead_button()
        self.assertFalse(action['res_id'])

    def test_unlink_crm_lead_clears_link(self):
        lead = self._create_lead(name='L1', phone='+380671919191')
        call = self._create_call(caller='+380671919191', lead=lead.id)
        self.assertEqual(call.lead, lead)
        call.unlink_crm_lead()
        self.assertFalse(call.lead)

    def test_unlinked_lead_is_not_linked_again(self):
        self._set_autocreate_flags(auto_create_leads_for_in_calls=True)
        lead = self._create_lead(name='Wrong', phone='+380671919192')
        call = self._create_call(caller='+380671919192')
        call._match_call_records()
        self.assertEqual(call.lead, lead)
        call.unlink_crm_lead()
        call._match_call_records()
        self.assertFalse(call._auto_create_lead())
        self.assertFalse(call.lead)
        action = call.create_lead_button()
        self.assertFalse(action['res_id'])
        self.assertEqual(action['context']['connect_call_id'], call.id)
        call.lead = lead
        self.assertFalse(call.lead_unlinked)

    def test_existing_lead_action_does_not_carry_call(self):
        lead = self._create_lead(name='Existing', phone='+380671919193')
        call = self._create_call(caller='+380671919193', partner=self.partner.id)
        action = call.create_lead_button()
        self.assertEqual(action['res_id'], lead.id)
        self.assertEqual(action['context'], {})

    def test_only_the_lead_button_links_a_new_lead(self):
        """Contacts opened from a call pass connect_call_id to their opportunities."""
        source = self.Source.create({'name': 'Call campaign', 'phone': '+380440000056'})
        call = self._create_call(caller='+380671919195', source=source.id)
        other = self.Lead.with_context(connect_call_id=call.id).create({'name': 'Other deal'})
        self.assertFalse(call.lead)
        self.assertFalse(other.source_id)
        lead = self.Lead.with_context(**call.create_lead_button()['context']).create({'name': 'This call'})
        self.assertEqual(call.lead, lead)

    def test_lead_is_saved_after_its_call_was_deleted(self):
        call = self._create_call(caller='+380671919194')
        context = call.create_lead_button()['context']
        call.unlink()
        lead = self.Lead.with_context(**context).create({'name': 'Late save'})
        self.assertEqual(lead.phone, '+380671919194')

    def test_get_ref_returns_lead_reference(self):
        lead = self._create_lead(name='L2', phone='+380672020202')
        call = self._create_call(caller='+380672020202', lead=lead.id)
        call._get_ref()
        self.assertTrue(call.ref)
        self.assertEqual(call.ref._name, 'crm.lead')
        self.assertEqual(call.ref.id, lead.id)

    def test_get_ref_falls_back_to_partner_when_no_lead(self):
        call = self._create_call(caller='+380672121212', partner=self.partner.id)
        call._get_ref()
        # Partner fallback comes from the core connect.call._get_ref
        self.assertTrue(call.ref)
        self.assertEqual(call.ref._name, 'res.partner')
        self.assertEqual(call.ref.id, self.partner.id)

    def test_get_widget_fields_includes_lead(self):
        self.assertIn('lead', self.Call.get_widget_fields())

    def test_connect_calls_count_updates(self):
        lead = self._create_lead(name='Stats', phone='+380672222222')
        self._create_call(caller='+380672222222', lead=lead.id)
        self._create_call(caller='+380672222222', lead=lead.id)
        compat.invalidate_recordset(lead, ['connect_calls', 'connect_calls_count'])
        self.assertEqual(len(lead.connect_calls), 2)
        self.assertEqual(lead.connect_calls_count, 2)

    def test_lead_button_keeps_contact_phone_and_offers_source(self):
        source = self.Source.create({'name': 'Button campaign', 'phone': '+380440000055'})
        call = self._create_call(caller='+380672323231', partner=self.partner.id, source=source.id)
        context = call.create_lead_button()['context']
        self.assertNotIn('default_phone', context)
        lead = self.Lead.with_context(**context).create({'name': 'From the button'})
        self.assertEqual(lead.mobile, '+380672323231')
        self.assertEqual(lead.source_id, source)
        self.assertEqual(self.partner.phone, '+380671010101')
        self.assertEqual(call.lead, lead)

    def test_merge_keeps_calls(self):
        leads = self._create_lead(name='First') + self._create_lead(name='Second', mobile='+380672323233')
        calls = self._create_call(lead=leads[0].id) + self._create_call(lead=leads[1].id)
        merged = leads.merge_opportunity()
        self.assertTrue(all(call.lead == merged for call in calls))
        self.assertEqual(merged.mobile, '+380672323233')

    def test_converting_a_lead_keeps_the_call_number(self):
        self.partner.mobile = '+380671010102'
        lead = self._create_lead(partner_id=self.partner.id, mobile='+380672323234')
        lead._handle_partner_assignment(force_partner_id=self.partner.id)
        self.assertEqual(lead.mobile, '+380672323234')

    def test_merge_into_a_shared_lead_keeps_routed_calls(self):
        office = self.env['res.company'].create({'name': 'Merge office'})
        self.salesperson.write({'company_ids': [(4, office.id)]})
        self._set_autocreate_flags(auto_create_leads_for_in_calls=True)
        call = self._create_call(routing_company_id=office.id)
        shared = self._create_lead(
            name='Web form', type='opportunity', phone=call.caller, user_id=False, company_id=False)
        # A routed call never uses a shared lead, so it gets a second one.
        call._match_call_records()
        self.assertTrue(call._auto_create_lead())
        merged = (shared + call.lead).merge_opportunity()
        self.assertEqual(merged, shared)
        self.assertEqual(merged.company_id, office)
        self.assertEqual(call.lead, merged)

    def test_merge_leaves_calls_of_another_company(self):
        office = self.env['res.company'].create({'name': 'Other office'})
        head = self._create_lead(
            name='Head', type='opportunity', user_id=False, company_id=self.env.company.id)
        tail = self._create_lead(name='Tail', user_id=False, company_id=office.id)
        call = self._create_call(lead=tail.id, routing_company_id=office.id)
        self.assertEqual((head + tail).merge_opportunity(), head)
        self.assertFalse(call.lead)
