from unittest.mock import patch

from psycopg2.errors import SerializationFailure

from odoo.exceptions import AccessError, ValidationError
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

    def test_origin_ticket_of_another_company_falls_back_to_the_number(self):
        call = self._call('outgoing')
        tickets = self.env['helpdesk.ticket']
        origin = tickets.create({'name': 'Elsewhere', 'team_id': self.foreign.id})
        right = tickets.create({
            'name': 'For this customer', 'partner_phone': call.called, 'team_id': self.team.id})
        call.write({'origin_model': 'helpdesk.ticket', 'origin_res_id': origin.id})
        call._match_call_records()
        self.assertEqual(call.ticket, right)


@tagged('post_install', '-at_install')
class TestTicketFromCall(TransactionCase):

    def setUp(self):
        super().setUp()
        self.env.company.country_id = self.env.ref('base.us')
        self.tickets = self.env['helpdesk.ticket']
        self.team = self.env['helpdesk.team'].create({
            'name': 'Phone support', 'company_id': self.env.company.id})
        settings = self.env['connect.settings'].sudo()
        settings.set_param('disable_phone_format', False)
        settings.set_param('auto_create_tickets_for_in_calls', True)
        settings.set_param('auto_create_tickets_for_in_missed_calls', True)
        settings.set_param('auto_create_tickets_team', self.team.id)
        settings.set_param('auto_create_tickets_user', False)

    def _call(self, **values):
        return self.env['connect.call'].sudo().with_context(tracking_disable=True).create({
            'caller': '+12025550141', 'called': '+12025550142', 'status': 'no-answer',
            'direction': 'incoming', **values})

    def _hide_ticket(self, ticket):
        self.env['ir.access'].create({
            'operation': 'crud', 'name': 'Hide the ticket', 'model_id': self.env['ir.model']._get_id('helpdesk.ticket'),
            'domain': "[('id', '!=', %d)]" % ticket.id})

    def test_conflicting_updates_reach_odoo_retry(self):
        call = self._call()
        channel = self.env['connect.channel'].create({
            'sid': 'helpdesk-conflict', 'call': call.id, 'caller': call.caller, 'called': call.called,
            'technical_direction': 'inbound', 'status': 'completed'})
        with patch.object(type(self.tickets), 'get_ticket_by_number', autospec=True,
                          side_effect=SerializationFailure):
            with self.assertRaises(SerializationFailure):
                call._match_call_records()
        with patch.object(type(call), '_auto_create_ticket', autospec=True, side_effect=SerializationFailure):
            with self.assertRaises(SerializationFailure):
                self.env['connect.call'].register_call(channel, {})

    def test_local_phone_format_matches_international_caller(self):
        ticket = self.tickets.create({
            'name': 'Local format', 'partner_phone': '(202) 555-0141', 'team_id': self.team.id})
        self.assertEqual(ticket.phone_normalized, '+12025550141')
        for number in ('+12025550141', '2025550141'):
            self.assertEqual(self.tickets.get_ticket_by_number(number), ticket)

    def test_local_caller_is_read_in_the_company_country_first(self):
        self.env.company.country_id = self.env.ref('base.de')
        local = self.tickets.create({
            'name': 'German mobile', 'partner_phone': '0151 23456789', 'team_id': self.team.id})
        foreign = self.tickets.create({
            'name': 'Number in Texas', 'partner_phone': '+15123456789', 'team_id': self.team.id})
        self.assertEqual(self.tickets.get_ticket_by_number('015123456789'), local)
        self.assertEqual(self.tickets.get_ticket_by_number('+15123456789'), foreign)

    def test_withheld_callers_get_separate_tickets(self):
        for caller in ('anonymous', '+266696687', False):
            first, second = self._call(caller=caller), self._call(caller=caller)
            self.assertTrue(first._auto_create_ticket())
            self.assertTrue(first.ticket.name)
            self.assertFalse(first.ticket.partner_phone)
            second._match_call_records()
            self.assertFalse(second.ticket)
            self.assertNotIn('default_partner_phone', second.create_ticket_button()['context'])

    def test_outgoing_extension_creates_no_ticket(self):
        settings = self.env['connect.settings'].sudo()
        settings.set_param('auto_create_tickets_for_out_calls', True)
        settings.set_param('auto_create_tickets_for_out_missed_calls', True)
        for called in ('600', '*97', False):
            call = self._call(called=called, direction='outgoing')
            self.assertFalse(call._auto_create_ticket())
            self.assertFalse(call.ticket)
        contact = self.env['res.partner'].create({'name': 'Hotline'})
        call = self._call(called='600', direction='outgoing', partner=contact.id)
        self.assertTrue(call._auto_create_ticket())
        self.assertEqual(call.ticket.partner_id, contact)

    def test_ticket_goes_to_the_user_recorded_on_the_call(self):
        groups = 'base.group_user,helpdesk.group_helpdesk_user'
        answered = new_test_user(self.env, login='helpdesk_answered', groups=groups)
        successor = new_test_user(self.env, login='helpdesk_successor', groups=groups)
        phone = self.env['connect.user'].create({'user': successor.id})
        call = self._call(status='completed', answered_user=answered.id, answered_pbx_user=phone.id)
        self.env['connect.settings'].sudo().set_param('auto_create_tickets_for_in_answered_calls', True)
        self.assertTrue(call._auto_create_ticket())
        self.assertEqual(call.ticket.user_id, answered)

    def test_helpdesk_user_without_connect_role_reads_tickets(self):
        agent = new_test_user(self.env, login='helpdesk_only', groups='helpdesk.group_helpdesk_user')
        ticket = self.tickets.create({'name': 'No phone role', 'team_id': self.team.id})
        self._call(ticket=ticket.id)
        self.assertEqual(ticket.connect_calls_count, 1)
        self.assertEqual(ticket.with_user(agent).connect_calls_count, 0)
        view = self.env.ref('helpdesk.helpdesk_tickets_view_tree')
        arch = self.tickets.with_user(agent).get_view(view.id, 'list')['arch']
        self.assertNotIn('connect_calls_count', arch)

    def test_call_started_from_a_ticket_links_that_ticket(self):
        settings = self.env['connect.settings'].sudo()
        settings.set_param('auto_create_tickets_for_out_calls', True)
        settings.set_param('auto_create_tickets_for_out_missed_calls', True)
        number = '+12025550142'
        origin = self.tickets.create({'name': 'Origin', 'partner_phone': number, 'team_id': self.team.id})
        newer = self.tickets.create({'name': 'Newer', 'partner_phone': number, 'team_id': self.team.id})
        values = {'direction': 'outgoing', 'origin_model': 'helpdesk.ticket', 'origin_res_id': origin.id}
        call = self._call(**values)
        call._match_call_records()
        self.assertEqual(call.ticket, origin)
        call.unlink_ticket()
        call._match_call_records()
        self.assertFalse(call.ticket)
        from_button = self._call(**values)
        self.assertEqual(from_button.create_ticket_button()['res_id'], origin.id)
        # The dialed number does not have to be the one stored on the ticket.
        other_number = self._call(called='+12025550143', **values)
        other_number._match_call_records()
        self.assertEqual(other_number.ticket, origin)
        self.assertFalse(other_number._auto_create_ticket())
        without_origin = self._call(direction='outgoing')
        without_origin._match_call_records()
        self.assertEqual(without_origin.ticket, newer)

    def test_unlinked_ticket_stays_unlinked(self):
        ticket = self.tickets.create({
            'name': 'Wrong request', 'partner_phone': '+12025550141', 'team_id': self.team.id})
        channel = self.env['connect.channel'].create({
            'sid': 'helpdesk-unlinked', 'caller': '+12025550141', 'called': '+12025550142',
            'technical_direction': 'inbound', 'status': 'in-progress'})
        calls = self.env['connect.call']
        calls.process_call_event(channel)
        call = channel.call
        self.assertEqual(call.ticket, ticket)
        call.unlink_ticket()
        channel.status = 'completed'
        calls.process_call_event(channel)
        self.assertFalse(call.ticket)
        action = call.create_ticket_button()
        self.assertFalse(call.ticket)
        self.assertFalse(action['res_id'])
        created = self.tickets.with_context(**action['context']).create({
            'name': 'Right request', 'team_id': self.team.id})
        self.assertEqual(call.ticket, created)
        self.assertFalse(call.ticket_unlinked)

    def test_late_event_does_not_recreate_unlinked_ticket(self):
        call = self._call()
        self.assertTrue(call._auto_create_ticket())
        call.unlink_ticket()
        self.assertFalse(call._auto_create_ticket())
        self.assertFalse(call.ticket)

    def test_contact_created_on_existing_ticket_does_not_become_the_caller(self):
        ticket = self.tickets.create({'name': 'Existing', 'team_id': self.team.id})
        call = self._call(ticket=ticket.id)
        action = call.create_ticket_button()
        self.assertEqual(action['res_id'], ticket.id)
        self.env['res.partner'].with_context(**action['context']).create({'name': 'Colleague'})
        self.assertFalse(call.partner)

    def test_summary_is_saved_when_the_ticket_is_not_readable(self):
        operator = new_test_user(self.env, login='summary_operator', groups='base.group_user,connect.group_user')
        ticket = self.tickets.create({'name': 'Private team', 'team_id': self.team.id})
        call = self._call(ticket=ticket.id, caller_user=operator.id)
        self._hide_ticket(ticket)
        self.env['connect.settings'].sudo().set_param('register_summary', True)
        # A cached customer would hide the missing access.
        self.env.invalidate_all()
        with patch.object(type(call), 'register_summary_to_rec', autospec=True) as post:
            call.with_user(operator).summary = 'Customer asked for a return call.'
        self.assertIn(ticket, [args[1] for args, _ in post.call_args_list])

    def test_unreadable_ticket_cannot_be_linked(self):
        operator = new_test_user(self.env, login='link_operator', groups='base.group_user,connect.group_user')
        ticket = self.tickets.create({'name': 'Private request', 'team_id': self.team.id})
        self._hide_ticket(ticket)
        call = self._call(answered_user=operator.id)
        calls = self.env['connect.call'].with_user(operator)
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            calls.browse(call.id).ticket = ticket.id
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            calls.create({'answered_user': operator.id, 'ticket': ticket.id})
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            calls.with_context(default_ticket=ticket.id).create({'answered_user': operator.id})
        call.invalidate_recordset()
        self.assertFalse(call.ticket)

    def test_unreadable_ticket_can_be_unlinked(self):
        operator = new_test_user(self.env, login='unlink_operator', groups='base.group_user,connect.group_user')
        ticket = self.tickets.create({'name': 'Private request', 'team_id': self.team.id})
        self._hide_ticket(ticket)
        call = self._call(ticket=ticket.id, answered_user=operator.id)
        # Run the pending tracking of the fixtures. It would cache the ticket.
        self.env.cr.flush()
        self.env.invalidate_all()
        # The fixture call disables tracking, so take the call without its context.
        self.env['connect.call'].with_user(operator).browse(call.id).unlink_ticket()
        self.env.cr.flush()
        self.assertFalse(call.ticket)
        tracking = self.env['mail.message'].sudo().search([
            ('model', '=', 'connect.call'), ('res_id', '=', call.id), ('message_type', '=', 'tracking')])
        self.assertEqual(len(tracking), 1)
        self.assertIn(ticket.name, tracking.body)

    def test_calls_field_is_hidden_without_connect_role(self):
        agent = new_test_user(self.env, login='helpdesk_reader', groups='helpdesk.group_helpdesk_user')
        self.assertNotIn('connect_calls', self.tickets.with_user(agent).fields_get(attributes=()))

    def test_ticket_is_saved_after_its_call_was_deleted(self):
        call = self._call()
        tickets = self.tickets.with_context(connect_ticket_call_id=call.id)
        call.unlink()
        self.assertTrue(tickets.create({'name': 'Deleted call', 'team_id': self.team.id}))

    def test_ticket_from_another_form_does_not_take_the_call(self):
        """Contacts opened from a call pass connect_call_id to their tickets."""
        call = self._call()
        self.tickets.with_context(connect_call_id=call.id).create({
            'name': 'Other request', 'team_id': self.team.id})
        self.assertFalse(call.ticket)

    def test_hidden_call_does_not_block_ticket(self):
        operator = new_test_user(
            self.env, login='other_operator', groups='helpdesk.group_helpdesk_manager,connect.group_user')
        call = self._call()
        ticket = self.tickets.with_user(operator).with_context(connect_ticket_call_id=call.id).create({
            'name': 'Own request', 'team_id': self.team.id})
        self.assertTrue(ticket)
        self.assertFalse(call.ticket)

    def test_multiple_matches_log_no_phone_number(self):
        for name in ('First', 'Second'):
            self.tickets.create({'name': name, 'partner_phone': '+12025550141', 'team_id': self.team.id})
        with self.assertLogs('odoo.addons.connect_helpdesk.models.ticket', 'WARNING') as logs:
            self.assertEqual(self.tickets.get_ticket_by_number('+12025550141').name, 'Second')
        self.assertNotIn('2025550141', ''.join(logs.output))
