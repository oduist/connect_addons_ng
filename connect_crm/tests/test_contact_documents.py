from unittest.mock import patch

from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestCrmPhoneDocuments(TransactionCase):

    def test_exact_contact_documents(self):
        contact = self.env['res.partner'].create({
            'name': 'Crm Contact', 'email': 'crm@example.test'})

        def doc(key):
            with patch.object(type(self.env['oduist.license']), 'check_license', return_value=True):
                result, = contact._connect_contact_documents(key)
            return result

        lead = self.env['crm.lead'].create({
            'name': 'Customer opportunity', 'type': 'opportunity', 'partner_id': contact.id})
        self.assertEqual(self.env['crm.lead'].search(doc('crm')['domain']), lead)
        self.assertEqual(doc('crm')['context'], {'default_partner_id': contact.id, 'default_type': 'opportunity'})
