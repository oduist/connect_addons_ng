"""Cross-check XML routing, click-to-call and callback transaction boundaries."""
import io
import wave
from types import SimpleNamespace
from unittest.mock import Mock, call, patch
from xml.etree import ElementTree as ET

from odoo import Command
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import new_test_user, tagged

from ..controllers.freeswitch_cdr import FreeSwitchCDRController
from ..controllers.freeswitch_recording import wav_duration
from ..controllers.freeswitch_xml import FreeSwitchXMLController
from ..models.call import Call
from .common import FsTestCommon


@tagged('post_install', '-at_install', 'connect_freeswitch')
class TestRoutingRegressions(FsTestCommon):

    def setUp(self):
        super().setUp()
        self.settings = self.env['connect.settings'].sudo()
        self.settings.set_param('freeswitch_domain', 'pbx.example')
        self.settings.set_param('freeswitch_webhook_token', 'x' * 32)
        self.env['ir.config_parameter'].sudo().set_param('web.base.url', 'https://odoo.example')
        self.extens = self.env['connect.freeswitch.exten']
        self.flows = self.env['connect.freeswitch.callflow']
        mock_api = patch.object(type(self.settings), 'freeswitch_api', return_value='+OK')
        self.api = mock_api.start()
        self.addCleanup(mock_api.stop)

    def test_numeric_suffix_login_round_trip(self):
        for login in ('support2@example.org', '4900@example.org', 'support@example.org'):
            user = self._create_connect_user(login)
            verto = user._get_verto_login()
            self.assertEqual(user._resolve_verto_login(verto), user.user)
            self.assertNotIn('@', verto)
            if login == 'support@example.org':
                self.assertEqual(verto, 'support%d' % user.user.id)
        self.assertFalse(user._resolve_verto_login('unrelated%d' % user.user.id))
        self.assertFalse(user._resolve_verto_login('12345678901234567890'))

    def test_unpark_calls_back_selected_verto_user(self):
        owner = new_test_user(
            self.env, login='fs_pickup', groups='base.group_user,connect.group_user')
        caller = self.env['connect.user'].create({
            'user': owner.id, 'webrtc_enabled': True, 'originate_ring': True,
        })
        slot = self.env['connect.freeswitch.parking.slot'].create({
            'name': 'Pickup', 'exten': '9849', 'parked_uuid': 'remote',
            'parked_caller_number': '+123', 'parked_caller_name': 'Bob,[]:_:sofia/gateway/x/1',
        })
        self.api.reset_mock()
        slot.with_user(owner).action_unpark()
        self.api.assert_called_once()
        command, args = self.api.call_args[0]
        self.assertEqual(command, 'originate')
        self.assertIn("origination_caller_id_name='Bob_sofia/gateway/x/1'", args)
        self.assertNotIn(':_:', args)
        self.assertIn("verto_h_auto_answer=true]user/%s@pbx.example" % caller._get_verto_login(), args)
        self.assertTrue(args.endswith("'&valet_park(default 9849)'"))
        self.assertFalse(slot.parked_uuid)

    def test_internal_click_to_call_uses_selected_handset_and_xml(self):
        owner = new_test_user(
            self.env, login='fs_click_owner', groups='base.group_user,connect.group_user')
        caller = self.env['connect.user'].with_context(no_clear_cache=True).create({
            'user': owner.id, 'originate_provider': 'freeswitch',
        })
        other = self._create_connect_user('fs_click_other')
        flow = self.flows.create({'name': 'Click menu'})
        for number, target in [('9851', other), ('9852', flow)]:
            self.extens.create({'number': number, 'model': target._name, 'res_id': target.id})
        selected, excluded = self.env['connect.freeswitch.endpoint'].create([
            {'name': name, 'connect_user_id': caller.id, 'auth_user': name, 'originate_ring': ring}
            for name, ring in [('fs_desk', True), ('fs_spare', False)]
        ])
        for number in ('9851', '9852'):
            self.settings.with_user(owner).originate_call(number)
            command, args = self.api.call_args[0]
            self.assertEqual(command, 'originate')
            self.assertIn('user/fs_ep+%d+@pbx.example' % selected.id, args)
            self.assertNotIn('user/fs_ep+%d+' % excluded.id, args)
            self.assertTrue(args.endswith(' %s XML default' % number))

    def test_did_and_ivr_handles_with_escaped_values(self):
        target = self.extens.create({'number': '9853'})
        flow = self.flows.create({
            'name': 'Menu', 'gather_input': True, 'record_calls': True,
            'prompt_message': 'Sales & "support" <press 1>',
            'choices': [Command.create({'choice_digits': '1', 'exten': target.id})],
        })
        did = self.env['connect.freeswitch.number'].create({
            'phone_number': '+15552229999', 'destination': 'callflow', 'callflow': flow.id,
        })
        partner = self.env['res.partner'].create({'name': 'Smith & "Sons"'})
        with patch.object(type(partner), 'get_partner_by_number', return_value=partner):
            xml = ET.fromstring(did.generate_dialplan({'Caller-Caller-ID-Number': '123'}))
        actions = [item.get('data') for item in xml.iter('action')]
        self.assertIn('effective_caller_id_name=' + partner.display_name, actions)
        self.assertIn('fs_callflow_%d XML default' % flow.id, actions)
        menu = ET.fromstring(flow.generate_dialplan({}))
        self.assertEqual(menu.find('condition').get('expression'), '^fs_callflow_%d$' % flow.id)
        self.assertIn(flow.prompt_message, menu.find(".//action[@application='speak']").get('data'))
        self.assertIsNotNone(menu.find(".//action[@application='record_session']"))
        self.assertIn('fs_callflow_%d XML default' % flow.id, flow._generate_ivr_invalid_dialplan())

    def test_queue_recording_and_voicemail(self):
        user = self._create_connect_user('fs_queue_vm', voicemail_prompt='Please leave a message.')
        queue = self.env['connect.fs_fifo'].create({
            'name': 'Support', 'record_calls': True, 'timeout_action': 'voicemail',
            'voicemail_user_id': user.id,
        })
        number = self.env['connect.freeswitch.number'].create({
            'phone_number': '+15552229998', 'destination': 'fs_fifo', 'fs_fifo_id': queue.id,
        })
        self.assertIn('fs_fifo_%d XML default' % queue.id, number.generate_dialplan({}))
        xml = ET.fromstring(queue.generate_dialplan({}))
        apps = [a.get('application') for a in xml.iter('action')]
        self.assertLess(apps.index('answer'), apps.index('record_session'))
        self.assertLess(apps.index('record_session'), apps.index('fifo'))
        self.assertLess(apps.index('fifo'), apps.index('record'))
        self.assertNotIn('voicemail', apps)
        self.assertIn('/webhook/voicemail/', xml.find(".//action[@application='record']").get('data'))
        self.assertNotIn('application="record_session"', queue.generate_dialplan({
            'variable_odoo_recording_state': 'on',
        }))

    def test_preserve_edits_but_refresh_factory_defaults(self):
        template = self.env.ref('connect_freeswitch.fs_template_directory_user')
        template.write({'content': '<first/>', 'default_content': '<first/>'})
        self.assertEqual(template.content, '<first/>')
        template.content = '<custom/>'
        template.write({'content': '<second/>', 'default_content': '<second/>'})
        self.assertEqual(template.content, '<custom/>')
        template.reset_to_default()
        self.assertEqual(template.content, '<second/>')

    def test_transferred_route_skips_archived_gateway(self):
        routes = self.env['connect.freeswitch.outgoing_route']
        routes.search([]).write({'active': False})
        for name, active in [('fs_old', False), ('fs_new', True)]:
            gateway = self.env['connect.freeswitch.gateway'].create({
                'name': name, 'proxy': 'sip.example', 'active': active,
            })
            route = routes.create({'name': name, 'gateway': gateway.id, 'pattern': '^09'})
        xml = routes.generate_dialplan({
            'Caller-Destination-Number': '123', 'Hunt-Destination-Number': '09876',
        })
        self.assertIn('sofia/gateway/fs_new/09876', xml)
        with self.assertRaises(ValidationError):
            route.write({'pattern': '['})

    def test_cdr_failure_rolls_back_before_unlock(self):
        cr = Mock()
        model = SimpleNamespace(env=SimpleNamespace(cr=cr, invalidate_all=Mock()))
        with self.assertRaisesRegex(RuntimeError, 'failed'):
            with Call._freeswitch_event_locks(model, 'leg', 'chain'):
                raise RuntimeError('failed')
        self.assertEqual(cr.method_calls[-3:], [
            call.rollback(),
            call.execute('SELECT pg_advisory_unlock(%s, hashtext(%s))', (2, 'leg')),
            call.execute('SELECT pg_advisory_unlock(%s, hashtext(%s))', (1, 'chain')),
        ])

    def test_internal_dispatch_is_private_to_rpc(self):
        for model, names in [
            ('connect.freeswitch.exten', ['generate_dialplan']),
            ('connect.freeswitch.template', ['render']),
            ('connect.call', ['on_freeswitch_cdr']),
            ('connect.freeswitch.parking.slot', ['on_parking_entered', 'on_parking_released']),
            ('connect.settings', ['get_recording_webhook_url', 'get_voicemail_webhook_url']),
        ]:
            for name in names:
                self.assertTrue(getattr(getattr(self.env[model], name), '_api_private', False), name)

    def test_contact_name_cannot_expand_in_dialplan(self):
        did = self.env['connect.freeswitch.number'].create({'phone_number': '+15552229997'})
        partner = self.env['res.partner'].create({'name': '${system(id)}'})
        with patch.object(type(partner), 'get_partner_by_number', return_value=partner):
            xml = did.generate_dialplan({'Caller-Caller-ID-Number': '123'})
        self.assertNotIn('${system', xml)

    def test_channel_identifier_cannot_add_api_arguments(self):
        slot = self.env['connect.freeswitch.parking.slot'].create({'name': 'Safe', 'exten': '9848'})
        with self.assertRaises(UserError):
            self.env['connect.call'].action_fs_park_by_uuid('leg system:id inline', slot.id)
        with self.assertRaises(UserError):
            self.env['connect.channel'].start_softphone_recording({
                'provider': 'freeswitch', 'call_id': 'leg system:id inline'})
        self.api.assert_not_called()

    def test_parking_claims_slot_before_transfer(self):
        slot = self.env['connect.freeswitch.parking.slot'].create({'name': 'Claim', 'exten': '9847'})
        claimed = []

        def fake_api(command, args=''):
            if command == 'uuid_transfer':
                self.env.cr.execute(
                    'SELECT parked_uuid FROM connect_freeswitch_parking_slot WHERE id = %s', (slot.id,))
                claimed.append(self.env.cr.fetchone()[0])
                return '+OK'
            return '_undef_'

        self.api.side_effect = fake_api
        slot.action_park_channel_uuid('live-leg')
        self.assertEqual(claimed, ['live-leg'])

    def test_parking_webhook_encodes_caller(self):
        self.env['connect.freeswitch.parking.slot'].create({'name': 'Hook', 'exten': '9846'})
        controller = FreeSwitchXMLController()
        with patch('odoo.addons.connect_freeswitch.controllers.freeswitch_xml.request',
                   SimpleNamespace(env=self.env)):
            xml = controller._route_internal('9846', {
                'Caller-Caller-ID-Number': '+123',
                'Caller-Caller-ID-Name': "John ${system(id)}'",
            })
        url = ET.fromstring('<x>%s</x>' % xml).find(".//action[@application='curl']").get('data')
        self.assertIn('caller_number=%2B123&caller_name=John%20%24%7Bsystem%28id%29%7D%27 ', url)
        self.assertEqual(url.count(' '), 1)
        self.assertNotIn('${caller_id_name}', xml)

    def test_parking_slot_with_feature_code(self):
        self.env['connect.freeswitch.parking.slot'].create({'name': 'Star', 'exten': '*9847#'})
        with patch('odoo.addons.connect_freeswitch.controllers.freeswitch_xml.request',
                   SimpleNamespace(env=self.env)):
            xml = ET.fromstring('<x>%s</x>' % FreeSwitchXMLController()._route_internal('*9847#', {}))
        slot = xml.find("extension[@name='connect_valet_parking_*9847#']")
        self.assertRegex('*9847#', slot.find('condition').get('expression'))
        self.assertIn('slot=%2A9847%23&', slot.find(".//action[@application='curl']").get('data'))

    def test_queue_timeout_continues_in_the_dialplan(self):
        # mod_fifo transfers to "service" when the orbit extension is empty.
        queue = self.env['connect.fs_fifo'].create({'name': 'Orbit', 'max_wait_time': 45})
        self.assertIn('data="fifo_orbit_exten=_continue_:45"', queue.generate_dialplan({}))

    def test_did_caller_lookup_has_a_company(self):
        # The XML route has no user, so national numbers had no country.
        did = self.env['connect.freeswitch.number'].create({'phone_number': '+15552229997'})
        partners = self.env['res.partner']
        with patch.object(type(partners), 'get_partner_by_number', autospec=True,
                          return_value=partners) as lookup:
            did.generate_dialplan({'Caller-Caller-ID-Number': '0791234567'})
        env = lookup.call_args.args[0].env
        self.assertEqual((env.user, env.su), (self.env.ref('connect.user_connect_webhook'), True))
        self.assertTrue(env.company)

    def test_click_to_call_reaches_extension_pattern(self):
        caller = self._create_connect_user('fs_pattern_caller')
        self.env['connect.freeswitch.endpoint'].create({
            'name': 'Desk', 'connect_user_id': caller.id, 'auth_user': 'fs_pattern_desk'})
        self.extens.create({'number': '98[45]8'})
        self.env['connect.call'].with_user(caller.user).originate_call('98.48')
        command, args = self.api.call_args.args
        self.assertEqual(command, 'originate')
        self.assertTrue(args.endswith(' 9848 XML default'))
        with self.assertRaises(UserError):
            self.env['connect.call'].with_user(caller.user).originate_call('9848/9858')

    def test_click_to_call_quotes_headers_and_cleans_names(self):
        caller = self._create_connect_user('fs_quoted')
        self.env['connect.freeswitch.endpoint'].create({
            'name': 'Desk', 'connect_user_id': caller.id, 'auth_user': 'fs_quoted_desk',
            'auto_answer_header': 'Alert-Info: Info=Auto Answer',
        })
        legs, _devices = self.env['connect.call']._fs_callback_legs(
            caller, 'pbx.example', "O'Neil} ${x}", '123')
        self.assertIn("sip_h_Alert-Info='Info=Auto Answer'", legs)
        self.assertIn("origination_caller_id_name='ONeil x'", legs)

    def test_extension_numbers_with_metacharacters(self):
        star, pattern = [self._create_connect_user(login) for login in ('fs_star', 'fs_pattern')]
        for number, user in [('*985', star), ('98[45]9', pattern)]:
            self.extens.create({'number': number, 'model': 'connect.user', 'res_id': user.id})
        xml = ET.fromstring(star.freeswitch_exten.generate_dialplan({}))
        self.assertEqual(xml.find('condition').get('expression'), r'^\*985$')
        self.assertEqual(
            xml.find(".//action[@application='bridge']").get('data'), 'user/*985@pbx.example')
        xml = ET.fromstring(pattern.freeswitch_exten.generate_dialplan({
            'Caller-Destination-Number': '9849'}))
        self.assertEqual(xml.find('condition').get('expression'), '^9849$')
        with self.assertRaises(ValidationError):
            star.freeswitch_exten.copy()

    def test_user_recording_after_answer_and_before_voicemail(self):
        user = self._create_connect_user(
            'fs_rec_now', record_calls=True, voicemail_enabled=True, voicemail_prompt='Hi')
        line = self.extens.create({'number': '9845', 'model': 'connect.user', 'res_id': user.id})
        xml = line.generate_dialplan({'Answer-State': 'ringing'})
        self.assertIn('execute_on_answer=record_session', xml)
        self.assertNotIn('application="record_session"', xml)
        self.assertLess(xml.index('application="unset"'), xml.index('application="answer"'))
        self.assertNotIn('stop_record_session', xml)
        xml = line.generate_dialplan({'Answer-State': 'answered'})
        self.assertLess(xml.index('application="record_session"'), xml.index('application="bridge"'))
        self.assertLess(xml.index('application="stop_record_session"'), xml.index('application="record"'))
        self.assertNotIn('application="record_session"', line.generate_dialplan({
            'Answer-State': 'answered', 'variable_odoo_recording_state': 'on'}))

    def test_multi_digit_invalid_binding_has_no_comma(self):
        target = self.extens.create({'number': '9844'})
        flow = self.flows.create({
            'name': 'Long menu', 'gather_input': True, 'gather_digits': 2,
            'choices': [Command.create({'choice_digits': '10', 'exten': target.id})],
        })
        self.assertIn('~^[23456789*#][23456789*#]?$,exec:', flow.generate_dialplan({}))
        # A long choice stays dialable when the digit count was left at one.
        flow.gather_digits = 1
        xml = flow.generate_dialplan({})
        self.assertIn('bind_digit_digit_timeout=1500', xml)
        # A parser left by an earlier menu would keep that menu's timeout.
        self.assertLess(xml.index('data="all"'), xml.index('bind_digit_action'))
        with self.assertRaises(ValidationError):
            flow.choices.choice_digits = '1,2'

    def test_queue_rings_only_the_selected_handset(self):
        owner = self._create_connect_user('fs_queue_owner')
        endpoint = self.env['connect.freeswitch.endpoint'].create({
            'name': 'Queue desk', 'connect_user_id': owner.id, 'auth_user': 'fs_queue_desk'})
        self.assertEqual(
            self.env['connect.fs_fifo']._member_dial_string('pbx.example', endpoint=endpoint),
            'user/fs_ep+%d+@pbx.example' % endpoint.id)
        self.assertFalse(endpoint.copy().auth_user)
        with self.assertRaises(ValidationError):
            endpoint.copy({'auth_user': endpoint.auth_user})

    def test_bulk_webrtc_enable_issues_one_password_per_user(self):
        first, second = [self._create_connect_user(login) for login in ('fs_rtc_1', 'fs_rtc_2')]
        first.webrtc_password = 'keep-me'
        third = self._create_connect_user('fs_rtc_3')
        (first | second | third).write({'webrtc_enabled': True})
        self.assertEqual(first.webrtc_password, 'keep-me')
        self.assertTrue(second.webrtc_password)
        self.assertNotEqual(second.webrtc_password, third.webrtc_password)

    def test_user_can_tune_but_not_redirect_own_endpoint(self):
        login = new_test_user(
            self.env, login='fs_ep_owner', groups='base.group_user,connect.group_user')
        owner = self.env['connect.user'].create({'user': login.id})
        colleague = self._create_connect_user('fs_ep_colleague')
        endpoint, foreign = self.env['connect.freeswitch.endpoint'].create([
            {'name': 'Mine', 'connect_user_id': owner.id, 'auth_user': 'fs_ep_mine'},
            {'name': 'Theirs', 'connect_user_id': colleague.id, 'auth_user': 'fs_ep_theirs'},
        ])
        mine = endpoint.with_user(login)
        mine.write({'name': 'Desk', 'originate_ring': False, 'auto_answer_header': 'Answer-Mode: Auto'})
        self.assertEqual(endpoint.name, 'Desk')
        for vals in ({'connect_user_id': colleague.id}, {'auth_user': '101'}, {'active': False},
                     {'auth_password': 'chosen'}, {'exten': False}):
            with self.assertRaises(AccessError):
                mine.write(vals)
        with self.assertRaises(AccessError):
            mine.create({'name': 'New', 'connect_user_id': owner.id})
        before = endpoint.auth_password
        mine.action_regenerate_auth_password()
        self.assertNotEqual(endpoint.auth_password, before)
        with self.assertRaises(AccessError):
            foreign.with_user(login).action_regenerate_auth_password()
        admin = new_test_user(
            self.env, login='fs_ep_admin', groups='base.group_user,connect.group_admin')
        endpoint.with_user(admin).write({'connect_user_id': colleague.id, 'auth_user': 'fs_ep_moved'})
        self.assertEqual(endpoint.connect_user_id, colleague)

    def test_sip_login_cannot_capture_an_extension(self):
        owner, colleague = [self._create_connect_user(login) for login in ('fs_cap_a', 'fs_cap_b')]
        self.extens.create({'number': '9843', 'model': 'connect.user', 'res_id': owner.id})
        Endpoint = self.env['connect.freeswitch.endpoint']
        own = Endpoint.create({'name': 'Own', 'connect_user_id': owner.id, 'auth_user': '9843'})
        with self.assertRaises(ValidationError):
            own.connect_user_id = colleague
        own.auth_user = 'fs_cap_own'
        with self.assertRaises(ValidationError):
            Endpoint.create({'name': 'Trap', 'connect_user_id': colleague.id, 'auth_user': '9843'})
        Endpoint.create({'name': 'Early', 'connect_user_id': owner.id, 'auth_user': '9842'})
        with self.assertRaises(ValidationError):
            self.extens.create({'number': '9842', 'model': 'connect.user', 'res_id': colleague.id})

    def test_directory_never_returns_an_empty_password(self):
        owner = self._create_connect_user('fs_no_secret')
        self.extens.create({'number': '9841', 'model': 'connect.user', 'res_id': owner.id})
        with patch('odoo.addons.connect_freeswitch.controllers.freeswitch_xml.request',
                   SimpleNamespace(env=self.env)), \
                patch.object(FreeSwitchXMLController, '_xml_response_str', side_effect=str):
            body = FreeSwitchXMLController()._get_user_xml(
                '9841', 'pbx.example', {'action': 'sip_auth'})
        xml = ET.fromstring(body)
        self.assertTrue(xml.find(".//param[@name='password']").get('value'))

    def test_disabled_web_phone_password_is_not_served(self):
        owner = self._create_connect_user('fs_web_off', webrtc_enabled=True)
        self.extens.create({'number': '9826', 'model': 'connect.user', 'res_id': owner.id})
        for enabled in (True, False):
            owner.webrtc_enabled = enabled
            with patch('odoo.addons.connect_freeswitch.controllers.freeswitch_xml.request',
                       SimpleNamespace(env=self.env)), \
                    patch.object(FreeSwitchXMLController, '_xml_response_str', side_effect=str):
                body = FreeSwitchXMLController()._get_user_xml(
                    '9826', 'pbx.example', {'action': 'sip_auth'})
            password = ET.fromstring(body).find(".//param[@name='password']").get('value')
            self.assertEqual(password == owner.webrtc_password, enabled)

    def test_dialed_number_cannot_expand_in_outgoing_route(self):
        routes = self.env['connect.freeswitch.outgoing_route']
        routes.search([]).write({'active': False})
        gateway = self.env['connect.freeswitch.gateway'].create({
            'name': 'fs_safe', 'proxy': 'sip.example'})
        routes.create({'name': 'Open', 'gateway': gateway.id, 'pattern': '^09'})
        self.assertIn('fs_safe/0912', routes.generate_dialplan({'Caller-Destination-Number': '0912'}))
        for number in ('0912${system(id)}', '0912,sofia/gateway/other/1',
                       '0912:_:sofia/gateway/other/1'):
            self.assertFalse(routes.generate_dialplan({'Caller-Destination-Number': number}))

    def test_user_name_cannot_expand_in_voicemail_prompt(self):
        user = self._create_connect_user(
            'fs_vm_name', voicemail_prompt='{{ user.name }} costs $5')
        user.user.name = '$${system(id)}'
        self.assertEqual(user._render_freeswitch_voicemail_prompt(), '{system(id)} costs $5')

    def test_menu_choice_clears_bindings_before_leaving(self):
        user = self._create_connect_user('fs_menu_user')
        person = self.extens.create({'number': '9839', 'model': 'connect.user', 'res_id': user.id})
        other = self.extens.create({'number': '9838'})
        flow = self.flows.create({
            'name': 'Leaving menu', 'gather_input': True, 'record_calls': True,
            'voicemail_enabled': True, 'voicemail_prompt': 'Leave a message',
            'choices': [Command.create({'choice_digits': digit, 'exten': exten.id})
                        for digit, exten in (('1', person), ('*', other))],
        })
        menu = flow.generate_dialplan({})
        self.assertNotIn('exec:transfer', menu)
        self.assertLess(menu.index('application="stop_record_session"'), menu.index('application="record"'))
        for digit, leaving in (('1', 'bridge'), ('*', 'transfer')):
            self.assertIn('exec:execute_extension,cf_call_%d_%s XML' % (flow.id, digit), menu)
            xml = ET.fromstring(flow._generate_ivr_choice_dialplan(digit))
            apps = [action.get('application') for action in xml.iter('action')]
            self.assertLess(apps.index('clear_digit_action'), apps.index(leaving))

    def _cdr(self, **variables):
        return FreeSwitchCDRController()._parse_cdr_xml(
            '<cdr><channel_data><direction>outbound</direction></channel_data><variables>%s</variables>'
            '<callflow><caller_profile><caller_id_number>+15550001</caller_id_number>'
            '<destination_number>desk</destination_number></caller_profile></callflow></cdr>'
            % ''.join('<%s>%s</%s>' % (key, value, key) for key, value in variables.items()))

    def test_unanswered_click_to_call_keeps_its_user(self):
        self.assertEqual(self._cdr(uuid='a', odoo_caller_pbx_user_id='7')['caller_pbx_user_id'], 7)

    def test_queue_member_leg_joins_the_caller(self):
        agent = self._create_connect_user('fs_queue_agent')
        data = self._cdr(uuid='fs-agent', fifo_bridge_uuid='fs-caller', billsec='20',
                         odoo_connect_user_id=agent.id, effective_caller_id_number='9837')
        self.assertEqual((data['other_leg_uuid'], data['caller']), ('fs-caller', '+15550001'))
        self.assertEqual(data['called_pbx_user_id'], agent.id)
        calls = self.env['connect.call'].sudo()
        # autospec: a plain Mock has a truthy _ondelete and unlink() would call it.
        with patch.object(type(calls), 'register_call', autospec=True) as register:
            calls._process_cdr_locked(data)
            register.assert_not_called()
            call_id = calls._process_cdr_locked({
                'uuid': 'fs-caller', 'caller': '+15550001', 'called': '9836',
                'direction': 'inbound', 'hangup_cause': 'NORMAL_CLEARING', 'duration': 30})
            register.assert_called_once()
        call = calls.browse(call_id)
        self.assertEqual(sorted(call.channels.mapped('sid')), ['fs-agent', 'fs-caller'])
        self.assertEqual(call.answered_pbx_user, agent)
        self.assertEqual(call.called_users, agent.user)
        self.assertEqual((call.called, call.direction), ('9836', 'incoming'))

    def test_late_child_leg_does_not_register_the_call_again(self):
        calls = self.env['connect.call'].sudo()
        cdr = {'caller': '+15550003', 'called': '9834', 'duration': 5,
               'hangup_cause': 'NORMAL_CLEARING'}
        # Core registration ends in the post, so the FreeSWITCH guard stays active.
        with patch.object(type(calls), '_get_registration_records', autospec=True,
                          side_effect=lambda call: call.browse()) as records:
            call_id = calls._process_cdr_locked(dict(cdr, uuid='fs-first'))
            posted = records.call_count
            self.assertTrue(posted)
            self.assertEqual(call_id, calls._process_cdr_locked(
                dict(cdr, uuid='fs-second', other_leg_uuid='fs-first')))
            self.assertEqual(records.call_count, posted)

    def test_voicemail_stops_an_inherited_recording(self):
        user = self._create_connect_user(
            'fs_vm_inherit', voicemail_enabled=True, voicemail_prompt='Hi')
        line = self.extens.create({'number': '9833', 'model': 'connect.user', 'res_id': user.id})
        menu_choice = Command.create({'choice_digits': '1', 'exten': line.id})
        flow = {'voicemail_enabled': True, 'voicemail_prompt': 'Hi'}
        targets = [
            line,
            self.env['connect.fs_fifo'].create({
                'name': 'Inherit', 'timeout_action': 'voicemail', 'voicemail_user_id': user.id}),
            self.flows.create(dict(flow, name='Box')),
            self.flows.create(dict(flow, name='Group', ring_users=[Command.set(user.ids)])),
            self.flows.create(dict(flow, name='Menu', gather_input=True, choices=[menu_choice])),
        ]
        for target in targets:
            with self.subTest(target=target):
                self.assertNotIn('stop_record_session', target.generate_dialplan({}))
                xml = target.generate_dialplan({
                    'Answer-State': 'answered', 'variable_odoo_recording_state': 'on'})
                self.assertLess(xml.index('application="stop_record_session"'),
                                xml.index('application="record"'))

    def test_duplicates_do_not_share_an_extension(self):
        for number, record in (
                ('9832', self.flows.create({'name': 'Copied flow'})),
                ('9831', self.env['connect.fs_fifo'].create({'name': 'Copied queue'})),
                ('9830', self.env['connect.freeswitch.endpoint'].create({'name': 'Copied desk'}))):
            self.extens.create({'number': number, 'model': record._name, 'res_id': record.id})
            self.assertEqual(record.exten_number, number)
            duplicate = record.copy()
            self.assertFalse(duplicate.exten)
            self.assertFalse(duplicate.exten_number)

    def test_extension_pattern_must_match_the_whole_number(self):
        line = self.extens.create({'number': '9829|9828'})
        self.assertEqual(line._dialed_number({'Caller-Destination-Number': '9828'}), '9828')
        self.assertEqual(line._dialed_number({'Caller-Destination-Number': '98291'}), line.number)
        with patch('odoo.addons.connect_freeswitch.controllers.freeswitch_xml.request',
                   SimpleNamespace(env=self.env)):
            xml = FreeSwitchXMLController()._route_internal('98291', {})
        self.assertNotIn('ext_', xml)

    def test_voicemail_prompt_is_confined_to_fields(self):
        user = self._create_connect_user('fs_vm_sandbox')
        for prompt in ('{{ user.env }}{{ user.write({"record_calls": False}) }}', '{{ user.name',
                       '{{ user.name + 1 }}'):
            user.voicemail_prompt = prompt
            with self.assertLogs('odoo.addons.connect_freeswitch.models.fs_user', 'ERROR'):
                self.assertEqual(user._render_freeswitch_voicemail_prompt(), '')
        self.assertTrue(user.record_calls)

    def test_losing_callback_leg_is_not_logged(self):
        calls = self.env['connect.call']
        with patch.object(type(calls), '_freeswitch_event_locks', autospec=True) as locks:
            self.assertFalse(calls.on_freeswitch_cdr({
                'uuid': 'fs-loser', 'hangup_cause': 'LOSE_RACE', 'other_leg_uuid': None}))
            locks.assert_not_called()

    def test_inbound_call_sent_outside_stays_inbound(self):
        variables = {'uuid': 'a', 'odoo_call_direction': 'outgoing',
                     'effective_caller_id_number': '%2B15559999'}
        data = self._cdr(odoo_number_id='5', **variables)
        self.assertEqual((data['odoo_call_direction'], data['caller']), ('inbound', '+15550001'))
        data = self._cdr(**variables)
        self.assertEqual((data['odoo_call_direction'], data['caller']), ('outgoing', '+15559999'))

    def test_recording_duration_is_the_audio_length(self):
        audio = io.BytesIO()
        with wave.open(audio, 'wb') as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(8000)
            wav.writeframes(bytes(2 * 8000 * 7))
        self.assertEqual(wav_duration(audio.getvalue()), 7)
        self.assertEqual(wav_duration(b'RIFFxxxx'), 0)
        short = io.BytesIO()
        with wave.open(short, 'wb') as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(8000)
            wav.writeframes(bytes(2 * 2000))
        self.assertEqual(wav_duration(short.getvalue()), 1)
        recordings = self.env['connect.recording'].sudo().create([
            {'sid': 'fs-len__1', 'call_sid': 'fs-len', 'source': 'freeswitch', 'duration': 7},
            {'sid': 'fs-len', 'call_sid': 'fs-len', 'source': 'freeswitch'}])
        self.env['connect.call'].sudo()._process_cdr_locked({
            'uuid': 'fs-len', 'caller': '+15550004', 'called': '9833', 'duration': 60,
            'hangup_cause': 'NORMAL_CLEARING'})
        self.assertEqual(recordings.mapped('duration'), [7, 60])

    def test_queue_stops_the_ring_group_recording_before_voicemail(self):
        user = self._create_connect_user('fs_hook')
        self.extens.create({'number': '9827', 'model': 'connect.user', 'res_id': user.id})
        queue = self.env['connect.fs_fifo'].create({
            'name': 'Hook queue', 'timeout_action': 'voicemail', 'voicemail_user_id': user.id})
        group = self.flows.create({
            'name': 'Hook group', 'record_calls': True, 'fs_fifo_id': queue.id,
            'ring_users': [Command.set(user.ids)]})
        self.assertIn('odoo_recording_path=', group.generate_dialplan({}))
        hook = {'variable_execute_on_answer': 'record_session https://odoo.example/a.wav'}
        self.assertIn('stop_record_session', queue.generate_dialplan(hook))
        self.assertNotIn('stop_record_session', queue.generate_dialplan(
            dict(hook, variable_odoo_recording_state='off')))

    def test_cdr_status_and_deleted_user(self):
        calls = self.env['connect.call'].sudo()
        for sid, duration, status in (('fs-timer', 40, 'completed'), ('fs-late', 0, 'no-answer')):
            call_id = calls._process_cdr_locked({
                'uuid': sid, 'caller': '+15550002', 'called': '9835', 'duration': duration,
                'hangup_cause': 'RECOVERY_ON_TIMER_EXPIRE', 'caller_pbx_user_id': 2147483000})
            self.assertEqual(calls.browse(call_id).status, status)

    def test_template_changes_are_rendered_at_once(self):
        templates = self.env['connect.freeswitch.template']
        template = templates.create({
            'name': 'Cache', 'key': 'test_cache', 'section': 'dialplan',
            'content': 'old {{ value }}', 'default_content': 'default {{ value }}'})
        self.assertEqual(templates.render('test_cache', {'value': 1}), 'old 1')
        template.content = 'new {{ value }}'
        self.assertEqual(templates.render('test_cache', {'value': 1}), 'new 1')
        template.reset_to_default()
        self.assertEqual(templates.render('test_cache', {'value': 1}), 'default 1')
        # A module update supplies both fields.
        template.write({'content': 'shipped', 'default_content': 'shipped'})
        self.assertEqual(templates.render('test_cache', {}), 'shipped')
        template.unlink()
        with self.assertRaises(ValueError):
            templates.render('test_cache', {})

    def test_call_starts_when_the_leg_was_created(self):
        data = self._cdr(uuid='fs-start', start_epoch='1700000000', billsec='60')
        calls = self.env['connect.call'].sudo()
        call = calls.browse(calls._process_cdr_locked(data))
        self.assertEqual(str(call.started_at), '2023-11-14 22:13:20')

    def test_internal_handle_is_not_logged_as_the_dialed_number(self):
        profile = '<callflow><caller_profile><destination_number>%s</destination_number></caller_profile></callflow>'
        data = FreeSwitchCDRController()._parse_cdr_xml(
            '<cdr><variables><uuid>a</uuid></variables>%s%s</cdr>' % (profile % 'fs_fifo_3', profile % '9825'))
        self.assertEqual(data['called'], '9825')

    def test_archived_owner_closes_the_handset(self):
        owner = self._create_connect_user('fs_archived')
        endpoint = self.env['connect.freeswitch.endpoint'].create({
            'name': 'Old desk', 'connect_user_id': owner.id, 'auth_user': 'fs_archived_desk'})
        for active in (True, False):
            owner.active = active
            for login, params in (('fs_archived_desk', {'action': 'sip_auth'}),
                                  ('fs_ep+%d+' % endpoint.id, {})):
                with patch('odoo.addons.connect_freeswitch.controllers.freeswitch_xml.request',
                           SimpleNamespace(env=self.env)), \
                        patch.object(FreeSwitchXMLController, '_xml_response_str', side_effect=str):
                    body = FreeSwitchXMLController()._get_user_xml(login, 'pbx.example', params)
                self.assertEqual(endpoint.auth_password in body, active)

    def test_acl_entries_always_have_a_prefix_length(self):
        gateways = self.env['connect.freeswitch.gateway']
        gateways.create({'name': 'fs_acl', 'proxy': 'sip.example',
                         'inbound_ips': '192.0.2.7\n198.51.100.9/24\n2001:db8::1'})
        self.assertEqual(
            [entry['ip'] for entry in gateways._get_all_acl_ips() if entry['gateway'] == 'fs_acl'],
            ['192.0.2.7/32', '198.51.100.0/24', '2001:db8::1/128'])

    def test_parking_an_outgoing_call_shows_the_called_number(self):
        slot = self.env['connect.freeswitch.parking.slot'].create({'name': 'Out', 'exten': '9822'})
        values = {'bridge_uuid': 'trunk-leg', 'caller_id_number': '+15551110000',
                  'sip_gateway_name': 'provider', 'destination_number': '+15552220000'}
        self.api.side_effect = lambda command, args='': (
            values.get(args.split()[1], '_undef_') if command == 'uuid_getvar' else '+OK')
        slot.action_park_channel_uuid('own-leg')
        self.assertEqual((slot.parked_uuid, slot.parked_caller_number), ('trunk-leg', '+15552220000'))

    def test_parking_a_colleague_shows_their_name(self):
        colleague = self._create_connect_user('fs_parked_colleague')
        self.extens.create({'number': '9821', 'model': 'connect.user', 'res_id': colleague.id})
        slot = self.env['connect.freeswitch.parking.slot'].create({'name': 'In', 'exten': '9820'})
        values = {'bridge_uuid': 'colleague-leg', 'caller_id_number': '9819',
                  'caller_id_name': 'Myself', 'odoo_connect_user_id': str(colleague.id)}
        self.api.side_effect = lambda command, args='': (
            values.get(args.split()[1], '_undef_') if command == 'uuid_getvar' else '+OK')
        slot.action_park_channel_uuid('own-leg')
        self.assertEqual((slot.parked_caller_number, slot.parked_caller_name),
                         ('9821', colleague.name))

    def test_release_clears_an_archived_slot(self):
        slot = self.env['connect.freeswitch.parking.slot'].create(
            {'name': 'Archived', 'exten': '9817', 'parked_uuid': 'parked', 'active': False})
        slot.on_parking_released('9817', 'parked')
        self.assertFalse(slot.is_occupied)

    def test_orphan_leg_keeps_the_dialed_number(self):
        calls = self.env['connect.call'].sudo()
        cdr = {'caller': '9813', 'duration': 5, 'hangup_cause': 'NORMAL_CLEARING',
               'odoo_call_direction': 'outgoing'}
        calls._process_cdr_locked(dict(cdr, uuid='fs-out', called='+15552220001'))
        calls._process_cdr_locked(dict(cdr, uuid='fs-third', called='9812', other_leg_uuid='fs-trunk'))
        call = calls.browse(calls._process_cdr_locked(
            dict(cdr, uuid='fs-trunk', called='0015552220001', other_leg_uuid='fs-out')))
        self.assertEqual(len(call.channels), 3)
        self.assertEqual(call.called, '+15552220001')

    def test_pasted_token_is_trimmed(self):
        self.settings.set_param('display_freeswitch_webhook_token', ' %s\n' % ('y' * 32))
        self.assertEqual(self.settings.get_param('freeswitch_webhook_token'), 'y' * 32)

    def test_ring_group_and_menu_dial_every_device(self):
        users = [self._create_connect_user('fs_multi_%d' % index, webrtc_enabled=True)
                 for index in range(2)]
        for user, number in zip(users, ('9821', '9820')):
            self.extens.create({'number': number, 'model': user._name, 'res_id': user.id})
        desk = self.env['connect.freeswitch.endpoint'].create({
            'name': 'Desk', 'connect_user_id': users[0].id, 'auth_user': 'fs_multi_desk'})
        expected = [
            '[presence_id=9821@pbx.example]user/fs_ep+%d+@pbx.example' % desk.id,
            '[presence_id=9821@pbx.example]user/%s@pbx.example' % users[0]._get_verto_login(),
            '[presence_id=9820@pbx.example]user/%s@pbx.example' % users[1]._get_verto_login(),
        ]
        ring_users = [Command.set([user.id for user in users])]
        group = self.flows.create({'name': 'Group', 'ring_users': ring_users})
        menu = self.flows.create({
            'name': 'Ring menu', 'gather_input': True, 'prompt_message': 'Press 1',
            'ring_users': ring_users,
            'choices': [Command.create({
                'choice_digits': '1', 'exten': self.extens.create({'number': '9819'}).id})],
        })
        for flow in (group, menu):
            bridge = ET.fromstring(flow.generate_dialplan({})).find(".//action[@application='bridge']")
            self.assertCountEqual(bridge.get('data').split(','), expected)

    def _directory(self, login, **params):
        with patch('odoo.addons.connect_freeswitch.controllers.freeswitch_xml.request',
                   SimpleNamespace(env=self.env)), \
                patch.object(FreeSwitchXMLController, '_xml_response_str', side_effect=str):
            return FreeSwitchXMLController()._get_user_xml(login, 'pbx.example', params)

    def test_verto_login_is_safe_in_a_dialstring(self):
        user = self._create_connect_user("o'bri en,|@example.org", webrtc_enabled=True)
        login = user._get_verto_login()
        self.assertEqual(login, 'obrien%d' % user.user.id)
        self.assertEqual(user._resolve_verto_login(login), user.user)

    def test_archived_odoo_user_loses_the_web_phone(self):
        user = self._create_connect_user('fs_left', webrtc_enabled=True)
        self.extens.create({'number': '9816', 'model': user._name, 'res_id': user.id})
        for active in (True, False):
            user.user.active = active
            for login in (user._get_verto_login(), '9816'):
                body = self._directory(login, action='sip_auth')
                self.assertEqual(user.webrtc_password in body, active)

    def test_handset_with_its_login_as_extension_rings_alone(self):
        owner = self._create_connect_user('fs_alone', webrtc_enabled=True)
        desk, spare = self.env['connect.freeswitch.endpoint'].create([
            {'name': name, 'connect_user_id': owner.id, 'auth_user': name}
            for name in ('9817', 'fs_alone_spare')])
        self.assertIn('fs_alone_spare', self._directory('9817'))
        self.extens.create({'number': '9817', 'model': desk._name, 'res_id': desk.id})
        body = self._directory('9817')
        self.assertIn('sofia_contact(*/9817@', body)
        self.assertNotIn(spare.auth_user, body)

    def test_pattern_with_separators_stays_one_target(self):
        user = self._create_connect_user('fs_alternatives', webrtc_enabled=True)
        line = self.extens.create({
            'number': '9814|9815', 'model': user._name, 'res_id': user.id})
        alias = 'fs_user+%d+' % user.id
        xml = ET.fromstring(line.generate_dialplan({'Caller-Destination-Number': '9815'}))
        self.assertEqual(
            xml.find(".//action[@application='bridge']").get('data'), 'user/%s@pbx.example' % alias)
        self.assertEqual(
            self.env['connect.fs_fifo']._member_dial_string('pbx.example', user=user),
            'user/%s@pbx.example' % alias)
        self.assertIn(user._get_verto_login(), self._directory(alias))
        self.assertNotIn(user.webrtc_password, self._directory(alias, action='sip_auth'))

    def test_user_name_cannot_expand_in_directory(self):
        user = self._create_connect_user('fs_dir_name', webrtc_enabled=True)
        desk = self.env['connect.freeswitch.endpoint'].create({
            'name': 'Desk', 'connect_user_id': user.id, 'auth_user': 'fs_dir_desk'})
        user.user.name = 'Bob $${webhook_token} $5'
        user.webrtc_password = 'secret'
        with patch('odoo.addons.connect_freeswitch.controllers.freeswitch_xml.request',
                   SimpleNamespace(env=self.env)), \
                patch.object(FreeSwitchXMLController, '_xml_response_str', side_effect=str):
            full = FreeSwitchXMLController()._get_full_directory('pbx.example')
        for body in (full, self._directory(user._get_verto_login()),
                     self._directory('fs_ep+%d+' % desk.id)):
            self.assertIn('Bob {webhook_token} $5', body)
            self.assertNotIn('$${', body)

    def test_running_recording_keeps_its_path(self):
        user = self._create_connect_user('fs_rec_path', record_calls=True)
        line = self.extens.create({'number': '9811', 'model': user._name, 'res_id': user.id})
        group = self.flows.create({
            'name': 'Path group', 'record_calls': True, 'ring_users': [Command.set(user.ids)]})
        for target in (line, group):
            self.assertIn('odoo_recording_path=', target.generate_dialplan({}))
            xml = target.generate_dialplan({
                'Answer-State': 'answered', 'variable_odoo_recording_state': 'on'})
            self.assertNotIn('odoo_recording_path=', xml)
            self.assertNotIn('execute_on_answer=', xml)

    def test_queue_only_flow_records_the_call(self):
        queue = self.env['connect.fs_fifo'].create({'name': 'Recorded queue'})
        flow = self.flows.create({
            'name': 'Queue entry', 'record_calls': True, 'fs_fifo_id': queue.id})
        for state, action in (('ringing', 'execute_on_answer=record_session'),
                              ('answered', 'application="record_session"')):
            xml = flow.generate_dialplan({'Answer-State': state})
            self.assertLess(xml.index(action), xml.index('fs_fifo_%d XML default' % queue.id))
            self.assertNotIn('application="bridge"', xml)
        flow.record_calls = False
        self.assertNotIn('record_session', flow.generate_dialplan({}))

    def test_sip_login_cannot_capture_a_web_phone(self):
        user = self._create_connect_user('fs_web_login', webrtc_enabled=True)
        with self.assertRaises(ValidationError):
            self.env['connect.freeswitch.endpoint'].create({
                'name': 'Trap', 'auth_user': user._get_verto_login()})

    def test_pasted_did_matches_the_trunk_format(self):
        numbers = self.env['connect.freeswitch.number']
        did = numbers.create({'phone_number': '+1 (555) 222-9990'})
        self.assertEqual(numbers._find_by_did('15552229990'), did)
        did.phone_number = '+1 555 222.9991'
        self.assertEqual(did.phone_number, '+15552229991')
        did.phone_number = 'main-office'
        self.assertEqual(did.phone_number, 'main-office')

    def test_web_phone_without_extension_hides_the_name_number(self):
        self.env['connect.freeswitch.outgoing_callerid'].search([]).write({'is_default': False})
        gateway = self.env['connect.freeswitch.gateway'].create({'name': 'fs_anon', 'proxy': 'sip.example'})
        routes = self.env['connect.freeswitch.outgoing_route']
        routes.create({'name': 'Anon', 'pattern': r'^\+998\d+$', 'gateway': gateway.id, 'priority': -1})
        user = self._create_connect_user('fs_anon_user', webrtc_enabled=True)
        params = {'Caller-Destination-Number': '+9981234', 'variable_odoo_connect_user_id': str(user.id)}
        self.assertIn('effective_caller_id_number=anonymous', routes.generate_dialplan(params))
        self.extens.create({'number': '9813', 'model': user._name, 'res_id': user.id})
        self.assertNotIn('effective_caller_id_number=', routes.generate_dialplan(params))

    def test_external_click_to_call_keeps_codecs_and_hides_the_name(self):
        gateway = self.env['connect.freeswitch.gateway'].create({'name': 'fs_c2c', 'proxy': 'sip.example'})
        self.env['connect.freeswitch.outgoing_route'].create({
            'name': 'C2C', 'pattern': r'^\+999\d+$', 'gateway': gateway.id, 'priority': -1})
        caller = self._create_connect_user('fs_c2c_user', webrtc_enabled=True)
        self.env['connect.freeswitch.outgoing_callerid'].create({
            'friendly_name': 'C2C', 'number': '+15550009', 'callerid_users': [Command.link(caller.id)]})
        self.env['connect.call'].with_user(caller.user).originate_call('+9991234')
        # No quotes: the originate API removes them before bridge parses the leg.
        self.assertTrue(self.api.call_args[0][1].endswith(
            ' &bridge([^^:origination_caller_id_name=_undef_:origination_caller_id_number=+15550009:'
            'absolute_codec_string=PCMU,PCMA]sofia/gateway/fs_c2c/+9991234)'))

    def test_pattern_extension_is_not_a_caller_id(self):
        self.env['connect.freeswitch.outgoing_callerid'].search([]).write({'is_default': False})
        user = self._create_connect_user('fs_pattern_cid', webrtc_enabled=True)
        desk = self.env['connect.freeswitch.endpoint'].create({
            'name': 'Desk', 'connect_user_id': user.id, 'auth_user': 'fs_pattern_cid_desk'})
        self.extens.create({'number': '97[45]9', 'model': user._name, 'res_id': user.id})

        def number(login):
            return ET.fromstring(self._directory(login)).find(
                ".//variable[@name='effective_caller_id_number']").get('value')

        handset = 'fs_ep+%d+' % desk.id
        self.assertEqual(number(handset), 'fs_pattern_cid_desk')
        self.assertEqual(number(user._get_verto_login()), user.name)
        # The handset's own extension reaches it, unlike its login.
        self.extens.create({'number': '9808', 'model': desk._name, 'res_id': desk.id})
        self.assertEqual(number(handset), '9808')
        gateway = self.env['connect.freeswitch.gateway'].create({'name': 'fs_pat', 'proxy': 'sip.example'})
        routes = self.env['connect.freeswitch.outgoing_route']
        routes.create({'name': 'Pat', 'pattern': r'^\+997\d+$', 'gateway': gateway.id, 'priority': -1})
        self.assertIn('effective_caller_id_number=anonymous', routes.generate_dialplan({
            'Caller-Destination-Number': '+9971234', 'variable_odoo_connect_user_id': str(user.id)}))

    def test_template_with_a_syntax_error_is_refused(self):
        template = self.env.ref('connect_freeswitch.fs_template_dialplan_system')
        for content in ('{% if x %}', '{{ x', '{{ x|no_such_filter }}'):
            with self.assertRaises(ValidationError):
                template.content = content
