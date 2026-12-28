from odoo.tests import TransactionCase, new_test_user, tagged


@tagged('post_install', '-at_install')
class TestHrRecruitmentPhoneDocuments(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.contact = cls.env['res.partner'].create({
            'name': 'HrRecruitment Contact', 'email': 'hr_recruitment@example.test'})
        cls.recruiter = new_test_user(
            cls.env, login='phone_recruiter',
            groups='connect.group_user,hr_recruitment.group_hr_recruitment_user')

    def _create_applicant(self, **vals):
        return self.env['hr.applicant'].create({
            'partner_id': self.contact.id, 'partner_name': self.contact.name,
            'email_from': self.contact.email, **vals})

    def _documents(self, user):
        return self.contact.with_user(user)._connect_contact_documents('applicants')

    def test_exact_contact_documents(self):
        candidate = self._create_applicant()
        doc, = self._documents(self.recruiter)
        applicants = self.env['hr.applicant'].with_user(self.recruiter)
        self.assertEqual(applicants.search(doc['domain']), candidate)
        self.assertEqual(doc['count'], 1)
        self.assertEqual(doc['context'], {
            'default_partner_name': self.contact.name, 'default_partner_id': self.contact.id})

    def test_recruiter_creates_application_for_contact(self):
        doc, = self._documents(self.recruiter)
        self.assertEqual(doc['count'], 0)
        self.assertTrue(doc['create'])
        applicant = self.env['hr.applicant'].with_user(self.recruiter).with_context(**doc['context']).create({})
        self.assertEqual(applicant.partner_id, self.contact)
        self.assertEqual(applicant.partner_name, self.contact.name)
        self.assertEqual(applicant.email_from, self.contact.email)

    def test_talent_is_not_an_application(self):
        candidate = self._create_applicant()
        pool = self.env['hr.talent.pool'].create({'name': 'Test pool'})
        talent = self.env['talent.pool.add.applicants'].create({
            'applicant_ids': [(6, 0, candidate.ids)], 'talent_pool_ids': [(6, 0, pool.ids)]})._add_applicants_to_pool()
        self.assertNotEqual(talent, candidate)
        self.assertEqual(talent.partner_id, self.contact)
        doc, = self._documents(self.recruiter)
        self.assertEqual(doc['count'], 1)
        self.assertEqual(self.env['hr.applicant'].search(doc['domain']), candidate)

    def test_archived_application_is_not_listed(self):
        candidate = self._create_applicant()
        self._create_applicant(active=False)
        doc, = self._documents(self.recruiter)
        self.assertEqual(doc['count'], 1)
        self.assertEqual(self.env['hr.applicant'].search(doc['domain']), candidate)

    def test_only_selected_companies_are_listed(self):
        company = self.env.company
        other = self.env['res.company'].create({'name': 'Other recruitment company'})
        self.recruiter.company_ids = [(4, other.id)]
        own = self._create_applicant(company_id=company.id)
        shared = self._create_applicant(company_id=False)
        foreign = self._create_applicant(company_id=other.id)
        contact = self.contact.with_user(self.recruiter)
        for companies, expected in ((company, own | shared), (company | other, own | shared | foreign)):
            scoped = contact.with_context(allowed_company_ids=companies.ids)
            doc, = scoped._connect_contact_documents('applicants')
            self.assertEqual(doc['count'], len(expected))
            self.assertEqual(scoped.env['hr.applicant'].search(doc['domain']), expected)

    def test_recruitment_access_limits_documents(self):
        interviewer = new_test_user(
            self.env, login='phone_interviewer',
            groups='connect.group_user,hr_recruitment.group_hr_recruitment_interviewer')
        operator = new_test_user(
            self.env, login='phone_operator', groups='base.group_user,connect.group_user')
        self._create_applicant()
        self.assertFalse(self._documents(operator))
        self.assertFalse(self._documents(interviewer))
        self._create_applicant(interviewer_ids=[(4, interviewer.id)])
        doc, = self._documents(interviewer)
        self.assertEqual(doc['count'], 1)
        self.assertFalse(doc['create'])
