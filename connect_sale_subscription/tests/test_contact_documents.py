from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestSaleSubscriptionPhoneDocuments(TransactionCase):

    def test_exact_contact_documents(self):
        contact = self.env['res.partner'].create({
            'name': 'SaleSubscription Contact', 'email': 'sale_subscription@example.test'})

        def doc(key):
            result, = contact._connect_contact_documents(key)
            return result

        regular = self.env['sale.order'].create({'partner_id': contact.id})
        subscriptions = doc('subscriptions')
        self.assertEqual(subscriptions['model'], 'sale.subscription')
        self.assertIn(('partner_id', '=', contact.id), subscriptions['domain'])
        self.assertEqual(subscriptions['context'], {'default_partner_id': contact.id})
        self.assertEqual(self.env['sale.order'].search(doc('sales')['domain']), regular)
