from odoo.exceptions import AccessError
from odoo.tests import new_test_user, tagged
from odoo.tools import mute_logger

from .common import ConnectCrmTestCommon


@tagged('post_install', '-at_install', 'connect_crm_security')
class TestWebhookAccess(ConnectCrmTestCommon):

    def test_webhook_user_exists(self):
        self.assertTrue(self.webhook_user)
        self.assertTrue(self.webhook_user.has_group('connect.group_webhook'))

    def test_webhook_user_can_create_lead(self):
        lead = self.Lead.with_user(self.webhook_user).create(
            {'name': 'WebhookLead', 'phone': '+380672727277'})
        self.assertTrue(lead.id)

    def test_webhook_user_can_write_lead(self):
        lead = self.Lead.create({'name': 'ByAdmin', 'phone': '+380672828288'})
        lead.with_user(self.webhook_user).write({'description': 'updated'})
        lead.invalidate_recordset(['description'])
        self.assertIn('updated', lead.description or '')

    def test_webhook_user_cannot_unlink_lead(self):
        lead = self.Lead.create({'name': 'Protected', 'phone': '+380672929299'})
        with mute_logger('odoo.addons.base.models.ir_model'), self.assertRaises(AccessError):
            lead.with_user(self.webhook_user).unlink()

    def test_webhook_user_can_read_crm_stage(self):
        stages = self.env['crm.stage'].with_user(self.webhook_user).search([], limit=1)
        # Only assert no AccessError is raised; stages may or may not exist in some configs.
        self.assertIsNotNone(stages.ids)

    def test_webhook_user_can_read_crm_team(self):
        teams = self.env['crm.team'].with_user(self.webhook_user).search([], limit=1)
        self.assertIsNotNone(teams.ids)

    def test_webhook_alias_domain_does_not_grant_alias_access(self):
        acl = self.env.ref('connect_crm.access_mail_alias_domain_webhook')
        self.assertFalse(acl.active)
        self.assertFalse(acl.perm_read)
        team = self.env['crm.team'].with_user(self.webhook_user).search([], limit=1)
        if team:
            self.assertEqual(team.alias_domain,
                             self.env['ir.config_parameter'].sudo().get_param('mail.catchall.domain'))

    def test_salesperson_without_connect_reads_a_whole_lead(self):
        lead = self.Lead.create({'name': 'Mine', 'user_id': self.salesperson.id})
        values = lead.with_user(self.salesperson).read()[0]
        self.assertEqual(values['name'], 'Mine')
        self.assertNotIn('connect_calls', values)

    def test_summary_is_saved_when_the_lead_is_not_readable(self):
        self.Settings.set_param('register_summary', True)
        agent = new_test_user(
            self.env, login='crm_summary_agent', groups='base.group_user,connect.group_user')
        lead = self.Lead.create({'name': 'Private', 'partner_id': self.partner.id})
        call = self._create_call(lead=lead.id, answered_user=agent.id)
        self.env.invalidate_all()
        with self.mock_reload_view():
            call.with_user(agent).summary = '<p>Send the offer.</p>'
        for record in (lead, self.partner):
            self.assertEqual(self.env['mail.message'].search_count([
                ('model', '=', record._name), ('res_id', '=', record.id),
                ('body', 'ilike', 'Send the offer'),
            ]), 1, record._name)

    def test_lead_button_needs_sales_access(self):
        agent = new_test_user(
            self.env, login='crm_connect_only', groups='base.group_user,connect.group_user')
        view_id = self.env.ref('connect.view_connect_call_form').id
        views = self.env['connect.call'].with_user(agent)
        self.assertNotIn('create_lead_button', views.get_view(view_id, 'form')['arch'])
        agent.groups_id += self.env.ref('sales_team.group_sale_salesman')
        self.assertIn('create_lead_button', views.get_view(view_id, 'form')['arch'])

    def test_unreadable_lead_cannot_be_linked(self):
        agent = new_test_user(
            self.env, login='crm_link_agent', groups='base.group_user,connect.group_user')
        lead = self.Lead.create({'name': 'Private'})
        call = self._create_call(answered_user=agent.id)
        calls = self.Call.with_user(agent)
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            calls.browse(call.id).lead = lead.id
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            calls.create({'answered_user': agent.id, 'lead': lead.id})
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            calls.with_context(default_lead=lead.id).create({'answered_user': agent.id})
        call.invalidate_recordset()
        self.assertFalse(call.lead)

    def test_salesperson_links_only_readable_leads(self):
        agent = new_test_user(
            self.env, login='crm_sales_agent',
            groups='base.group_user,connect.group_user,sales_team.group_sale_salesman')
        own = self.Lead.create({'name': 'Own', 'user_id': agent.id})
        other = self.Lead.create({'name': 'Other', 'user_id': self.salesperson.id})
        call = self._create_call(answered_user=agent.id).with_user(agent)
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            call.lead = other.id
        call.lead = own.id
        self.assertEqual(call.lead, own)
        call = self._create_call(answered_user=agent.id, caller='+380672939393').with_user(agent)
        context = call.create_lead_button()['context']
        lead = self.Lead.with_user(agent).with_context(**context).create({'name': 'From the button'})
        self.assertEqual(call.lead, lead)

    def test_lead_is_unlinked_without_access_to_it(self):
        agent = new_test_user(
            self.env, login='crm_unlink_agent', groups='base.group_user,connect.group_user')
        lead = self.Lead.create({'name': 'Private'})
        call = self._create_call(answered_user=agent.id, lead=lead.id)
        # Run the pending tracking of the fixtures. It would cache the lead.
        self.env.cr.flush()
        self.env.invalidate_all()
        # The fixture call disables tracking, so take the call without its context.
        self.Call.with_user(agent).browse(call.id).unlink_crm_lead()
        self.env.cr.flush()
        self.assertFalse(call.lead)
        tracking = self.env['mail.tracking.value'].sudo().search([
            ('mail_message_id.model', '=', 'connect.call'), ('mail_message_id.res_id', '=', call.id)])
        self.assertEqual(tracking.mapped('old_value_char'), ['Private'])
