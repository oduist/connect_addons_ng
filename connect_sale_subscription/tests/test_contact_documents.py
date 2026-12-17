from unittest.mock import patch

from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestSaleSubscriptionPhoneDocuments(TransactionCase):

    def test_exact_contact_documents(self):
        contact = self.env['res.partner'].create({
            'name': 'SaleSubscription Contact', 'email': 'sale_subscription@example.test'})

        def doc(key):
            with patch.object(type(self.env['oduist.license']), 'check_license', return_value=True):
                result, = contact._connect_contact_documents(key)
            return result

        plan = self.env['sale.subscription.plan'].search([], limit=1)
        if not plan:
            plan = self.env['sale.subscription.plan'].create({
                'name': 'Test monthly', 'billing_period_value': 1, 'billing_period_unit': 'month'})
        regular, recurring = self.env['sale.order'].create([
            {'partner_id': contact.id}, {'partner_id': contact.id, 'plan_id': plan.id}])
        self.assertTrue(recurring.is_subscription)
        self.assertEqual(self.env['sale.order'].search(doc('subscriptions')['domain']), recurring)
        self.assertEqual(self.env['sale.order'].search(doc('sales')['domain']), regular)
        self.assertEqual(doc('subscriptions')['context'], {
            'default_partner_id': contact.id, 'default_subscription_state': '1_draft'})
