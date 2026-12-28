from odoo.tests import new_test_user

from .common import ConnectHrTestCommon


class TestEmployeeLookup(ConnectHrTestCommon):

    def test_lookup_by_work_phone(self):
        emp = self.Employee.create({'name': 'Bob', 'work_phone': '+380671234567'})
        self.env.flush_all()
        found = self.Employee.get_employee_by_number('380671234567')
        self.assertEqual(found, emp)

    def test_lookup_by_mobile(self):
        emp = self.Employee.create({'name': 'Sue', 'mobile_phone': '+380509999999'})
        self.env.flush_all()
        self.assertEqual(self.Employee.get_employee_by_number('+380509999999'), emp)

    def test_lookup_unknown_returns_empty(self):
        self.assertFalse(self.Employee.get_employee_by_number('+380000000000'))

    def test_lookup_reads_local_number_in_employee_company(self):
        company = self.env['res.company'].create({
            'name': 'Kyiv', 'country_id': self.env.ref('base.ua').id})
        emp = self.Employee.create({
            'name': 'Local', 'company_id': company.id, 'mobile_phone': '067 123 45 67'})
        self.assertEqual(emp.mobile_normalized, '+380671234567')
        employees = self.Employee.with_company(company)
        for number in ('+380671234567', '380671234567', '0671234567'):
            with self.subTest(number=number):
                self.assertEqual(employees.get_employee_by_number(number), emp)
        self.assertFalse(self.Employee.get_employee_by_number('+380671234567'))

    def test_lookup_in_a_company_without_country(self):
        company = self.env['res.company'].create({'name': 'No country'})
        employees = self.Employee.with_company(company)
        emp, local = self.Employee.create([
            {'name': 'International', 'company_id': company.id, 'mobile_phone': '+380 67 123-45-67'},
            {'name': 'National', 'company_id': company.id, 'mobile_phone': '067 765 43 21'}])
        for number in ('+380671234567', '380671234567'):
            with self.subTest(number=number):
                self.assertEqual(employees.get_employee_by_number(number), emp)
        # The national number cannot be converted and must not become a foreign one.
        self.assertEqual(local.mobile_normalized, '0677654321')
        self.assertEqual(employees.get_employee_by_number('0677654321'), local)
        self.assertFalse(employees.get_employee_by_number('+677654321'))

    def test_lookup_of_a_number_written_with_a_slash(self):
        company = self.env['res.company'].create({'name': 'No country'})
        emp, local = self.Employee.create([
            {'name': 'International', 'company_id': company.id, 'mobile_phone': '0049 30/1234567'},
            {'name': 'National', 'company_id': company.id, 'mobile_phone': '030/7654321'}])
        employees = self.Employee.with_company(company)
        self.assertEqual(employees.get_employee_by_number('+49301234567'), emp)
        self.assertEqual(employees.get_employee_by_number('0307654321'), local)

    def test_extensions_and_names_are_skipped(self):
        self.Employee.create({'name': 'Short', 'mobile_phone': '1001'})
        for number in ('1001', 'anonymous', '', False, None):
            with self.subTest(number=number):
                self.assertFalse(self.Employee.get_employee_by_number(number))

    def test_employees_stay_readable_without_hr_or_connect_role(self):
        emp = self.Employee.create({'name': 'Bob', 'mobile_phone': '+380671234567'})
        phones = {'phone_normalized', 'mobile_normalized'}
        calls = {'connect_calls', 'connect_calls_count'}
        for login, groups, visible in (
            ('hr-none', 'base.group_user', set()),
            ('hr-connect', 'base.group_user,connect.group_user', set()),
            ('hr-officer', 'base.group_user,hr.group_hr_user', phones),
            ('hr-both', 'base.group_user,hr.group_hr_user,connect.group_user', phones | calls),
        ):
            with self.subTest(groups=groups):
                user = new_test_user(self.env, login=login, groups=groups)
                self.env.flush_all()
                self.env.invalidate_all()
                employee = self.Employee.with_user(user).browse(emp.id)
                self.assertEqual(employee.name, 'Bob')
                if visible:
                    values, = employee.read([])
                    self.assertEqual((phones | calls) & values.keys(), visible)
