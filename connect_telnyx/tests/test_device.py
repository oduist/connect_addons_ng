from datetime import timedelta
from time import monotonic
from unittest.mock import Mock, patch
from xml.etree import ElementTree

from odoo import fields
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import tagged

from ..models.texml_response import VoiceResponse
from .common import TelnyxTestCommon


@tagged('post_install', '-at_install')
class TestTelnyxDevice(TelnyxTestCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.first = cls._create_web_phone_user(
            'phone_first', telnyx_sip_enabled=True, telnyx_sip_username='primary',
            telnyx_sip_credential_sid='primary-id', telnyx_client_credential_sid='browser-id')
        cls.second = cls._create_web_phone_user('phone_second')
        cls.manager = cls._create_web_phone_user('phone_manager')
        for person in (cls.first, cls.second, cls.manager):
            cls._grant_group(person.user, 'connect.group_user')
        cls._grant_group(cls.manager.user, 'connect.group_admin')
        cls.settings = cls.env['connect.settings'].sudo()
        cls.settings.set_param('telnyx_device_limit', 3)
        cls.devices = cls.env['connect.telnyx.device'].with_user(cls.manager.user)
        cls.phone = cls.devices.create({'name': 'Personal phone', 'employee_id': cls.first.id})
        cls.other = cls.devices.create({'name': 'Second phone', 'employee_id': cls.second.id})

    def setUp(self):
        super().setUp()
        self.carrier = Mock()
        self.carrier.create.return_value.data = Mock(id='separate-id', sip_username='separate',
                                                     sip_password='test&<password>')
        self.startPatcher(patch.object(type(self.settings), '_telnyx_identity', return_value='account'))
        client = self.startPatcher(patch.object(type(self.settings), '_get_telnyx_client'))
        client.return_value.with_options.return_value.telephony_credentials = self.carrier

    def _activate(self, phone):
        phone.action_invite()
        self.assertTrue(phone.sudo()._claim(phone._signature()))
        profile = phone.sudo()._activate()
        self.assertTrue(profile)
        return profile

    def test_employee_button_can_filter_the_device_list(self):
        arch = self.devices.fields_view_get(view_type='search')['arch']
        self.assertTrue(ElementTree.fromstring(arch).findall(".//field[@name='employee_id']"))

    def test_user_list_keeps_the_voicemail_column_of_other_providers(self):
        view = self.env.ref('connect.view_connect_user_tree')
        arch = self.env['connect.user'].with_user(self.manager.user).fields_view_get(view.id, 'tree')['arch']
        column = ElementTree.fromstring(arch).find(".//field[@name='voicemail_enabled']")
        self.assertIsNotNone(column)
        self.assertEqual(column.get('optional'), 'hide')

    def test_ringing_steps_and_attempts_stay_with_their_employee(self):
        steps = self.env['connect.telnyx.user_callflow']
        attempts = self.env['connect.telnyx.user_callflow_call']
        call = self.env['connect.call'].create({'caller': '+12025550123', 'called': '101'})
        for person in (self.first, self.second):
            step = steps.search([('user', '=', person.id), ('callflow_type', '=', 'client')], limit=1)
            self.assertTrue(step)
            attempts |= attempts.create({
                'call': call.id, 'callflow': step.id, 'sip_phones': [person.telnyx_client_username]})
        own, other = attempts
        employee, manager = self.first.user, self.manager.user
        self.assertEqual(steps.with_user(employee).search([]).mapped('user').ids, self.first.ids)
        self.assertEqual(attempts.with_user(employee).search([('call', '=', call.id)]).ids, own.ids)
        with self.assertRaises(AccessError):
            other.with_user(employee).read(['sip_phones'])
        self.assertEqual(
            set(attempts.with_user(manager).search([('call', '=', call.id)]).ids), set(attempts.ids))

    def test_device_access_and_actions(self):
        personal = self.phone.with_user(self.first.user)
        self.assertEqual(personal.search([]), personal)
        self.assertEqual(personal.read(['state'])[0]['state'], 'draft')
        for action in (personal.action_invite, personal.action_revoke, personal.unlink,
                       lambda: personal.create({'name': 'x', 'employee_id': self.first.id}),
                       lambda: personal.write({'name': 'x'}),
                       lambda: personal.read(['qr_code', 'username', 'invitation', 'credential_sid']),
                       lambda: self.other.with_user(self.first.user).read(['state'])):
            with self.assertRaises(AccessError):
                action()
        self.assertFalse(self.carrier.create.called)

    def test_admin_cannot_fabricate_or_move_a_credential(self):
        with self.assertRaises(AccessError):
            self.phone.write({'credential_sid': 'primary-id'})
        with self.assertRaises(AccessError):
            self.devices.create({'name': 'x', 'employee_id': self.first.id, 'state': 'active'})
        created = self.devices.with_context(default_state='active', default_credential_sid='primary-id').create(
            {'name': 'x', 'employee_id': self.first.id})
        self.assertEqual(created.state, 'draft')
        self.assertFalse(created.credential_sid)
        created.unlink()
        self.phone.action_invite()
        with self.assertRaises(UserError):
            self.phone.write({'employee_id': self.second.id})
        with self.assertRaises(UserError):
            self.phone.unlink()
        with self.assertRaises(ValidationError):
            self.first.with_context(skip_telnyx_sync=True).write({'telnyx_domain': False})
        with self.assertRaises(ValidationError):
            self.domain.write({'sid': 'changed'})
        with self.assertRaises(ValidationError):
            self.first.write({'active': False})
        self.phone.action_revoke()
        self.assertFalse(self.carrier.delete.called)

    def test_other_company_is_private_even_for_manager(self):
        company = self.env['res.company'].create({'name': 'Other phone company'})
        remote = self.phone.sudo().create({
            'name': 'Other', 'company_id': company.id, 'employee_id': self.first.id})
        for actor in (self.first.user, self.manager.user):
            self.assertFalse(remote.with_user(actor).search([('id', '=', remote.id)]))
            with self.assertRaises(AccessError):
                remote.with_user(actor).action_invite()
        with self.assertRaises(UserError):
            remote.action_invite()

    def test_single_use_profile_no_server_password_and_independent_revocation(self):
        self.phone.action_invite()
        self.assertTrue(self.phone.qr_code.startswith('iVBOR'))
        self.assertTrue(self.phone._provision_url().startswith('https://odoo.example.test/telnyx/device/'))
        old = self.phone._signature()
        self.phone.action_invite()
        signature = self.phone._signature()
        self.assertNotEqual(signature, old)
        self.assertFalse(self.phone.sudo()._claim(old))
        self.assertFalse(self.carrier.create.called)
        self.assertTrue(self.phone.sudo()._claim(signature))
        self.assertFalse(self.phone.sudo()._claim(signature))
        xml = self.phone.sudo()._activate()
        self.assertFalse(self.phone.sudo()._activate())
        self.carrier.create.assert_called_once_with(connection_id=self.domain.sid, name=self.phone.reference)
        self.assertFalse(self.phone.qr_code or self.phone._provision_url())
        entries = {item.attrib['name']: item.text for item in ElementTree.fromstring(xml).iterfind('.//{*}entry')}
        self.assertEqual(entries['reg_identity'], 'sip:separate@sip.telnyx.com')
        self.assertEqual(entries['passwd'], 'test&<password>')
        self.assertIn('transport=tls', entries['reg_proxy'])
        self.assertNotIn('password', str(self.phone.read()))
        self.assertEqual(self.first._telnyx_usernames('sip'), ['primary', 'separate'])
        uri = 'sip:separate@sip.telnyx.com'
        self.assertEqual(self.first._get_user_by_telnyx_uri(uri), self.first)
        self.phone.action_revoke()
        self.carrier.delete.assert_called_once_with('separate-id')
        self.assertFalse(self.first._get_user_by_telnyx_uri(uri))
        self.assertEqual(self.first._telnyx_usernames('sip'), ['primary'])
        self.assertEqual(self.first.telnyx_sip_credential_sid, 'primary-id')
        self.assertEqual(self.first.telnyx_client_credential_sid, 'browser-id')
        self.assertFalse(self.phone.sudo()._claim(signature))

    def test_invalid_api_url_does_not_block_revoking_an_invitation(self):
        self.phone.action_invite()
        self.env['ir.config_parameter'].sudo().set_param('connect.api_url', 'http://odoo.example.test/')
        self.env['base'].invalidate_cache()
        self.assertFalse(self.phone.read(['qr_code'])[0]['qr_code'])
        self.phone.action_revoke()
        self.assertEqual(self.phone.state, 'revoked')

    def test_limit_expiry_and_neutralization(self):
        self.settings.set_param('telnyx_device_limit', 1)
        self.phone.action_invite()
        signature = self.phone._signature()
        third = self.devices.create({'name': 'Third', 'employee_id': self.first.id})
        with self.assertRaises(UserError):
            third.action_invite()
        self.phone._change(expires_at=fields.Datetime.now() - timedelta(seconds=1))
        self.assertFalse(self.phone._provision_url())
        self.assertFalse(self.phone.sudo()._claim(signature))
        third.action_invite()
        signature = third._signature()
        self.env['ir.config_parameter'].sudo().set_param('database.is_neutralized', '1')
        self.assertFalse(third.sudo()._claim(signature))
        with self.assertRaises(UserError):
            third.action_invite()
        self.assertFalse(self.carrier.create.called)

    def test_sip_only_additional_phone_and_multiple_routes(self):
        self._activate(self.other)
        self.assertFalse(self.second.telnyx_sip_enabled)
        self.assertEqual(self.second._telnyx_usernames('sip'), ['separate'])
        self.second.write({'telnyx_client_enabled': False})
        uris = self.env['connect.telnyx.callflow']._get_ring_uris(self.second, '123')
        self.assertEqual(uris, ['sip:separate@sip.telnyx.com'])
        self.assertEqual(self.second._telnyx_transfer_target(check_registration=False)['to'], uris[0])
        self.other.action_revoke()
        self.assertFalse(self.env['connect.telnyx.callflow']._get_ring_uris(self.second, '123'))
        self._activate(self.phone)
        response = VoiceResponse()
        self.first._telnyx_render_sip(response, {'From': '123'}, {})
        self.assertEqual(response.to_xml().count('<Sip '), 2)
        self.first.write({'telnyx_sip_enabled': False})
        self.assertEqual(self.first._telnyx_usernames('sip'), ['separate'])
        self.assertIn('sip:separate@sip.telnyx.com', self.env['connect.telnyx.callflow']._get_ring_uris(
            self.first, '123'))

    def test_one_online_phone_keeps_sip_reachable(self):
        self._activate(self.phone)
        self.first.telnyx_busy_action = 'hangup'
        flow = self.env['connect.telnyx.user_callflow'].search([
            ('user', '=', self.first.id), ('callflow_type', '=', 'sip')])
        def registered(name, **kwargs):
            return {'registered': name == 'separate'}

        selected = []
        with patch.object(type(self.first), '_telnyx_registration_status', side_effect=registered):
            self.assertFalse(flow._all_offline(monotonic() + 1))
            self.assertEqual(self.first._queue_device_status()['sip'], 'online')
            self.assertEqual(self.first._telnyx_transfer_target()['to'], 'sip:separate@sip.telnyx.com')
            self.assertEqual(self.env['connect.telnyx.callflow']._get_ring_uris(
                self.first, '123', check_registration=True, selected_flows=selected),
                ['sip:separate@sip.telnyx.com'])
            self.assertEqual(selected, [flow.id])

    def test_direct_dial_only_offers_reachable_sip_phones(self):
        self._activate(self.phone)
        self.first.write({'telnyx_client_enabled': False, 'telnyx_busy_action': 'hangup'})
        call = self.env['connect.call'].create({'caller': '+12025550129', 'status': 'in-progress'})
        self.env['connect.channel'].create({
            'call': call.id, 'status': 'in-progress', 'sid': 'direct-phone', 'caller': call.caller})
        with patch.object(type(self.first), '_telnyx_registration_status',
                          side_effect=lambda name, **kw: {'registered': name == 'separate'}):
            request = {'CallSid': 'direct-phone', 'From': call.caller}
            xml = str(self.first._telnyx_render(request))
            self.assertEqual(str(self.first._telnyx_render(request)), xml)
        self.assertEqual(xml.count('<Sip '), 1)
        self.assertIn('sip:separate@sip.telnyx.com', xml)

    def test_replay_after_revoking_the_only_reachable_phone_goes_to_voicemail(self):
        self._activate(self.phone)
        self.first.write({'telnyx_client_enabled': False, 'telnyx_unreachable_action': 'voicemail'})
        call = self.env['connect.call'].create({'caller': '+12025550129', 'status': 'in-progress'})
        self.env['connect.channel'].create({
            'call': call.id, 'status': 'in-progress', 'sid': 'revoke-phone', 'caller': call.caller})
        request = {'CallSid': 'revoke-phone', 'From': call.caller}
        with patch.object(type(self.first), '_telnyx_registration_status',
                          side_effect=lambda name, **kw: {'registered': name == 'separate'}):
            self.assertIn('sip:separate@', str(self.first._telnyx_render(request)))
            self.phone.action_revoke()
            replay = ElementTree.fromstring(str(self.first._telnyx_render(request)))
        self.assertIsNone(replay.find('Dial'))
        self.assertIsNotNone(replay.find('Record'))

    def test_inconclusive_registration_keeps_the_only_phone_available(self):
        user = self.second
        username = user.telnyx_client_username
        user.telnyx_unreachable_action = 'hangup'
        for result in ({}, {'registered': False, 'errors': ['unavailable']},
                       {'sip_registration_status': 'unregistered', 'error': 'unavailable'}):
            with self.subTest(result=result), patch.object(
                    type(user), '_telnyx_registration_status', return_value=result):
                self.assertFalse(user._telnyx_device_offline(username, monotonic() + 1))
                target = user._telnyx_transfer_target()
                self.assertEqual(target['registration'], 'unknown')
                self.assertEqual(target['to'], user._telnyx_credential_uri(username))
        with patch.object(type(user), '_telnyx_registration_status', return_value={'registered': False}):
            self.assertTrue(user._telnyx_device_offline(username, monotonic() + 1))
            self.assertFalse(user._telnyx_transfer_target())

    def test_queue_replays_only_the_online_phone_of_one_sip_flow(self):
        self._activate(self.phone)
        queue = self.env['connect.telnyx.queue'].create({
            'name': 'One reachable phone', 'direct_agents': [(4, self.first.id)]})
        call = self.env['connect.call'].create({'caller': '+12025550129', 'status': 'in-progress'})
        self.env['connect.channel'].create({
            'call': call.id, 'sid': 'paired-queue', 'status': 'in-progress', 'caller': call.caller})
        request = {'CallSid': 'paired-queue', 'From': call.caller}
        with patch.object(type(self.first), '_telnyx_registration_status',
                          side_effect=lambda name, **kw: {'registered': name == 'separate'}) as check:
            xml = str(queue._render(request))
            self.assertIn('sip:separate@', xml)
            self.assertNotIn('sip:primary@', xml)
            check.reset_mock()
            self.assertEqual(str(queue._render(request)), xml)
            check.assert_not_called()

    def _second_office(self):
        office = self.env['res.company'].create({'name': 'Second office for paired phones'})
        self.second.user.write({'company_ids': [(4, office.id)]})
        self._activate(self.other)
        self.second.write({'telnyx_client_enabled': False})
        return office

    def _office_phone(self, office):
        phone = self.devices.sudo().create({
            'name': 'Office phone', 'employee_id': self.second.id, 'company_id': office.id})
        self.carrier.create.return_value.data = Mock(id='office-id', sip_username='office', sip_password='test')
        self._activate(phone)
        return phone

    def test_scoped_calls_only_reach_the_company_phone(self):
        office = self._second_office()
        call = self.env['connect.call'].create({
            'routing_company_id': office.id, 'status': 'in-progress', 'direction': 'incoming',
            'caller': '+12025550129'})
        parent = self.env['connect.channel'].create({
            'call': call.id, 'sid': 'office-ring', 'status': 'in-progress', 'caller': call.caller})
        source = self.env['connect.channel'].create({
            'call': call.id, 'sid': 'office-agent', 'parent_channel': parent.id, 'called_pbx_user': self.first.id})
        queue = self.env['connect.telnyx.queue'].create({
            'name': 'Office queue', 'direct_agents': [(4, self.second.id)]})
        group = self.env['connect.telnyx.ring_group'].create({
            'name': 'Office group', 'members': [(0, 0, {'employee': self.second.id})]})
        flow = self.env['connect.telnyx.callflow'].create({
            'name': 'Office menu', 'ring_users': [(4, self.second.id)]})
        ai = self.env['connect.telnyx.ai_assistant'].new({
            'transfer_enabled': True, 'receptionist_mode': 'personal', 'manager': self.second.id,
            'check_registration_before_transfer': False})
        request = {'CallSid': parent.sid, 'From': call.caller}
        with patch.object(type(self.second), '_telnyx_registration_status',
                          return_value={'registered': True}) as registration:
            self.assertFalse(source._telnyx_transfer_dial(self.second))
            self.assertFalse(ai._transfer_targets(call)[0])
            self.assertNotIn('<Dial', self.second._telnyx_render(request))
            self.assertNotIn('<Dial', str(flow._render(request)))
            self.assertIn('<Pause', str(queue._render(request)))
            self.assertFalse(self.second.telnyx_reserved_call)
            registration.assert_not_called()
            self._office_phone(office)
            self.assertCountEqual(self.second._telnyx_usernames('sip'), ['office', 'separate'])
            self.assertEqual(self.second._telnyx_usernames('sip', self.env.company), ['separate'])
            queue_xml = queue._on_call_action(queue.id, dict(request, step='0', CallStatus='in-progress'))
            for xml in (self.second._telnyx_render(request), str(flow._render(request)), str(group._render(request)),
                        str(source._telnyx_transfer_dial(self.second)), str(queue_xml), str(queue._render(request)),
                        ai._transfer_targets(call)[0][0]['to']):
                self.assertIn('sip:office@sip.telnyx.com', xml)
                self.assertNotIn('sip:separate@', xml)
            self.assertTrue(registration.called)
            self.assertEqual({args.args[0] for args in registration.call_args_list}, {'office'})

    def test_paired_sip_origin_keeps_its_company_and_contact(self):
        office = self._second_office()
        self._office_phone(office)
        local = self.env['res.partner'].create({
            'name': 'Second office customer', 'company_id': office.id, 'phone': '+12025550165'})
        local.copy({'name': 'Other customer', 'company_id': self.env.company.id})
        calls = self.env['connect.call']
        data = {'CallSid': 'managed-source', 'CallStatus': 'ringing', 'Direction': 'inbound',
                'From': 'sip:office@sip.telnyx.com', 'To': local.phone,
                'routing_company_id': self.env.company.id}
        with patch.object(type(calls), 'register_call'):
            call = calls.browse(calls._on_telnyx_call_status(data))
            self.assertEqual(call.routing_company_id, office)
            self.assertEqual(call.channels.telnyx_origin_company_id, office)
            self.assertEqual(call.partner, local)
            self.assertEqual(call.channels.caller_pbx_user, self.second)
            calls._on_telnyx_call_status(dict(data, From='sip:separate@sip.telnyx.com', CallStatus='in-progress'))
            self.assertEqual(call.routing_company_id, office)
            self.assertEqual(call.channels.telnyx_origin_company_id, office)
            primary = calls.browse(calls._on_telnyx_call_status(dict(
                data, From='sip:primary@sip.telnyx.com', CallSid='primary-source')))
            self.assertFalse(primary.routing_company_id)

    def test_click_to_call_checks_document_and_device_before_originating(self):
        office = self._second_office()
        device = self._office_phone(office)
        self.settings.set_param('telnyx_account_sid', 'account')
        self.env['connect.telnyx.number'].get_number_app().with_context(
            skip_telnyx_sync=True).write({'sid': 'app'})
        self.second.originate_provider = 'telnyx'
        self.env['connect.telnyx.outgoing_callerid'].create({
            'number': '+15550001346', 'friendly_name': 'Outbound test', 'is_default': True})
        local = self.env['res.partner'].create({
            'name': 'Office customer', 'company_id': office.id, 'phone': '+12025550167'})
        calls = self.env['connect.call']
        settings = self.settings.with_user(self.second.user).with_context(
            allowed_company_ids=[self.env.company.id, office.id])
        with patch.object(type(self.settings), '_telnyx_api_request', return_value={'sid': 'callback-office'}) as api:
            with self.assertRaisesRegex(ValidationError, 'company'):
                settings.originate_call(local.phone, local._name, local.id, telnyx_method=f'device-{self.other.id}')
            api.assert_not_called()
            settings.originate_call(local.phone, local._name, local.id, telnyx_method=f'device-{device.id}')
            self.assertEqual(api.call_args.kwargs['payload']['To'], 'sip:office@sip.telnyx.com')
            api.assert_called_once()
        channel = self.env['connect.channel'].search([('sid', '=', 'callback-office')])
        self.assertEqual(channel.telnyx_origin_company_id, office)
        with patch.object(type(calls), 'register_call'):
            call = calls.browse(calls._on_telnyx_call_status({
                'CallSid': channel.sid, 'Direction': 'outbound-api', 'CallStatus': 'ringing',
                'From': '+15550001346', 'To': 'sip:office@sip.telnyx.com'}))
        self.assertEqual(call.company_id, office)
        self.assertEqual(call.routing_company_id, office)
        self.assertEqual(call.partner, local)
        ext = self.env['connect.telnyx.exten'].create({
            'number': '8585', 'dst': 'connect.user,%s' % self.second.id})
        response = str(calls._telnyx_inline_route(ext, office, '123'))
        self.assertIn('sip:office@sip.telnyx.com', response)
        self.assertNotIn('sip:separate@', response)

    def test_ambiguous_enrollment_requires_check_without_duplicate(self):
        self.carrier.create.side_effect = TimeoutError()
        self.phone.action_invite()
        signature = self.phone._signature()
        self.assertTrue(self.phone.sudo()._claim(signature))
        self.assertFalse(self.phone.sudo()._activate())
        self.assertEqual(self.phone.state, 'review')
        self.assertFalse(self.phone.sudo()._activate())
        self.assertFalse(self.phone.sudo()._claim(signature))
        self.carrier.create.assert_called_once()
        with self.assertRaises(UserError):
            self.phone.action_invite()
        with self.assertRaises(UserError):
            self.phone.action_revoke()
        self.phone._change(claimed_at=fields.Datetime.now() - timedelta(minutes=2))
        with patch.object(type(self.settings), '_telnyx_api_request', return_value={'data': [], 'errors': ['busy']}):
            with self.assertRaises(UserError):
                self.phone.action_revoke()
        self.assertEqual(self.phone.state, 'review')
        row = {'name': self.phone.reference, 'id': 'recovered', 'resource_id': 'connection:unknown'}
        with patch.object(type(self.settings), '_telnyx_api_request', return_value={'data': [row]}):
            with self.assertRaises(UserError):
                self.phone.action_revoke()
            self.assertFalse(self.carrier.delete.called)
            row['resource_id'] = 'connection:' + self.domain.sid
            for error in ({'error': 'partial'}, {'errors': ['partial']}):
                with patch.dict(row, error), self.assertRaises(UserError):
                    self.phone.action_revoke()
                self.assertEqual(self.phone.state, 'review')
                self.carrier.delete.assert_not_called()
            self.phone.action_revoke()
        self.carrier.delete.assert_called_once_with('recovered')

    def test_revoke_error_preserves_phone(self):
        self._activate(self.phone)
        self.carrier.delete.side_effect = TimeoutError()
        with self.assertRaises(UserError):
            self.phone.action_revoke()
        self.assertEqual(self.phone.state, 'active')
        self.assertIn('separate', self.first._telnyx_usernames('sip'))

    def test_device_choices_are_private_and_rechecked_before_callback(self):
        self._activate(self.phone)
        self.settings.set_param('telnyx_account_sid', 'account')
        self.env['connect.telnyx.number'].get_number_app().with_context(
            skip_telnyx_sync=True).write({'sid': 'app'})
        self.env['connect.telnyx.outgoing_callerid'].create({
            'number': '+15550001346', 'friendly_name': 'Device', 'is_default': True})
        self.first.originate_provider = 'telnyx'
        self.second.originate_provider = 'telnyx'
        methods = self.first.with_user(self.first.user).telnyx_call_methods(True)
        option = f'device-{self.phone.id}'
        self.assertIn({'id': option, 'name': self.phone.name}, methods)
        self.assertEqual({m['id'] for m in methods}, {'client', 'sip', option})
        self.assertNotIn('separate', str(methods))
        self.assertNotIn(option, str(self.second.with_user(self.second.user).telnyx_call_methods()))
        settings = self.settings.with_user(self.first.user)
        with patch.object(type(self.settings), '_telnyx_api_request', return_value={'sid': 'phone-callback'}) as api:
            with self.assertRaises(ValidationError):
                self.settings.with_user(self.second.user).originate_call('+15550001347', telnyx_method=option)
            with self.assertRaises(ValidationError):
                settings.originate_call('invalid', telnyx_method=option)
            with self.assertRaises(ValidationError):
                settings.originate_call('+15550001347', telnyx_method='sip:other@sip.telnyx.com')
            self.assertFalse(api.called)
            settings.originate_call('+15550001347', telnyx_method=option)
            self.assertEqual(api.call_args.kwargs['payload']['To'], 'sip:separate@sip.telnyx.com')
            self.assertIn('+15550001347', api.call_args.kwargs['payload']['Texml'])
            self.phone.action_revoke()
            with self.assertRaises(ValidationError):
                settings.originate_call('+15550001347', telnyx_method=option)
            api.assert_called_once()
