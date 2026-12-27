from datetime import datetime, time, timedelta

from odoo import fields
from odoo.exceptions import AccessError
from odoo.tests import TransactionCase, tagged
from odoo.tests.common import new_test_user

from odoo.addons.connect.compat import invalidate_read_access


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
            'routing_company_id': lead.company_id.id if lead else self.env.company.id,
            'lead': lead.id if lead else False,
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

    def test_imported_local_number_uses_lead_country(self):
        self.env.company.country_id = self.env.ref('base.fr')
        self.lead.write({'country_id': self.env.ref('base.be').id, 'phone': '0456998877', 'mobile': '0456998876'})
        for suffix in ('7', '6'):
            self.assertEqual(self.lead.get_lead_by_number('+3245699887' + suffix), self.lead)
            self.assertFalse(self.lead.get_lead_by_number('+3345699887' + suffix))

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

    def test_recording_partner_company_change_invalidates_cached_intake(self):
        call = self.call('partner-change', self.lead)
        rec = self.facts(call, 'Visible')
        extra = self.env['res.company'].create({'name': 'Different recording office'})
        partner = self.env['res.partner'].with_company(extra).create({
            'name': 'Other customer', 'company_id': extra.id})
        lead = self.lead.with_user(self.owner).with_context(allowed_company_ids=[self.env.company.id])
        self.assertEqual(lead.telnyx_product, 'Visible')
        rec.partner = partner
        invalidate_read_access(self.env, 'connect.recording')
        self.assertFalse(rec.with_env(lead.env).has_access('read'))
        self.assertFalse(lead.telnyx_product)
        self.assertFalse(lead.telnyx_intake_recording)

    def test_selected_companies_are_part_of_intake_cache(self):
        extra = self.env['res.company'].create({'name': 'Intake branch'})
        lead = self.env['crm.lead'].with_company(extra).create({
            'name': 'Branch inquiry', 'company_id': extra.id, 'user_id': False})
        call = self.call('office', lead)
        self.facts(call, 'Office cargo bike')
        selected = lead.with_context(allowed_company_ids=[self.env.company.id, extra.id])
        single = lead.with_context(allowed_company_ids=[self.env.company.id])
        self.assertEqual(selected.telnyx_product, 'Office cargo bike')
        self.assertFalse(single.telnyx_product)
        self.assertEqual(selected.telnyx_product, 'Office cargo bike')

    def _staff(self, user):
        people = self.env['connect.user'].with_context(no_clear_cache=True, no_telnyx_create=True)
        return people.search([('user', '=', user.id)], limit=1) or people.create({'user': user.id})

    def test_callback_status_uses_current_document_access_and_exact_call(self):
        self.assistant.with_context(skip_telnyx_ai_sync=True).callback_employee = self._staff(self.owner)
        call = self.call('callback', self.lead)
        self.facts(call, 'Bike')
        lead = self.lead.with_user(self.owner)
        self.assertFalse(lead.telnyx_intake_callback)
        request, _ = self.env['connect.telnyx.callback']._from_assistant(
            self.assistant, call, 'Call Alex', 'Before the morning run', False)
        self.assertEqual(lead.telnyx_intake_callback, 'Open')
        self.assertFalse(call.telnyx_quality_at)
        self.assertEqual(lead.action_telnyx_intake_callback()['res_id'], request.id)
        with self.assertRaises(AccessError):
            self.lead.with_user(self.peer).action_telnyx_intake_callback()
        self._staff(self.peer)
        request.user_id = self.peer
        self.assertFalse(lead.telnyx_intake_callback)
        with self.assertRaises(AccessError):
            lead.action_telnyx_intake_callback()
        request.user_id = self.owner
        request.with_user(self.owner).write({'resolution': 'Quoted'})
        request.with_user(self.owner).action_finish()
        self.assertEqual(lead.telnyx_intake_callback, 'Closed')
        self.facts(self.call('same-customer', self.lead), 'Helmet')
        self.assertEqual(lead.telnyx_product, 'Helmet')
        self.assertFalse(lead.telnyx_intake_callback)
        with self.assertRaises(AccessError):
            lead.action_telnyx_intake_callback()

    def test_sales_access_alone_does_not_grant_intake_or_followup_actions(self):
        seller = new_test_user(self.env, login='tnx_crm_sales_only',
                               groups='base.group_user,sales_team.group_sale_salesman_all_leads')
        self.assistant.with_context(skip_telnyx_ai_sync=True).callback_employee = self._staff(self.owner)
        call = self.call('restricted', self.lead)
        self.facts(call, 'Private request')
        self.env['connect.telnyx.callback']._from_assistant(self.assistant, call, 'Call Alex', 'Today', False)
        self.assertTrue(self.lead.with_user(self.owner).action_telnyx_intake_callback())
        lead = self.lead.with_user(seller)
        self.assertTrue(lead.has_access('read'))
        self.assertNotIn('telnyx_intake_recording', lead.fields_get(['telnyx_intake_recording']))
        for action in (lead.action_telnyx_intake_callback, lead.action_telnyx_intake_booking):
            with self.assertRaises(AccessError):
                action()

    def test_optional_appointment_follows_the_intake_call(self):
        call = self.call('booking', self.lead)
        self.facts(call, 'Inspection')
        lead = self.lead.with_user(self.owner)
        self.assertFalse(lead.telnyx_intake_booking)
        with self.assertRaises(AccessError):
            lead.action_telnyx_intake_booking()
        if 'booking' not in call._telnyx_followup_relations():
            return
        day = fields.Date.today() + timedelta(days=8)
        calendar = self.env['resource.calendar'].create({
            'name': 'Repair hours', 'attendance_ids': [(0, 0, {
                'dayofweek': str(day.weekday()), 'day_period': 'morning',
                'hour_from': 9, 'hour_to': 12})]})
        schedule = self.env['connect.schedule'].create({'name': 'Workshop', 'tz': 'UTC', 'calendar_id': calendar.id})
        self.assistant.with_context(skip_telnyx_ai_sync=True).write({
            'booking_enabled': True, 'booking_schedule': schedule.id, 'booking_company': self.env.company.id,
            'booking_employee': self._staff(self.owner).id})
        booking = self.env['connect.telnyx.booking'].create({
            'name': 'Bike inspection', 'source_call_id': call.id, 'start_at': datetime.combine(day, time(9)),
            'assistant_id': self.assistant.id, 'phone': call.caller})
        self.assertEqual(lead.telnyx_intake_booking, 'Confirmed')
        self.assertEqual(lead.action_telnyx_intake_booking()['res_id'], booking.id)
        booking.with_user(self.owner).action_cancel()
        self.assertEqual(lead.telnyx_intake_booking, 'Canceled')
        self.assertFalse(self.lead.with_user(self.peer).telnyx_intake_booking)

    def test_ambiguous_lead_does_not_receive_a_note(self):
        call = self.call('shared')
        other = self.env['crm.lead'].create({
            'name': 'Different request', 'mobile': self.lead.phone, 'company_id': self.env.company.id})
        leads = self.lead | other
        before = leads.message_ids
        result = self.assistant._execute_tool(
            'upsert_crm_lead', {'title': 'Request', 'note': 'Private details'}, 'leg-shared')
        self.assertFalse(result['ok'])
        self.assertFalse(call.lead)
        self.assertEqual(leads.message_ids, before)
        other.active = False
        for _ in range(2):
            result = self.assistant._execute_tool(
                'upsert_crm_lead', {'title': 'Request', 'note': 'Private details'}, 'leg-shared')
            self.assertEqual(result['lead_id'], self.lead.id)
        self.assertEqual(len(self.lead.message_ids - before), 1)

    def test_outgoing_call_uses_the_chosen_contact_on_a_shared_number(self):
        phone = '+12025550187'
        chosen, _other = self.env['res.partner'].create([
            {'name': 'Dana Rider', 'phone': phone}, {'name': 'Front Desk', 'phone': phone}])
        call = self.env['connect.call'].create({
            'routing_company_id': self.env.company.id, 'caller': '+12025550181', 'called': phone,
            'direction': 'outgoing', 'telnyx_ai_assistant': self.assistant.id, 'status': 'in-progress'})
        self.env['connect.channel'].create({'sid': 'leg-chosen', 'call': call.id,
                                            'called': phone, 'status': 'in-progress'})
        payload = {'title': 'Request', 'note': 'Call back'}
        call.partner = False
        self.assertFalse(self.assistant._execute_tool('upsert_crm_lead', payload, 'leg-chosen')['ok'])
        call.partner = chosen
        result = self.assistant._execute_tool('upsert_crm_lead', payload, 'leg-chosen')
        self.assertTrue(result['ok'])
        self.assertEqual(self.env['crm.lead'].browse(result['lead_id']).partner_id, chosen)

    def test_late_update_after_transfer_cannot_post_or_link(self):
        call = self.env['connect.call'].create({
            'caller': self.lead.phone, 'called': '+12025550181', 'direction': 'incoming',
            'routing_company_id': self.env.company.id, 'telnyx_ai_assistant': self.assistant.id,
            'status': 'in-progress', 'telnyx_call_sid': 'crm-root'})
        root = self.env['connect.channel'].create({
            'sid': 'crm-root', 'call': call.id, 'caller': call.caller, 'called': call.called,
            'technical_direction': 'inbound', 'status': 'in-progress'})
        call._on_telnyx_call_status({
            'CallSid': 'crm-transfer', 'ParentCallSid': root.sid,
            'Direction': 'outbound-dial', 'CallStatus': 'in-progress',
            'From': call.caller, 'To': 'sip:employee@example.test'})
        before = self.lead.message_ids
        linked = call.lead
        for sid in (root.sid, 'crm-transfer'):
            result = self.assistant._execute_tool(
                'upsert_crm_lead', {'title': 'Request', 'note': 'Late update'}, sid)
            self.assertFalse(result['ok'])
            self.assertEqual(self.lead.message_ids, before)
            self.assertEqual(call.lead, linked)

    def test_duplicate_contacts_block_voice_update(self):
        call = self.call('shared-contacts')
        self.env['res.partner'].create([
            {'name': name, 'phone': call.caller} for name in ('Customer A', 'Customer B')])
        before = self.lead.message_ids
        result = self.assistant._execute_tool(
            'upsert_crm_lead', {'title': 'Request', 'note': 'Private details'}, 'leg-shared-contacts')
        self.assertFalse(result['ok'])
        self.assertFalse(call.lead)
        self.assertEqual(self.lead.message_ids, before)

    def test_mobile_caller_does_not_replace_contact_phone(self):
        phone = '+12025550182'
        mobile = '+12025550183'
        partner = self.env['res.partner'].create({
            'name': 'Mobile caller', 'phone': phone, 'mobile': mobile})
        call = self.env['connect.call'].create({
            'caller': mobile, 'called': '+12025550181', 'direction': 'incoming',
            'partner': partner.id, 'routing_company_id': self.env.company.id,
            'telnyx_ai_assistant': self.assistant.id, 'status': 'in-progress'})
        leg = self.env['connect.channel'].create({
            'sid': 'crm-mobile-caller', 'call': call.id, 'caller': mobile,
            'technical_direction': 'inbound', 'status': 'in-progress'})
        for _ in range(2):
            result = self.assistant._execute_tool(
                'upsert_crm_lead', {'title': 'Mobile inquiry'}, leg.sid)
            self.assertEqual(result['lead_id'], call.lead.id)
            self.assertEqual(call.lead.partner_id, partner)
            self.assertEqual(call.lead.phone_normalized, mobile)
            self.assertEqual((partner.phone, partner.mobile), (phone, mobile))
        # A subsequent manual edit still uses the standard CRM inverse.
        call.lead.phone = '+12025550184'
        self.assertEqual(partner.phone, call.lead.phone)

    def test_digits_only_mobile_match_links_the_updated_lead(self):
        call = self.call('digits')
        self.lead.write({'phone': False, 'mobile': call.caller[1:]})
        self.lead.flush_recordset(['phone_normalized', 'mobile_normalized'])
        # Simulate a stored international number from an unformatted import.
        self.lead.mobile_normalized = call.caller[1:]
        before = self.lead.message_ids
        for _ in range(2):
            result = self.assistant._execute_tool(
                'upsert_crm_lead', {'title': 'Request', 'note': 'One request'}, 'leg-digits')
            self.assertEqual(result['lead_id'], self.lead.id)
            self.assertEqual(call.lead, self.lead)
        self.assertEqual(len(self.lead.message_ids - before), 1)

    def test_tool_link_comes_from_call_party(self):
        call = self.call('quoted')
        result = self.assistant._execute_tool('upsert_crm_lead', {'title': 'Request'}, 'leg-quoted')
        self.assertEqual(result['lead_id'], self.lead.id)
        self.assertEqual(call.lead, self.lead)
        other = self.call('other')
        self.assistant._execute_tool('upsert_crm_lead', {'title': 'Other', 'phone': '+12025550187'}, 'leg-other')
        self.assertFalse(other.lead)
