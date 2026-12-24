from unittest.mock import patch

from odoo.tests import TransactionCase


class TestTicketLink(TransactionCase):

    def test_terminal_event_links_existing_ticket_before_registration(self):
        ticket = self.env['helpdesk.ticket'].create({
            'name': 'Existing request', 'partner_phone': '+380671234567',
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

    def test_display_only_caller_does_not_match_or_fill_a_phone(self):
        settings = self.env['connect.settings'].sudo()
        settings.set_param('auto_create_tickets_for_in_calls', True)
        settings.set_param('auto_create_tickets_for_in_missed_calls', True)
        call = self.env['connect.call'].sudo().create({
            'caller': 'Anonymous caller', 'called': '+12025550039',
            'status': 'no-answer', 'direction': 'incoming'})
        with patch.object(type(call), '_get_contact_number', return_value=False), \
                patch.object(type(self.env['helpdesk.ticket']), 'get_ticket_by_number') as lookup:
            call._match_call_records()
            self.assertNotIn('default_partner_phone', call.create_ticket_button()['context'])
            lookup.assert_not_called()
            self.assertTrue(call._auto_create_ticket())
        self.assertEqual(call.ticket.name, call.caller)
        self.assertFalse(call.ticket.partner_phone)
