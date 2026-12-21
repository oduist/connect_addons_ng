from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestHelpdeskPhoneDocuments(TransactionCase):

    def test_exact_contact_documents(self):
        contact = self.env['res.partner'].create({
            'name': 'Helpdesk Contact', 'email': 'helpdesk@example.test'})

        def doc(key):
            result, = contact._connect_contact_documents(key)
            return result

        ticket = self.env['helpdesk.ticket'].create({'name': 'Request', 'partner_id': contact.id})
        self.assertEqual(self.env['helpdesk.ticket'].search(doc('tickets')['domain']), ticket)
        self.assertEqual(doc('tickets')['context']['default_partner_id'], contact.id)
