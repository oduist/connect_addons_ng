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
        with patch.object(type(self.env['oduist.license']), 'check_license', return_value=True), \
                patch.object(type(calls), 'register_call_post_message') as post:
            calls.process_call_event(channel)
        self.assertEqual(channel.call.ticket, ticket)
        self.assertIn(ticket, [args[0] for args, _ in post.call_args_list])
