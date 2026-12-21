from unittest.mock import patch

from odoo.exceptions import AccessError
from odoo.tests import TransactionCase, new_test_user, tagged


@tagged('post_install', '-at_install')
class TestContactDocuments(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.user = new_test_user(cls.env, login='documents_reader', groups='base.group_user,connect.group_user')
        cls.partner = cls.env['res.partner'].create({'name': 'Customer'})
        cls.contact = cls.partner.with_user(cls.user)
        cls.spec = {
            'bridge': 'connect', 'model': 'res.partner', 'link': 'parent_id',
            'label': 'Contacts', 'sequence': 1, 'create': 'New child',
        }

    def test_domain_and_count_use_identical_contact_rules_and_companies(self):
        second = self.env['res.company'].create({'name': 'Second document company'})
        self.user.company_ids = [(4, second.id)]
        good, hidden, other = self.env['res.partner'].create([
            {'name': 'Visible', 'parent_id': self.partner.id},
            {'name': 'Hidden', 'parent_id': self.partner.id},
            {'name': 'Other', 'parent_id': self.partner.id, 'company_id': second.id},
        ])
        self.env['ir.rule'].create({
            'name': 'Filter one contact', 'model_id': self.env['ir.model']._get_id('res.partner'),
            'domain_force': str([('id', '!=', hidden.id)]),
        })
        with patch.object(type(self.contact), '_connect_document_types', return_value={'children': self.spec}), \
                patch.object(type(self.env['oduist.license']), 'check_license', return_value=True):
            doc, = self.contact.with_context(allowed_company_ids=[self.env.company.id])._connect_contact_documents()
            self.assertEqual(doc['count'], 1)
            self.assertEqual(self.contact.search(doc['domain']).ids, good.ids)
            extra, = self.contact.with_context(
                allowed_company_ids=[self.env.company.id, second.id])._connect_contact_documents('children')
            self.assertEqual(extra['count'], 2)
            self.assertEqual(other.company_id, second)
            with self.assertRaises(AccessError):
                hidden.with_user(self.user)._connect_contact_documents()

    def test_reject_unlicensed_or_inaccessible_actions(self):
        specs = {'children': self.spec, 'private': dict(self.spec, model='connect.settings')}
        with patch.object(type(self.contact), '_connect_document_types', return_value=specs), \
                patch.object(type(self.env['oduist.license']), 'check_license', return_value=False) as license_check:
            self.assertFalse(self.contact._connect_contact_documents())
            license_check.return_value = True
            self.assertFalse(self.contact._connect_contact_documents('private'))
            self.assertFalse(self.contact._connect_contact_documents('not_installed'))

    def test_creation_does_not_count_existing_documents(self):
        types = {'children': self.spec, 'read_only': dict(self.spec, create=False)}
        with patch.object(type(self.partner), '_connect_document_types', return_value=types), \
                patch.object(type(self.env['oduist.license']), 'check_license', return_value=True) as entitled, \
                patch.object(type(self.partner), 'search_count', side_effect=AssertionError('Unexpected count')):
            doc, = self.partner._connect_contact_documents('children', create_only=True)
            self.assertIsNone(doc['count'])
            self.assertEqual(doc['context'], {'default_parent_id': self.partner.id})
            self.assertFalse(self.partner._connect_contact_documents('read_only', create_only=True))
            entitled.return_value = False
            self.assertFalse(self.partner._connect_contact_documents('children', create_only=True))
