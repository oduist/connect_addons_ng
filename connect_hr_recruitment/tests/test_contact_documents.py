from unittest.mock import patch

from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestHrRecruitmentPhoneDocuments(TransactionCase):

    def test_exact_contact_documents(self):
        contact = self.env['res.partner'].create({
            'name': 'HrRecruitment Contact', 'email': 'hr_recruitment@example.test'})

        def doc(key):
            with patch.object(type(self.env['oduist.license']), 'check_license', return_value=True):
                result, = contact._connect_contact_documents(key)
            return result

        candidate = self.env['hr.applicant'].create({
            'partner_id': contact.id, 'partner_name': contact.name, 'email_from': contact.email})
        self.assertEqual(self.env['hr.applicant'].search(doc('applicants')['domain']), candidate)
        self.assertEqual(doc('applicants')['context'], {
            'default_partner_name': contact.name, 'default_partner_id': contact.id})
