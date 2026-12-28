from odoo.tests import TransactionCase, new_test_user, tagged


@tagged('post_install', '-at_install')
class TestProjectPhoneDocuments(TransactionCase):

    def test_creation_requires_access_to_native_form_dependencies(self):
        if 'project.role' not in self.env:
            self.skipTest('Project roles are not installed')
        user = new_test_user(self.env, login='project_phone_reader', groups='base.group_user,connect.group_user')
        contact = user.partner_id.with_user(user)
        self.assertFalse(contact._connect_document_types()['tasks']['create'])
        self.assertFalse(contact._connect_contact_documents('tasks'))

    def test_exact_contact_documents(self):
        contact = self.env['res.partner'].create({
            'name': 'Project Contact', 'email': 'project@example.test'})

        def doc(key):
            result, = contact._connect_contact_documents(key)
            return result

        project = self.env['project.project'].create({'name': 'Deploy', 'partner_id': contact.id})
        task = self.env['project.task'].create({
            'name': 'Install', 'partner_id': contact.id, 'project_id': project.id})
        self.assertEqual(self.env['project.project'].search(doc('projects')['domain']), project)
        self.assertEqual(self.env['project.task'].search(doc('tasks')['domain']), task)
        self.assertEqual(doc('tasks')['context']['default_partner_id'], contact.id)
        self.env['project.task'].create({
            'name': 'Task template', 'partner_id': contact.id,
            'project_id': project.id, 'is_template': True})
        template = self.env['project.project'].create({
            'name': 'Project template', 'partner_id': contact.id, 'is_template': True})
        self.env['project.task'].create({
            'name': 'Template step', 'partner_id': contact.id, 'project_id': template.id})
        self.assertEqual(self.env['project.project'].search(doc('projects')['domain']), project)
        self.assertEqual(self.env['project.task'].search(doc('tasks')['domain']), task)
