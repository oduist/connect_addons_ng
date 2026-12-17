from unittest.mock import patch

from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestProjectPhoneDocuments(TransactionCase):

    def test_exact_contact_documents(self):
        contact = self.env['res.partner'].create({
            'name': 'Project Contact', 'email': 'project@example.test'})

        def doc(key):
            with patch.object(type(self.env['oduist.license']), 'check_license', return_value=True):
                result, = contact._connect_contact_documents(key)
            return result

        project = self.env['project.project'].create({'name': 'Deploy', 'partner_id': contact.id})
        task = self.env['project.task'].create({
            'name': 'Install', 'partner_id': contact.id, 'project_id': project.id})
        self.assertEqual(self.env['project.project'].search(doc('projects')['domain']), project)
        self.assertEqual(self.env['project.task'].search(doc('tasks')['domain']), task)
        self.assertEqual(doc('tasks')['context']['default_partner_id'], contact.id)
