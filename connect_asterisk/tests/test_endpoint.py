# -*- coding: utf-8 -*-
"""connect.asterisk.endpoint tests."""
from jinja2.exceptions import SecurityError

from odoo.exceptions import AccessError, ValidationError
from odoo.tests import new_test_user, tagged

from .common import AsteriskTestCommon


@tagged('post_install', '-at_install', 'connect_asterisk')
class TestAsteriskEndpoint(AsteriskTestCommon):

    def test_sip_user_computed_from_channel(self):
        self.assertEqual(self.endpoint.asterisk_sip_user, '101')

    def test_sip_password_generated_on_create(self):
        self.assertTrue(self.endpoint.sudo().asterisk_sip_password)

    def test_sip_password_generated_when_channel_is_added(self):
        phone = self.env['connect.asterisk.endpoint'].create({'name': 'New phone'})
        self.assertFalse(phone.sudo().asterisk_sip_password)
        phone.asterisk_channel = 'PJSIP/104'
        password = phone.sudo().asterisk_sip_password
        self.assertTrue(password)
        phone.asterisk_channel = 'PJSIP/105'
        self.assertEqual(phone.sudo().asterisk_sip_password, password)

    def test_templates_isolate_values_and_code(self):
        Template = self.env['connect.asterisk.template'].sudo()
        text = Template.render('sip_peer', dict(
            name='Desk\n#exec id\n[rogue];--', sip_user='101', sip_password='a;b', transport='tls'))
        lines = text.splitlines()
        self.assertFalse([line for line in lines if line.startswith(('#', '[rogue'))])
        self.assertIn('[101](tls-user)', lines)
        self.assertIn(r'inbound_auth/password = a\;b', lines)
        self.assertIn('[tls-user](!)', Template.render('sip_peer_header', {}))
        peer = Template.search([('key', '=', 'sip_peer')])
        peer.content = "{{ name.__class__.__mro__[1].__subclasses__() }}"
        with self.assertRaises(SecurityError):
            Template.render('sip_peer', {'name': 'Desk'})

    def test_only_an_administrator_reassigns_a_phone(self):
        employee = new_test_user(self.env, login='ast-phone', groups='base.group_user,connect.group_user')
        owner = self.env['connect.user'].create({'user': employee.id})
        self.endpoint.connect_user_id = owner
        phone = self.endpoint.with_user(employee)
        phone.write({'name': 'My phone', 'connect_user_id': owner.id})
        with self.assertRaises(AccessError):
            phone.connect_user_id = self.connect_user.id
        admin = new_test_user(self.env, login='ast-phone-admin', groups='base.group_user,connect.group_admin')
        self.endpoint.with_user(admin).connect_user_id = self.connect_user.id
        self.assertEqual(self.endpoint.connect_user_id, self.connect_user)

    def test_regenerate_password(self):
        old = self.endpoint.sudo().asterisk_sip_password
        self.endpoint.sudo().action_regenerate_asterisk_sip_password()
        self.assertNotEqual(self.endpoint.sudo().asterisk_sip_password, old)

    def test_channel_format_constraint(self):
        with self.assertRaises(ValidationError):
            self.env['connect.asterisk.endpoint'].create({
                'name': 'Bad', 'asterisk_channel': 'PJSIP101'})
        with self.assertRaises(ValidationError):
            self.env['connect.asterisk.endpoint'].create({
                'name': 'Bad', 'asterisk_channel': 'PJSIP/1 01'})
        for channel in ('PJSIP/101\n', 'PJSIP/101\n[rogue]', 'PJSIP/101]'):
            with self.assertRaises(ValidationError):
                self.env['connect.asterisk.endpoint'].create({'name': 'Bad', 'asterisk_channel': channel})

    def test_channel_unique_constraint(self):
        with self.assertRaises(ValidationError):
            self.env['connect.asterisk.endpoint'].create({
                'name': 'Duplicate', 'asterisk_channel': 'PJSIP/101'})

    def test_get_endpoint_by_channel(self):
        Endpoint = self.env['connect.asterisk.endpoint']
        self.assertEqual(
            Endpoint.get_endpoint_by_channel('PJSIP/101-0000af'),
            self.endpoint)
        self.assertEqual(
            Endpoint.get_endpoint_by_channel('PJSIP/101'), self.endpoint)
        self.assertFalse(Endpoint.get_endpoint_by_channel('PJSIP/999-0001'))
        self.assertFalse(Endpoint.get_endpoint_by_channel(''))

    def test_get_user_by_uri(self):
        User = self.env['connect.user']
        self.assertEqual(
            User.get_user_by_uri('sip:101@pbx.example.com'),
            self.connect_user)
        self.assertEqual(User.get_user_by_uri('101'), self.connect_user)
        self.assertFalse(User.get_user_by_uri('sip:999@pbx.example.com'))
        self.assertFalse(User.get_user_by_uri(False))

    def test_originate_variables(self):
        self.endpoint.asterisk_auto_answer_header = 'Answer-Mode: Auto'
        self.connect_user.asterisk_originate_vars = 'FOO=bar\n\nBAZ=1'
        variables = self.endpoint._get_originate_variables()
        self.assertIn('PJSIP_HEADER(add,Answer-Mode)=Auto', variables)
        self.assertIn('FOO=bar', variables)
        self.assertIn('BAZ=1', variables)

    def test_auto_answer_header_names_are_valid(self):
        options = [key for key, _ in self.endpoint._fields['asterisk_auto_answer_header'].selection]
        self.assertIn('Call Info: Answer-After=0', options)
        for option in options:
            self.endpoint.asterisk_auto_answer_header = option
            header = next(v for v in self.endpoint._get_originate_variables() if v.startswith('PJSIP_HEADER('))
            self.assertRegex(header, r'^PJSIP_HEADER\(add,[A-Za-z-]+\)=.')
            if option == 'Call Info: Answer-After=0':
                self.assertEqual(header, 'PJSIP_HEADER(add,Call-Info)=Answer-After=0')

    def test_originate_variables_sip_header(self):
        endpoint = self.env['connect.asterisk.endpoint'].create({
            'name': 'Old phone', 'asterisk_channel': 'SIP/103',
            'asterisk_auto_answer_header': 'Answer-Mode: Auto',
        })
        variables = endpoint._get_originate_variables()
        self.assertIn('SIPADDHEADER=Answer-Mode: Auto', variables)
