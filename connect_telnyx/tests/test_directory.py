from datetime import timedelta
from unittest.mock import patch
from urllib.parse import parse_qs
from xml.etree import ElementTree

from odoo import fields
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import new_test_user, tagged

from ..models.directory import _t9
from .common import TelnyxTestCommon


@tagged('post_install', '-at_install')
class TestTelnyxDirectory(TelnyxTestCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.operator = cls._create_web_phone_user('directory_operator', message_provider='telnyx')
        cls.peer = cls._create_web_phone_user('directory_peer')
        cls.peer.user.name = 'Camille Test'
        cls._grant_group(cls.operator.user, 'connect.group_user')
        cls.env['connect.telnyx.exten'].create({
            'number': '8296', 'dst': f'connect.user,{cls.peer.id}'})
        cls.directory = cls.env['connect.user'].with_user(cls.operator.user)
        cls.number = '+48221811003'
        cls.contact = cls.env['res.partner'].create({
            'name': 'Łukasz Example', 'phone': cls.number, 'email': 'sample@example.test',
            'country_id': cls.env.ref('base.pl').id})

    def test_t9_handles_person_names_and_recomputes(self):
        self.assertEqual(_t9('Émile'), '36453')
        self.assertEqual(_t9('Łukasz'), '585279')
        self.assertEqual(_t9('Миша'), '5482')
        result = self.directory.telnyx_directory('585279')
        self.assertIn(self.contact.id, [row['id'] for row in result['partners']])
        self.contact.name = 'Alpha changed'
        result = self.directory.telnyx_directory('585279')
        self.assertNotIn(self.contact.id, [row['id'] for row in result['partners']])
        self.assertTrue(self.directory.telnyx_directory('Alpha')['partners'])

    def test_dialing_country_keeps_pbx_numbers_and_codes(self):
        numbers = self.directory.telnyx_normal_number
        self.assertIn('PL', {item['code'] for item in self.directory.telnyx_countries()})
        self.assertEqual(numbers('22 181 10 03', 'PL'), self.number)
        self.assertEqual(numbers('+48 22-181-10-03', 'GB'), self.number)
        self.assertEqual(numbers('0048 22-181-10-03', 'GB'), self.number)
        self.assertEqual(numbers('11 6123 4560', 'BR'), '+5511961234560')
        self.assertEqual(numbers('11 2345 6789', 'BR'), '+551123456789')
        self.assertEqual(numbers('8296', 'PL'), '8296')
        self.assertEqual(numbers('*72*8925', 'PL'), '*72*8925')
        self.assertEqual(numbers('020 7946 0001', 'GB'), '+442079460001')
        for value in ('Camille', 'sip:abc@host', '+a', '1+23', '12345678901234567'):
            with self.assertRaises(ValidationError):
                numbers(value, 'PL')
        result = self.directory.telnyx_directory('22 181 10 03', 'PL')
        self.assertEqual(result['normalized'], self.number)
        self.assertIn(self.contact.id, [item['id'] for item in result['partners']])

    def test_long_destination_uses_exact_then_pattern_then_international(self):
        dial = self.directory.telnyx_dial_destination
        mobile = self.directory.telnyx_mobile_dial_allowed
        extensions = self.env['connect.telnyx.exten']
        self.assertTrue(mobile('12025550144'))
        self.assertEqual(dial('0012025550144'), '+12025550144')
        extensions.create({'number': '0012025550144'})
        self.assertFalse(mobile('0012025550144'))
        self.assertEqual(dial('0012025550144'), '0012025550144')
        extensions.create({'number': '120255501[0-9]{2}'})
        self.assertFalse(mobile('12025550144'))
        self.assertEqual(dial('12025550144'), '12025550144')
        self.assertEqual(self.directory.telnyx_normal_number('12025550144', 'GB'), '12025550144')
        extensions.create({'number': '1202555014[0-9]'})
        with self.assertRaises(ValidationError):
            dial('12025550144')
        self.assertEqual(self.directory.telnyx_normal_number('+12025550144'), '+12025550144')

    def test_same_digits_are_separate_internal_and_external_destinations(self):
        digits = '12025550144'
        self.peer.telnyx_exten.number = digits
        external = self.env['res.partner'].create({'name': 'Outside', 'phone': '+' + digits})
        self.assertEqual(self.directory.telnyx_caller(digits)['employee']['id'], self.peer.id)
        self.assertEqual(self.directory.telnyx_caller('+' + digits)['partner']['id'], external.id)
        inside = self.directory.telnyx_log_call(digits, 'outgoing', 'completed', 5, 'Internal')
        outside = self.directory.telnyx_log_call('+' + digits, 'outgoing', 'completed', 5, 'External')
        self.assertFalse(self.env['connect.call'].browse(inside).partner)
        self.assertEqual(self.env['connect.call'].browse(outside).partner, external)
        card = self.directory.telnyx_number_card(digits)
        self.assertFalse(card['partner'])
        self.assertFalse(card['create'])
        self.assertEqual([r['id'] for r in card['recent']], [inside])
        card = self.directory.telnyx_number_card('+' + digits)
        self.assertEqual(card['partner']['id'], external.id)
        self.assertEqual([r['id'] for r in card['recent']], [outside])

    def test_directory_follows_pattern_and_full_length_routes(self):
        self.peer.telnyx_exten.number = '829[0-9]'
        extensions = self.env['connect.telnyx.exten']
        extensions.create({'number': '8' * 18})
        short, long = self.env['res.partner'].create([
            {'name': 'Directory desk A', 'phone': '8296'},
            {'name': 'Directory desk B', 'phone': '8' * 18}])

        def matches(query):
            return {r['id']: r['phone_sanitized'] for r in self.directory.telnyx_directory(query)['partners']}

        for partner in (short, long):
            for query in ('Directory desk', partner.phone):
                self.assertEqual(matches(query).get(partner.id), partner.phone)
        extensions.create({'number': '829[56]'})
        self.assertNotIn(short.id, matches('Directory desk'))

    def test_internal_webhook_does_not_promote_global_contact_match(self):
        self.peer.telnyx_exten.number = '12025550144'
        external = self.env['res.partner'].create({'name': 'Outside', 'phone': '+12025550144'})
        channels = self.env['connect.channel']
        for company_id in (False, self.env.company.id):
            root = channels.create({
                'sid': f'directory-{company_id}', 'technical_direction': 'inbound',
                'called': 'sip:12025550144@test-connect.sip.telnyx.com', 'caller_pbx_user': self.operator.id,
                'partner': external.id, 'telnyx_origin_company_id': company_id})
            self.env['connect.call']._telnyx_company_event(root)
            self.assertFalse(root.partner)

    def test_internal_contact_requires_a_visible_extension(self):
        office, invalid = self.env['res.partner'].create([
            {'name': 'Lab desk', 'phone': '8296'}, {'name': 'Lab desk unknown', 'phone': 'not dialable'}])
        for query in ('Lab desk', '8296', '5223375'):
            rows = {r['id']: r['phone_sanitized'] for r in self.directory.telnyx_directory(query)['partners']}
            self.assertEqual(rows.get(office.id), '8296')
            self.assertNotIn(invalid.id, rows)

    def test_projection_is_separate_from_private_user_configuration(self):
        self.assertFalse(self.directory.search([('id', '=', self.peer.id)]))
        result = self.directory.telnyx_directory('2264553')
        row = next(item for item in result['users'] if item['id'] == self.peer.id)
        self.assertEqual(row['exten_number'], '8296')
        self.assertEqual(set(row), {'id', 'user', 'name', 'status', 'status_label', 'exten_number'})
        self.env['connect.channel'].create({
            'sid': 'directory-live', 'status': 'in-progress', 'called_pbx_user': self.peer.id})
        self.assertEqual(self.directory.telnyx_directory('8296')['users'][0]['status'], 'busy')
        self.peer.telnyx_dnd_until = fields.Datetime.now() + timedelta(minutes=5)
        self.assertEqual(self.directory.telnyx_directory('8296')['users'][0]['status'], 'dnd')
        self.assertEqual(self.directory.telnyx_caller('8296')['employee']['name'], self.peer.name)

    def test_private_number_history_and_contact_rules(self):
        own, other, partial = self.env['connect.call'].create([
            {'caller_user': self.operator.user.id, 'called': self.number, 'direction': 'outgoing'},
            {'caller_user': self.peer.user.id, 'called': self.number, 'direction': 'outgoing'},
            {'caller_user': self.operator.user.id, 'called': self.number + '8', 'direction': 'outgoing'},
        ])
        result = self.directory.telnyx_number_card(self.number)
        self.assertEqual(result['partner']['id'], self.contact.id)
        # Odoo 20 lets employees email from a contact they can only read. SMS still needs edit access.
        self.assertTrue(result['mail'])
        self.assertFalse(result['sms'])
        # Other providers save the message without the employee's access to the contact.
        with patch.object(type(self.env['connect.settings']), '_get_message_provider', return_value='other'):
            self.assertTrue(self.directory.telnyx_number_card(self.number)['sms'])
        self._grant_group(self.operator.user, 'base.group_partner_manager')
        editable = self.directory.telnyx_number_card(self.number)
        self.assertTrue(editable['mail'] and editable['sms'])
        self.assertEqual([row['id'] for row in result['recent']], [own.id])
        self.env['ir.access'].create({'operation': 'crud',
            'name': 'Restrict one contact',
            'model_id': self.env['ir.model']._get_id('res.partner'),
            'domain': str([('id', '!=', self.contact.id)]),
        })
        self.assertFalse(self.directory.telnyx_number_card(self.number, self.contact.id)['partner'])
        self.assertFalse(self.directory.telnyx_caller(self.number))
        self.assertNotIn(self.contact.id, [row['id'] for row in self.directory.telnyx_directory('585279')['partners']])

    def test_digits_from_sip_and_ambiguous_contact(self):
        digits = self.number[1:]
        self.assertEqual(self.directory.telnyx_caller(digits)['partner']['id'], self.contact.id)
        self.env['res.partner'].create({
            'name': 'Second contact', 'phone': self.number, 'country_id': self.env.ref('base.pl').id})
        self.assertFalse(self.directory.telnyx_caller(digits))
        self.assertFalse(self.directory.telnyx_number_card(self.number)['documents'])
        self.assertEqual(self.directory.telnyx_number_card(digits, self.contact.id)['partner']['id'], self.contact.id)

    def test_sip_headers_do_not_identify_a_hidden_contact(self):
        call = self.env['connect.call'].create({'partner': self.contact.id, 'direction': 'incoming'})
        self.env['connect.channel'].create({'sid': 'directory-headers', 'call': call.id})
        request = {'CallSid': 'directory-headers', 'From': self.number}
        self.assertIn('X-Partner', self.operator._telnyx_client_uri(request, {}))
        self.env['ir.access'].create({'operation': 'crud',
            'name': 'Hidden caller', 'model_id': self.env['ir.model']._get_id('res.partner'),
            'domain': str([('id', '!=', self.contact.id)]),
        })
        uri = self.operator._telnyx_client_uri(request, {'CallerName': self.contact.name})
        self.assertNotIn('X-Partner', uri)
        self.assertNotIn('X-CallerName', uri)

    def test_nameless_address_shows_its_company_on_the_phone(self):
        address = self.env['res.partner'].create({
            'name': False, 'type': 'delivery', 'parent_id': self.contact.id})
        call = self.env['connect.call'].create({'partner': address.id, 'direction': 'incoming'})
        self.env['connect.channel'].create({'sid': 'directory-address', 'call': call.id})
        uri = self.operator._telnyx_client_uri({'CallSid': 'directory-address', 'From': self.number}, {})
        self.assertIn('X-CallerName=', uri)

    def test_inline_call_does_not_borrow_a_contact(self):
        call = self.env['connect.call'].create({'partner': self.contact.id, 'direction': 'incoming'})
        self.env['connect.channel'].create({'call': call.id})
        uri = self.operator._telnyx_client_uri({'Caller': '1001'}, {})
        self.assertNotIn('X-Partner', uri)
        self.assertNotIn('X-CallerName', uri)

    def test_customer_button_follows_contact_rights(self):
        self.assertNotIn('createContacts', self.directory.telnyx_phone_context())
        self._grant_group(self.operator.user, 'base.group_partner_manager')
        self.assertTrue(self.directory.telnyx_phone_context()['createContacts'])

    def _headers(self, uri):
        return parse_qs(uri.partition('?')[2])

    def test_web_phone_receives_the_extension_of_a_colleague(self):
        self.env['connect.telnyx.exten'].create({'number': '8297', 'dst': f'connect.user,{self.operator.id}'})
        colleague = self.operator._telnyx_credential_uri(self.operator.telnyx_client_username)
        headers = self._headers(self.peer._telnyx_client_uri({'Caller': colleague}, {}))
        self.assertEqual(headers['X-From'], ['8297'])
        self.assertEqual(headers['X-CallerName'], [self.operator.name])
        dial = ElementTree.fromstring(self.peer.telnyx_render({'Caller': colleague}, {})).find('Dial')
        self.assertEqual(dial.get('fromDisplayName'), 'Ext 8297')
        self.assertEqual(self._headers(dial.findtext('Sip'))['X-From'], ['8297'])
        # Click-to-call renders the route before its call exists.
        inline = self.env['connect.call']._telnyx_inline_route(self.peer.telnyx_exten, False, '8297')
        self.assertIn('X-From=8297', str(inline))
        # A later step of the same call reports the caller ID replaced by Telnyx.
        call = self.env['connect.call'].create({'caller': '8297', 'direction': 'internal'})
        self.env['connect.channel'].create({
            'sid': 'directory-api', 'call': call.id, 'caller_pbx_user': self.operator.id,
            'technical_direction': 'outbound-api'})
        later = self.peer._telnyx_client_uri({'CallSid': 'directory-api', 'From': '10000000000'}, {})
        self.assertEqual(self._headers(later)['X-From'], ['8297'])

    def test_public_caller_id_cannot_pose_as_a_colleague(self):
        self.env['connect.telnyx.exten'].create({'number': '8297', 'dst': f'connect.user,{self.operator.id}'})
        self.assertNotIn('X-From', self.peer._telnyx_client_uri({'From': '8297'}, {}))
        self.assertNotIn('X-From', self.peer._telnyx_client_uri({'From': 'sip:8297@example.test'}, {}))
        headers = self._headers(self.peer._telnyx_client_uri({'From': self.number}, {}))
        self.assertEqual(headers['X-From'], [self.number])

    def test_non_operator_and_blank_query(self):
        self.assertFalse(self.directory.telnyx_directory('*72*2688')['users'])
        self.assertFalse(self.directory.telnyx_directory('  ')['partners'])
        # Creating a PBX profile automatically grants Connect User.
        outside = new_test_user(self.env, login='directory_no_phone')
        with self.assertRaises(AccessError):
            self.env['connect.user'].with_user(outside).telnyx_directory('8296')

    def test_native_document_actions_recheck_rules_and_creation_rights(self):
        from unittest.mock import patch

        spec = {'model': 'res.partner', 'link': 'parent_id',
                'label': 'Contacts', 'sequence': 1}
        child = self.env['res.partner'].create({'name': 'Visible child', 'parent_id': self.contact.id})
        action = self.directory.telnyx_contact_action
        with patch.object(type(self.contact), '_connect_document_types', return_value={'children': spec}):
            row, = self.directory.telnyx_number_card(self.number)['documents']
            self.assertEqual(set(row), {'key', 'count', 'create', 'label'})
            self.assertEqual(row['count'], 1)
            self.assertFalse(row['create'])
            self.assertEqual(action(self.contact.id, 'children'), {'model': 'res.partner', 'id': child.id})
            with self.assertRaises(AccessError):
                action(self.contact.id, 'children', True)
            with self.assertRaises(AccessError):
                action(self.contact.id, 'connect.settings')
            self.env['res.partner'].create({'name': 'Second child', 'parent_id': self.contact.id})
            self.assertIn('domain', action(self.contact.id, 'children'))
            self.env['ir.access'].create({'operation': 'crud',
                'name': 'Withdraw document access', 'model_id': self.env['ir.model']._get_id('res.partner'),
                'domain': str([('parent_id', '!=', self.contact.id)]),
            })
            self.assertFalse(self.directory.telnyx_number_card(self.number)['documents'])
            with self.assertRaises(AccessError):
                action(self.contact.id, 'children')
            with self.assertRaises(AccessError):
                action(self.contact.id, None)
