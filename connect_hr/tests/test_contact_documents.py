from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestHrPhoneDocuments(TransactionCase):

    def test_exact_contact_documents(self):
        contact = self.env['res.partner'].create({
            'name': 'Hr Contact', 'email': 'hr@example.test'})

        def doc(key):
            result, = contact._connect_contact_documents(key)
            return result

        employee = self.env['hr.employee'].create({'name': 'Colleague', 'work_contact_id': contact.id})
        self.assertEqual(self.env['hr.employee'].search(doc('employees')['domain']), employee)
        self.assertFalse(doc('employees')['create'])
