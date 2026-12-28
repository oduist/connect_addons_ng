from unittest.mock import patch

from psycopg2.extensions import TransactionRollbackError

from odoo.addons.connect import compat
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import new_test_user, tagged
from odoo.tools import mute_logger

from .common import ConnectAccountTestCommon


@tagged('post_install', '-at_install')
class TestCallLinks(ConnectAccountTestCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.invoice = cls._post_invoice()
        cls.other_company = cls.env['res.company'].sudo().create({'name': 'Second Invoicing Company'})
        cls.test_user.sudo().company_ids += cls.other_company

    def test_cleared_invoice_is_not_linked_again(self):
        call = self._create_call(partner=self.partner.id)
        call._match_call_records()
        self.assertEqual(call.invoice, self.invoice)
        # Clearing the field on the form must work like the Unlink button.
        call.invoice = False
        call._match_call_records()
        self.assertFalse(call.invoice)
        call.invoice = self.invoice
        self.assertFalse(call.invoice_unlinked)
        call.unlink_invoice()
        call._match_call_records()
        self.assertFalse(call.invoice)

    def test_invoice_is_unlinked_without_access_to_it(self):
        agent = new_test_user(
            self.env(su=True), login='account_unlink_agent', groups='base.group_user,connect.group_user')
        call = self._create_call(
            partner=self.partner.id, invoice=self.invoice.id, answered_user=agent.id)
        # Run the pending tracking of the fixtures. It would cache the invoice.
        self.env.cr.flush()
        self.env['base'].flush()
        self.env.cache.invalidate()
        # The fixture call disables tracking, so take the call without its context.
        self.Call.with_user(agent).browse(call.id).unlink_invoice()
        self.env.cr.flush()
        self.assertFalse(call.invoice)
        tracking = self.env['mail.tracking.value'].sudo().search([
            ('mail_message_id.model', '=', 'connect.call'), ('mail_message_id.res_id', '=', call.id)])
        self.assertEqual(tracking.mapped('old_value_char'), [self.invoice.display_name])

    def test_unreadable_invoice_cannot_be_linked(self):
        agent = new_test_user(
            self.env(su=True), login='account_link_agent', groups='base.group_user,connect.group_user')
        call = self._create_call(answered_user=agent.id)
        calls = self.Call.with_user(agent)
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            calls.browse(call.id).invoice = self.invoice.id
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            calls.create({'answered_user': agent.id, 'invoice': self.invoice.id})
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            calls.with_context(default_invoice=self.invoice.id).create({'answered_user': agent.id})
        compat.invalidate_recordset(call)
        self.assertFalse(call.invoice)

    def test_cleared_contact_drops_its_invoice(self):
        customer = self._create_partner(name='Right Customer', phone='+380672222222')
        call = self._create_call(partner=self.partner.id, invoice=self.invoice.id)
        call.partner = False
        self.assertFalse(call.invoice)
        self.assertFalse(call.invoice_unlinked)
        call.partner = customer
        invoice = self._post_invoice(partner=customer)
        call._match_call_records()
        self.assertEqual(call.invoice, invoice)

    def test_corrected_contact_drops_the_old_invoice(self):
        self.Settings.set_param('register_summary', True)
        agent = new_test_user(
            self.env(su=True), login='account_contact_agent', groups='base.group_user,connect.group_user')
        customer = self._create_partner(name='Right Customer', phone='+380672222222')
        call = self._create_call(
            partner=self.partner.id, invoice=self.invoice.id, answered_user=agent.id)
        self.env['base'].flush()
        self.env.cache.invalidate()
        with self.mock_connect_reload_view():
            call.with_user(agent).write({
                'partner': customer.id, 'summary': '<p>Discussed another account.</p>'})
        self.assertEqual(call.partner, customer)
        self.assertFalse(call.invoice)
        self.assertFalse(self.env['mail.message'].sudo().search_count([
            ('model', '=', 'account.move'), ('res_id', '=', self.invoice.id),
            ('body', 'ilike', 'Discussed another account'),
        ]))
        # Nobody removed the link by hand, so the right invoice can be linked.
        invoice = self._post_invoice(partner=customer)
        call._match_call_records()
        self.assertEqual(call.invoice, invoice)

    def test_contact_of_the_invoiced_company_keeps_the_invoice(self):
        contact = self._create_partner(name='Employee', parent_id=self.partner.id)
        call = self._create_call(partner=self.partner.id, invoice=self.invoice.id)
        call.partner = contact
        self.assertEqual(call.invoice, self.invoice)

    def test_routed_call_uses_its_company(self):
        call = self._create_call(
            partner=self.partner.id, routing_company_id=self.other_company.id)
        call._match_call_records()
        self.assertFalse(call.invoice)
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            call.invoice = self.invoice

    def test_routed_call_ignores_the_current_company(self):
        call = self._create_call(
            partner=self.partner.id, routing_company_id=self.invoice.company_id.id)
        call.with_context(allowed_company_ids=self.other_company.ids)._match_call_records()
        self.assertEqual(call.invoice, self.invoice)

    def test_invoice_of_any_active_company_can_be_selected(self):
        call = self._create_call(partner=self.partner.id).with_env(self.env)
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            call.with_context(
                allowed_company_ids=self.other_company.ids).invoice = self.invoice.id
        call.with_context(allowed_company_ids=[
            self.other_company.id, self.invoice.company_id.id]).invoice = self.invoice.id
        self.assertEqual(call.invoice, self.invoice)

    def test_origin_invoice_wins_over_a_newer_invoice(self):
        newer = self._post_invoice()
        call = self._create_call(
            partner=self.partner.id, direction='outgoing',
            origin_model='account.move', origin_res_id=self.invoice.id)
        call._match_call_records()
        self.assertEqual(call.invoice, self.invoice)
        other_call = self._create_call(partner=self.partner.id)
        other_call._match_call_records()
        self.assertEqual(other_call.invoice, newer)

    def test_origin_vendor_bill_is_not_linked(self):
        bill = self._post_invoice(move_type='in_invoice')
        call = self._create_call(
            partner=self.partner.id, direction='outgoing',
            origin_model='account.move', origin_res_id=bill.id)
        call._match_call_records()
        self.assertEqual(call.invoice, self.invoice)

    def test_invoice_in_payment_is_ignored(self):
        self.invoice.sudo().payment_state = 'in_payment'
        self.assertFalse(self.Move.get_invoice_by_partner(self.partner))

    def test_failed_lookup_keeps_the_transaction(self):
        call = self._create_call(partner=self.partner.id)

        def broken_lookup(moves, partner):
            moves.env.cr.execute('SELECT missing_column FROM account_move')

        with patch.object(type(self.Move), 'get_invoice_by_partner',
                          autospec=True, side_effect=broken_lookup), \
                mute_logger('odoo.sql_db', 'odoo.addons.connect_account.models.call'):
            call._match_call_records()
        compat.invalidate_recordset(call)
        self.assertEqual(call.partner, self.partner)
        self.assertFalse(call.invoice)

    def test_serialization_failure_reaches_the_retry(self):
        call = self._create_call(partner=self.partner.id)
        with patch.object(type(self.Move), 'get_invoice_by_partner',
                          autospec=True, side_effect=TransactionRollbackError), \
                self.assertRaises(TransactionRollbackError):
            call._match_call_records()

    def test_invoice_fields_without_connect_access(self):
        user = new_test_user(
            self.env(su=True), login='account_bridge_accountant', groups='account.group_account_invoice')
        fields = self.Move.with_user(user).fields_get()
        self.assertNotIn('connect_calls', fields)
        self.assertNotIn('connect_calls_count', fields)

    def test_summary_is_saved_when_the_invoice_is_not_readable(self):
        self.Settings.set_param('register_summary', True)
        agent = new_test_user(
            self.env(su=True), login='account_summary_agent', groups='base.group_user,connect.group_user')
        call = self._create_call(
            partner=self.partner.id, invoice=self.invoice.id, answered_user=agent.id)
        self.env['base'].flush()
        self.env.cache.invalidate()
        with self.mock_connect_reload_view():
            call.with_user(agent).summary = '<p>Send the reminder.</p>'
        for record in (self.invoice, self.partner):
            self.assertEqual(self.env['mail.message'].sudo().search_count([
                ('model', '=', record._name), ('res_id', '=', record.id),
                ('body', 'ilike', 'Send the reminder'),
            ]), 1, record._name)
