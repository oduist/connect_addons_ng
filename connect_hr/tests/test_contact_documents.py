from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestHrPhoneDocuments(TransactionCase):

    def test_employees_need_a_work_contact(self):
        """Odoo 15 employees have no work contact, so the shortcut is left out."""
        contact = self.env['res.partner'].create({
            'name': 'Hr Contact', 'email': 'hr@example.test'})
        self.assertFalse(contact._connect_contact_documents('employees'))
