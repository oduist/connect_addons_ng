from unittest.mock import patch

from psycopg2.extensions import TransactionRollbackError

from odoo.addons.connect import compat
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import new_test_user, tagged
from odoo.tools import mute_logger

from .common import ConnectSaleTestCommon


@tagged('post_install', '-at_install')
class TestCallLinks(ConnectSaleTestCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.order = cls.Order.create({'partner_id': cls.partner.id})
        cls.other_company = cls.env['res.company'].create({'name': 'Second Sales Company'})
        cls.env.user.company_ids += cls.other_company

    def _create_other_order(self):
        return self.Order.with_context(allowed_company_ids=self.other_company.ids).create({
            'partner_id': self.partner.id, 'company_id': self.other_company.id})

    def test_unlinked_order_is_not_linked_again(self):
        call = self._create_call(partner=self.partner.id)
        call._match_call_records()
        self.assertEqual(call.sale_order, self.order)
        call.unlink_sale_order()
        call._match_call_records()
        self.assertFalse(call.sale_order)
        action = call.create_sale_order_button()
        self.assertFalse(action['res_id'])
        self.assertEqual(action['context']['connect_call_id'], call.id)
        self.assertEqual(action['context']['connect_sale_order_call_id'], call.id)
        call.sale_order = self.order
        self.assertFalse(call.sale_order_unlinked)

    def test_existing_order_action_does_not_carry_call(self):
        call = self._create_call(partner=self.partner.id)
        action = call.create_sale_order_button()
        self.assertEqual(action['res_id'], self.order.id)
        self.assertNotIn('connect_call_id', action['context'])
        self.assertNotIn('connect_sale_order_call_id', action['context'])

    def test_routed_call_uses_its_company(self):
        call = self._create_call(
            partner=self.partner.id, routing_company_id=self.other_company.id)
        call._match_call_records()
        self.assertFalse(call.sale_order)
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            call.sale_order = self.order
        other_order = self._create_other_order()
        call._match_call_records()
        self.assertEqual(call.sale_order, other_order)

    def test_routed_call_button_uses_its_company(self):
        call = self._create_call(
            partner=self.partner.id, routing_company_id=self.other_company.id)
        action = call.create_sale_order_button()
        self.assertFalse(action['res_id'])
        self.assertEqual(action['context']['allowed_company_ids'], self.other_company.ids)
        self.assertEqual(action['context']['default_partner_id'], self.partner.id)
        order = self.Order.with_context(**action['context']).create({
            'partner_id': self.partner.id})
        self.assertEqual(order.company_id, self.other_company)
        self.assertEqual(order.partner_id, self.partner)
        self.assertEqual(call.sale_order, order)

    def test_order_read_without_connect_access(self):
        user = new_test_user(
            self.env, login='sale_bridge_salesman', groups='sales_team.group_sale_manager')
        fields = self.Order.with_user(user).fields_get()
        self.assertNotIn('connect_calls', fields)
        self.assertNotIn('connect_calls_count', fields)

    def test_deleted_call_does_not_block_order(self):
        call = self._create_call()
        call_id = call.id
        call.unlink()
        self.assertTrue(self.Order.with_context(connect_sale_order_call_id=call_id).create({
            'partner_id': self.partner.id}))

    def test_origin_order_wins_over_a_newer_order(self):
        newer = self.Order.create({'partner_id': self.partner.id})
        call = self._create_call(
            partner=self.partner.id, direction='outgoing',
            origin_model='sale.order', origin_res_id=self.order.id)
        call._match_call_records()
        self.assertEqual(call.sale_order, self.order)
        call.unlink_sale_order()
        call._match_call_records()
        self.assertFalse(call.sale_order)
        other_call = self._create_call(partner=self.partner.id)
        other_call._match_call_records()
        self.assertEqual(other_call.sale_order, newer)

    def test_origin_order_of_another_company_is_not_linked(self):
        call = self._create_call(
            partner=self.partner.id, routing_company_id=self.other_company.id,
            direction='outgoing', origin_model='sale.order', origin_res_id=self.order.id)
        call._match_call_records()
        self.assertFalse(call.sale_order)

    def test_failed_lookup_keeps_the_transaction(self):
        call = self._create_call(partner=self.partner.id)

        def broken_lookup(orders, partner):
            orders.env.cr.execute('SELECT missing_column FROM sale_order')

        with patch.object(type(self.Order), 'get_order_by_partner',
                          autospec=True, side_effect=broken_lookup), \
                mute_logger('odoo.sql_db', 'odoo.addons.connect_sale.models.call'):
            call._match_call_records()
        compat.invalidate_recordset(call)
        self.assertEqual(call.partner, self.partner)
        self.assertFalse(call.sale_order)

    def test_serialization_failure_reaches_the_retry(self):
        call = self._create_call(partner=self.partner.id)
        with patch.object(type(self.Order), 'get_order_by_partner',
                          autospec=True, side_effect=TransactionRollbackError), \
                self.assertRaises(TransactionRollbackError):
            call._match_call_records()

    def test_summary_is_saved_when_the_order_is_not_readable(self):
        self.Settings.set_param('register_summary', True)
        agent = new_test_user(
            self.env, login='sale_summary_agent', groups='base.group_user,connect.group_user')
        call = self._create_call(
            partner=self.partner.id, sale_order=self.order.id, answered_user=agent.id)
        self.env['base'].flush()
        self.env.cache.invalidate()
        with self.mock_connect_reload_view():
            call.with_user(agent).summary = '<p>Send the offer.</p>'
        for record in (self.order, self.partner):
            self.assertEqual(self.env['mail.message'].search_count([
                ('model', '=', record._name), ('res_id', '=', record.id),
                ('body', 'ilike', 'Send the offer'),
            ]), 1, record._name)

    def test_order_from_another_form_does_not_take_the_call(self):
        call = self._create_call(partner=self.partner.id)
        self.Order.with_context(connect_call_id=call.id).create({'partner_id': self.partner.id})
        self.assertFalse(call.sale_order)

    def test_hidden_call_does_not_block_order(self):
        user = new_test_user(
            self.env, login='sale_other_agent',
            groups='sales_team.group_sale_manager,connect.group_user')
        call = self._create_call(partner=self.partner.id)
        order = self.Order.with_user(user).with_context(
            connect_sale_order_call_id=call.id).create({'partner_id': self.partner.id})
        self.assertTrue(order)
        self.assertFalse(call.sale_order)

    def test_order_is_unlinked_without_access_to_it(self):
        agent = new_test_user(
            self.env, login='sale_unlink_agent', groups='base.group_user,connect.group_user')
        call = self._create_call(
            partner=self.partner.id, sale_order=self.order.id, answered_user=agent.id)
        # Run the pending tracking of the fixtures. It would cache the order.
        self.env.cr.flush()
        self.env['base'].flush()
        self.env.cache.invalidate()
        # The fixture call disables tracking, so take the call without its context.
        self.Call.with_user(agent).browse(call.id).unlink_sale_order()
        self.env.cr.flush()
        self.assertFalse(call.sale_order)
        tracking = self.env['mail.tracking.value'].sudo().search([
            ('mail_message_id.model', '=', 'connect.call'), ('mail_message_id.res_id', '=', call.id)])
        self.assertEqual(tracking.mapped('old_value_char'), [self.order.display_name])

    def test_unreadable_order_cannot_be_linked(self):
        agent = new_test_user(
            self.env, login='sale_link_agent', groups='base.group_user,connect.group_user')
        call = self._create_call(answered_user=agent.id)
        calls = self.Call.with_user(agent)
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            calls.browse(call.id).sale_order = self.order.id
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            calls.create({'answered_user': agent.id, 'sale_order': self.order.id})
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            calls.with_context(default_sale_order=self.order.id).create({'answered_user': agent.id})
        compat.invalidate_recordset(call)
        self.assertFalse(call.sale_order)
