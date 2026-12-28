from unittest.mock import patch

from odoo.exceptions import AccessError, ValidationError
from odoo.tests import TransactionCase, new_test_user


class TestSupportDraft(TransactionCase):
    def test_prepare_ticket_and_reopen_link(self):
        customer = self.env['res.partner'].create({'name': 'Caller', 'email': 'support@example.invalid'})
        ticket = self.env['helpdesk.ticket'].sudo().create({
            'name': 'Missing item', 'partner_id': customer.id, 'priority': '2', 'description': '<p>One item</p>',
        })
        settings = self.env['connect.settings'].sudo()
        with patch.object(type(settings), '_elevenlabs_api') as api:
            draft = ticket.action_elevenlabs_support()['params']
            self.assertEqual(draft['operation'], 'create_ticket')
            self.assertEqual(draft['body']['subject'], 'Missing item')
            self.assertEqual(draft['body']['requester']['value'], customer.email)
            self.assertEqual(draft['body']['priority'], 'high')
            self.assertEqual(draft['body']['description'].strip(), 'One item')
            ticket.elevenlabs_support_id = 'support-1'
            action = ticket.action_elevenlabs_support()['params']
            self.assertEqual(action['operation'], 'get_ticket')
            self.assertEqual(action['path'], {'ticket_id': 'support-1'})
            local = settings._catalog_local_action('get_ticket', {'subject': 'Remote name', 'id': 'support-1'})
            self.assertEqual(local['res_id'], ticket.id)
            self.assertEqual(ticket.name, 'Missing item')
            api.assert_not_called()

    def test_linked_ticket_opens_from_another_selected_company(self):
        company = self.env['res.company'].create({'name': 'Second support company'})
        team = self.env['helpdesk.team'].sudo().with_company(company).create({
            'name': 'Second support', 'company_id': company.id})
        ticket = self.env['helpdesk.ticket'].sudo().with_company(company).create({
            'name': 'Linked elsewhere', 'team_id': team.id, 'elevenlabs_support_id': 'support-2'})
        settings = self.env['connect.settings'].sudo().with_context(
            allowed_company_ids=[self.env.company.id, company.id])
        local = settings._catalog_local_action('get_ticket', {'subject': 'Remote', 'id': 'support-2'})
        self.assertEqual(local.get('res_id'), ticket.id)

    def test_provider_content_opens_an_escaped_unsaved_ticket(self):
        tickets = self.env['helpdesk.ticket'].sudo()
        before = tickets.search_count([])
        response = {'subject': 'Request', 'id': 'case-2', 'priority': 'urgent',
                    'description': '<img src="url" onerror="bad">', 'events': [{'body': 'private note'}]}
        settings = self.env['connect.settings'].sudo()
        action = settings._catalog_local_action('get_ticket', response)
        self.assertEqual(tickets.search_count([]), before)
        self.assertEqual(action['context']['default_elevenlabs_support_id'], 'case-2')
        self.assertEqual(action['context']['default_priority'], '3')
        self.assertNotIn('<img', action['context']['default_description'])
        self.assertNotIn('private note', str(action))
        action = settings._catalog_local_action('get_ticket', dict(response, description='First\nSecond'))
        self.assertEqual(action['context']['default_description'], '<p>First<br/>Second</p>')
        self.assertNotIn('default_partner_id', action['context'])
        ticket = tickets.create({'name': 'Test without customer'})
        with self.assertRaises(ValidationError):
            ticket.action_elevenlabs_support()
        user = new_test_user(self.env, login='el_helpdesk_operator', groups='connect.group_user')
        with self.assertRaises(AccessError):
            ticket.with_user(user).action_elevenlabs_support()
