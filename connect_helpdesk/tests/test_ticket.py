from unittest.mock import patch

from odoo.exceptions import ValidationError
from odoo.tests import TransactionCase, new_test_user, tagged


@tagged('post_install', '-at_install')
class TestTicketLink(TransactionCase):

    def test_terminal_event_links_existing_ticket_before_registration(self):
        team = self.env['helpdesk.team'].create({'name': 'Terminal events', 'company_id': self.env.company.id})
        ticket = self.env['helpdesk.ticket'].create({
            'name': 'Existing request', 'partner_phone': '+380671234567', 'team_id': team.id,
        })
        channel = self.env['connect.channel'].create({
            'sid': 'helpdesk-terminal', 'caller': ticket.partner_phone, 'called': '+380445555555',
            'technical_direction': 'inbound', 'status': 'completed',
        })
        calls = self.env['connect.call']
        with patch.object(type(calls), 'register_call_post_message') as post:
            calls.process_call_event(channel)
        self.assertEqual(channel.call.ticket, ticket)
        self.assertIn(ticket, [args[0] for args, _ in post.call_args_list])


@tagged('post_install', '-at_install')
class TestTicketRouting(TransactionCase):

    def setUp(self):
        super().setUp()
        self.office = self.env['res.company'].create({'name': 'Ticket routing office'})
        self.teams = self.env['helpdesk.team']
        self.team = self.teams.search([('company_id', '=', self.office.id)], limit=1)
        if not self.team:
            self.team = self.teams.create({'name': 'Local team', 'company_id': self.office.id})
        self.foreign = self.teams.create({'name': 'Elsewhere', 'company_id': self.env.company.id})
        self.agent = new_test_user(self.env, login='helpdesk_elsewhere', groups='base.group_user')
        self.settings = self.env['connect.settings'].sudo()
        for key in ('in_calls', 'in_missed_calls', 'out_calls', 'out_missed_calls'):
            self.settings.set_param('auto_create_tickets_for_' + key, True)
        self.settings.set_param('auto_create_tickets_team', self.foreign.id)
        self.settings.set_param('auto_create_tickets_user', self.agent.id)

    def _call(self, direction='incoming'):
        return self.env['connect.call'].sudo().with_context(tracking_disable=True).create({
            'caller': '+12025550038', 'called': '+12025550039', 'status': 'no-answer',
            'direction': direction, 'routing_company_id': self.office.id})

    def test_display_only_caller_does_not_match_or_fill_a_phone(self):
        call = self._call()
        call.caller = 'Anonymous caller'
        with patch.object(type(call), '_get_contact_number', return_value=False), \
                patch.object(type(self.env['helpdesk.ticket']), 'get_ticket_by_number') as lookup:
            call._match_call_records()
            self.assertNotIn('default_partner_phone', call.create_ticket_button()['context'])
            lookup.assert_not_called()
            self.assertTrue(call._auto_create_ticket())
        self.assertEqual(call.ticket.name, call.caller)
        self.assertFalse(call.ticket.partner_phone)

    def test_scoped_ticket_uses_local_team_and_assignee(self):
        for direction in ('incoming', 'outgoing'):
            call = self._call(direction)
            self.assertTrue(call._auto_create_ticket())
            self.assertEqual(call.ticket.team_id, self.team)
            self.assertEqual(call.ticket.company_id, self.office)
            self.assertFalse(call.ticket.user_id)
        self.agent.write({'company_ids': [(4, self.office.id)]})
        self.settings.set_param('auto_create_tickets_team', False)
        call = self._call()
        self.assertTrue(call._auto_create_ticket())
        self.assertEqual(call.ticket.team_id, self.team)
        self.assertEqual(call.ticket.user_id, self.agent)

    def test_ambiguous_team_requires_a_selection(self):
        extra = self.teams.create({'name': 'Independent team', 'company_id': self.office.id})
        call = self._call()
        self.assertFalse(call._auto_create_ticket())
        self.assertFalse(call.ticket)
        context = call.create_ticket_button()['context']
        self.assertFalse(context['default_team_id'])
        self.assertEqual(context['allowed_company_ids'], [self.office.id])
        self.settings.set_param('auto_create_tickets_team', extra.id)
        self.assertTrue(call._auto_create_ticket())
        self.assertEqual(call.ticket.team_id, extra)

    def test_scoped_lookup_and_manual_links_reject_another_company(self):
        call = self._call()
        tickets = self.env['helpdesk.ticket']
        values = {'name': 'For this customer', 'partner_phone': call.caller}
        right = tickets.create(dict(values, team_id=self.team.id))
        wrong = tickets.create(dict(values, team_id=self.foreign.id))
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            call.ticket = wrong
        call._match_call_records()
        self.assertEqual(call.ticket, right)
