from types import SimpleNamespace

from odoo.addons.connect import compat
from odoo.tests import tagged

from .common import ConnectCrmTestCommon


@tagged('post_install', '-at_install', 'connect_crm_message')
class TestLeadFromMessage(ConnectCrmTestCommon):

    def test_create_record_from_message_reuses_existing_lead(self):
        existing = self._create_lead(name='Existing', phone='+380672323233')
        msg = SimpleNamespace(from_number='+380672323233')
        lead = self.Lead.create_record_from_message(msg)
        self.assertEqual(lead, existing)

    def test_create_record_from_message_creates_new_with_defaults(self):
        msg = SimpleNamespace(from_number='+380672424244')
        lead = self.Lead.create_record_from_message(
            msg, default_values={'description': 'from SMS'})
        self.assertTrue(lead.id)
        self.assertEqual(lead.phone, '+380672424244')
        self.assertEqual(lead.name, '+380672424244')
        self.assertIn('from SMS', lead.description or '')

    def test_new_lead_is_visible_to_salespeople(self):
        Lead = self.Lead.with_user(self.webhook_user).sudo()
        lead = Lead.create_record_from_message(SimpleNamespace(from_number='+380672424245'))
        self.assertFalse(lead.user_id)
        self.assertEqual(lead.company_id, self.env.company)
        self.assertTrue(compat.has_access(lead.with_user(self.salesperson), 'read'))
        assigned = Lead.create_record_from_message(
            SimpleNamespace(from_number='+380672424246'), default_values={'user_id': self.salesperson.id})
        self.assertEqual(assigned.user_id, self.salesperson)

    def test_merge_keeps_messages(self):
        leads = self._create_lead(name='First') + self._create_lead(name='Second')
        messages = self.env['connect.message'].create([
            {'from_number': '+380672424247', 'to_number': '+380440000001', 'body': 'Hello',
             'res_model': 'crm.lead', 'res_id': lead.id} for lead in leads])
        merged = leads.merge_opportunity()
        self.assertEqual(messages.mapped('res_id'), [merged.id] * 2)
        self.assertTrue(all(message.ref == merged for message in messages))

    def test_short_senders_reuse_their_lead(self):
        for sender in ('1234', 'DHL'):
            msg = SimpleNamespace(from_number=sender)
            lead = self.Lead.create_record_from_message(msg)
            self.assertEqual(self.Lead.create_record_from_message(msg), lead)

    def test_summary_posted_to_lead_when_setting_enabled(self):
        self.Settings.set_param('register_summary', True)
        lead = self._create_lead(name='Summary', phone='+380672525255')
        call = self._create_call(caller='+380672525255', lead=lead.id)
        with self.mock_reload_view():
            call.summary = 'Customer wants a callback tomorrow.'
        messages = self.env['mail.message'].search(
            [('model', '=', 'crm.lead'), ('res_id', '=', lead.id)],
            order='id desc')
        self.assertTrue(
            any('callback' in (m.body or '') for m in messages),
            'Summary must be posted to lead chatter')

    def test_summary_not_posted_when_setting_disabled(self):
        self.Settings.set_param('register_summary', False)
        lead = self._create_lead(name='NoSummary', phone='+380672626266')
        call = self._create_call(caller='+380672626266', lead=lead.id)
        before = self.env['mail.message'].search_count(
            [('model', '=', 'crm.lead'), ('res_id', '=', lead.id)])
        call.summary = 'Should not be posted.'
        after = self.env['mail.message'].search_count(
            [('model', '=', 'crm.lead'), ('res_id', '=', lead.id)])
        self.assertEqual(before, after)
