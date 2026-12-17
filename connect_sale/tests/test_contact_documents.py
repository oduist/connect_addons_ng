from unittest.mock import patch

from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestSalePhoneDocuments(TransactionCase):

    def test_exact_contact_documents(self):
        contact = self.env['res.partner'].create({
            'name': 'Sale Contact', 'email': 'sale@example.test'})

        def doc(key):
            with patch.object(type(self.env['oduist.license']), 'check_license', return_value=True):
                result, = contact._connect_contact_documents(key)
            return result

        order = self.env['sale.order'].create({'partner_id': contact.id})
        self.assertEqual(self.env['sale.order'].search(doc('sales')['domain']), order)
        self.assertEqual(doc('sales')['context']['default_partner_id'], contact.id)
