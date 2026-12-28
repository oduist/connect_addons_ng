from unittest.mock import patch

from odoo.exceptions import ValidationError
from odoo.tests import tagged

from .common import ConnectCrmTestCommon


@tagged('post_install', '-at_install', 'connect_crm_autocreate')
class TestAutoCreateLead(ConnectCrmTestCommon):

    def test_display_only_caller_does_not_match_or_fill_a_phone(self):
        self._set_autocreate_flags(auto_create_leads_for_in_calls=True)
        call = self._create_call(caller='Anonymous caller')
        with patch.object(type(call), '_get_contact_number', return_value=False), \
                patch.object(type(self.env['crm.lead']), 'get_lead_by_number') as lookup:
            call._match_call_records()
            self.assertNotIn('default_phone', call.create_lead_button()['context'])
            lookup.assert_not_called()
            self.assertTrue(call._auto_create_lead())
        self.assertEqual(call.lead.name, call.caller)
        self.assertFalse(call.lead.phone)

    def test_scoped_calls_use_the_route_company_on_both_directions(self):
        office = self.env['res.company'].create({'name': 'Customer response team'})
        self._set_autocreate_flags(auto_create_leads_for_in_calls=True, auto_create_leads_for_out_calls=True)
        for direction in ('incoming', 'outgoing'):
            call = self._create_call(direction=direction, routing_company_id=office.id)
            self.assertTrue(call._auto_create_lead())
            self.assertEqual(call.lead.company_id, office)
            self.assertFalse(call.lead.user_id)
        self.salesperson.write({'company_ids': [(4, office.id)]})
        assigned = self._create_call(routing_company_id=office.id)
        self.assertTrue(assigned._auto_create_lead())
        self.assertEqual(assigned.lead.company_id, office)
        self.assertEqual(assigned.lead.user_id, self.salesperson)

    def test_scoped_lookup_excludes_shared_and_foreign_leads(self):
        office = self.env['res.company'].create({'name': 'Qualified sales'})
        call = self._create_call(routing_company_id=office.id)
        params = dict(phone=call.caller, user_id=False)
        shared = self._create_lead(**params, company_id=False)
        foreign = self._create_lead(**params, company_id=self.env.company.id)
        action = call.create_lead_button()
        self.assertFalse(action['res_id'])
        self.assertEqual(action['context']['default_company_id'], office.id)
        for other in (shared, foreign):
            with self.assertRaises(ValidationError), self.env.cr.savepoint():
                call.lead = other.id
        own = self._create_lead(**params, company_id=office.id)
        self._create_lead(**params, company_id=False)
        call._match_call_records()
        self.assertEqual(call.lead, own)

    def test_incoming_answered_unknown_caller_creates_lead(self):
        self._set_autocreate_flags(
            auto_create_leads_for_in_calls=True,
            auto_create_leads_for_in_unknown_callers=True,
        )
        call = self._create_call(caller='+380670000001', status='completed')
        self.assertTrue(call._auto_create_lead())
        self.assertTrue(call.lead)
        self.assertEqual(call.lead.type, 'lead')
        self.assertEqual(call.lead.phone, '+380670000001')

    def test_incoming_known_caller_skips_unknown_rule(self):
        # The unknown-callers rule must not fire for known contacts.
        self._set_autocreate_flags(
            auto_create_leads_for_in_calls=True,
            auto_create_leads_for_in_answered_calls=False,
            auto_create_leads_for_in_missed_calls=False,
            auto_create_leads_for_in_unknown_callers=True,
        )
        call = self._create_call(
            caller='+380671010101', status='completed',
            partner=self.partner.id,
        )
        self.assertFalse(call._auto_create_lead())
        self.assertFalse(call.lead)

    def test_incoming_missed_creates_lead(self):
        self._set_autocreate_flags(
            auto_create_leads_for_in_calls=True,
            auto_create_leads_for_in_unknown_callers=True,
        )
        call = self._create_call(caller='+380670000002', status='missed')
        call._auto_create_lead()
        self.assertTrue(call.lead)

    def test_incoming_answered_settings_off_skip(self):
        self._set_autocreate_flags(
            auto_create_leads_for_in_calls=True,
            auto_create_leads_for_in_answered_calls=False,
            auto_create_leads_for_in_missed_calls=False,
            auto_create_leads_for_in_unknown_callers=False,
        )
        call = self._create_call(caller='+380670000003', status='completed')
        self.assertFalse(call._auto_create_lead())
        self.assertFalse(call.lead)

    def test_incoming_master_flag_off_skips(self):
        self._set_autocreate_flags(auto_create_leads_for_in_calls=False)
        call = self._create_call(caller='+380670000004', status='completed')
        self.assertFalse(call._auto_create_lead())
        self.assertFalse(call.lead)

    def test_outgoing_answered_creates_lead(self):
        self._set_autocreate_flags(auto_create_leads_for_out_calls=True)
        call = self._create_call(
            caller='+380440000010',
            called='+380670000010',
            direction='outgoing',
            status='completed',
        )
        call._auto_create_lead()
        self.assertTrue(call.lead)
        self.assertEqual(call.lead.phone, '+380670000010')

    def test_outgoing_missed_creates_lead(self):
        self._set_autocreate_flags(auto_create_leads_for_out_calls=True)
        call = self._create_call(
            caller='+380440000011',
            called='+380670000011',
            direction='outgoing',
            status='no answer',
        )
        call._auto_create_lead()
        self.assertTrue(call.lead)

    def test_outgoing_master_flag_off_skips(self):
        self._set_autocreate_flags(auto_create_leads_for_out_calls=False)
        call = self._create_call(
            caller='+380440000012',
            called='+380670000012',
            direction='outgoing',
            status='completed',
        )
        self.assertFalse(call._auto_create_lead())
        self.assertFalse(call.lead)

    def test_already_linked_call_is_skipped(self):
        self._set_autocreate_flags(
            auto_create_leads_for_in_calls=True,
            auto_create_leads_for_in_unknown_callers=True,
        )
        prelead = self._create_lead(name='Pre', phone='+380670000020')
        call = self._create_call(caller='+380670000020', lead=prelead.id)
        self.assertFalse(call._auto_create_lead())
        self.assertEqual(call.lead, prelead)

    def test_opportunity_type(self):
        self._set_autocreate_flags(
            auto_create_leads_for_in_calls=True,
            auto_create_leads_for_in_unknown_callers=True,
            auto_create_leads_type='opportunity',
        )
        call = self._create_call(caller='+380670000030', status='completed')
        call._auto_create_lead()
        self.assertEqual(call.lead.type, 'opportunity')

    def test_fallback_salesperson_used_when_no_pbx_user(self):
        self._set_autocreate_flags(
            auto_create_leads_for_in_calls=True,
            auto_create_leads_for_in_unknown_callers=True,
        )
        call = self._create_call(caller='+380670000040', status='completed')
        call._auto_create_lead()
        self.assertEqual(call.lead.user_id, self.salesperson)

    def test_second_number_of_a_contact_is_found_again(self):
        self._set_autocreate_flags(auto_create_leads_for_in_calls=True)
        first = self._create_call(caller='+380672323232', partner=self.partner.id)
        first._auto_create_lead()
        self.assertEqual(first.lead.mobile, '+380672323232')
        self.assertEqual(self.partner.phone, '+380671010101')
        second = self._create_call(caller='+380672323232', partner=self.partner.id)
        second._match_call_records()
        self.assertEqual(second.lead, first.lead)

    def test_missing_caller_number_still_creates_a_lead(self):
        self._set_autocreate_flags(auto_create_leads_for_in_calls=True)
        call = self._create_call(caller=False)
        self.assertTrue(call._auto_create_lead())
        self.assertTrue(call.lead.name)

    def test_withheld_caller_lead_has_no_phone(self):
        self._set_autocreate_flags(auto_create_leads_for_in_calls=True)
        for caller in ('Restricted', '+266696687'):
            call = self._create_call(caller=caller)
            self.assertNotIn('default_phone', call.create_lead_button()['context'])
            self.assertTrue(call._auto_create_lead())
            self.assertEqual(call.lead.name, caller)
            self.assertFalse(call.lead.phone)

    def test_lead_goes_to_the_user_recorded_on_the_call(self):
        self._set_autocreate_flags(auto_create_leads_for_in_calls=True)
        call = self._create_call(caller='+380670000041', answered_user=self.admin_user.id)
        call._auto_create_lead()
        self.assertEqual(call.lead.user_id, self.admin_user)

    def test_outgoing_extension_creates_no_lead(self):
        self._set_autocreate_flags(auto_create_leads_for_out_calls=True)
        for called in ('600', '*97', False):
            call = self._create_call(called=called, direction='outgoing')
            self.assertFalse(call._auto_create_lead())
            self.assertFalse(call.lead)
