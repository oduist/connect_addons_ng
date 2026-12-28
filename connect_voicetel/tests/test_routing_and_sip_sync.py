"""Dialplan rendering and SIP domain synchronization regressions."""
from types import SimpleNamespace
from unittest.mock import Mock, patch

from psycopg2 import IntegrityError

from odoo.exceptions import AccessError, ValidationError
from odoo.tests import new_test_user, tagged
from odoo.tools import mute_logger
from odoo.addons.connect.system_parameters import set_system_param
from voiceml.exceptions import from_response

from .common import VoiceTelTestCommon


def not_found():
    return from_response(404, 20404, None, 'HTTP 404')


@tagged('at_install', '-post_install')
class TestRoutingAndSipSync(VoiceTelTestCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        set_system_param(cls.env, 'connect.api_url', 'https://odoo.test/')
        cls.env['connect.settings'].set_param('voicetel_auto_sync', True)
        cls.domain = cls.env['connect.voicetel.domain'].with_context(no_voicetel_create=True).create({
            'friendly_name': 'Routing', 'subdomain': 'routingtest', 'delete_protection': False,
            'sid': 'SDold', 'cred_list_sid': 'CLold'})
        cls.employee = cls._create_connect_user(
            'vtrouting', voicetel_username='vtrouting', voicetel_domain=cls.domain.id,
            voicetel_sip_enabled=True, voicetel_sid='CRold', voicetel_password='Secret123456',
            voicemail_enabled=True)

    def setUp(self):
        super().setUp()
        self.client = Mock()
        patcher = patch.object(
            type(self.env['connect.settings']), 'get_voicetel_client', autospec=True, return_value=self.client)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.credentials = self.client.sip.credential_lists.credentials.return_value
        self.credentials.next_page.return_value = None

    def _call(self, sid='CArouting'):
        self.env['connect.call'].on_voicetel_call_status({
            'CallSid': sid, 'Caller': '+15550001111', 'Called': '+15550002222',
            'To': '+15550002222', 'Direction': 'inbound', 'CallStatus': 'ringing'})
        return self.env['connect.channel'].search([('sid', '=', sid)]).call

    def test_sync_recreates_a_missing_domain_with_its_credentials(self):
        app = self.env['connect.voicetel.voiceml'].with_context(no_voicetel_create=True).create({'name': 'Own app'})
        self.domain.application = app
        self.client.sip.domains.update.side_effect = not_found()
        self.client.sip.domains.create.return_value.sid = 'SDnew'
        self.client.sip.credential_lists.create.return_value.sid = 'CLnew'
        self.credentials.create.return_value.sid = 'CRnew'
        self.domain.update_voicetel_domain(self.client)
        self.assertEqual(self.domain.sid, 'SDnew')
        self.assertEqual(self.domain.application, app)
        self.assertEqual(self.employee.voicetel_sid, 'CRnew')

    def test_adopting_a_domain_reuses_its_credential_list(self):
        self.client.sip.domains.iter.return_value = iter([
            SimpleNamespace(sid='SDremote', domain_name=self.domain.domain_name)])
        auth = self.client.sip.domains.auth
        for resource in (auth.registrations, auth.calls):
            resource.credential_list_mappings.return_value.list.return_value = SimpleNamespace(
                credential_list_mappings=[], contents=[{'sid': 'CLremote'}])
        self.credentials.list.return_value = SimpleNamespace(credentials=[
            SimpleNamespace(sid='CRremote', username='vtrouting'),
            SimpleNamespace(sid='CRother', username='stranger')])
        self.domain._import_existing_domain_by_name(self.client)
        self.assertEqual(self.domain.cred_list_sid, 'CLremote')
        self.client.sip.credential_lists.create.assert_not_called()
        self.assertEqual(self.employee.voicetel_sid, 'CRremote')
        self.credentials.update.assert_called_once_with('CRremote', password='Secret123456')

    def _adopt_domain(self):
        self.client.sip.domains.iter.return_value = iter([
            SimpleNamespace(sid='SDremote', domain_name=self.domain.domain_name)])
        for resource in (self.client.sip.domains.auth.registrations, self.client.sip.domains.auth.calls):
            resource.credential_list_mappings.return_value.list.return_value = SimpleNamespace(
                credential_list_mappings=[], contents=[{'sid': 'CLremote'}])
        self.credentials.list.return_value = SimpleNamespace(credentials=[
            SimpleNamespace(sid='CRremote', username='vtrouting')])
        self.domain._import_existing_domain_by_name(self.client)

    def test_adopting_a_domain_replaces_a_lost_password(self):
        self.employee.with_context(skip_voicetel_sync=True).voicetel_password = False
        self._adopt_domain()
        self.assertTrue(self.employee.voicetel_password)
        self.credentials.update.assert_called_once_with(
            'CRremote', password=self.employee.voicetel_password)

    def test_removing_a_domain_keeps_the_employee(self):
        with self.assertRaises(ValidationError):
            self.domain.unlink()
        self.employee.voicetel_sip_enabled = False
        auth = self.client.sip.domains.auth
        auth.registrations.credential_list_mappings.return_value.delete.side_effect = not_found()
        self.domain.unlink()
        self.env['base'].flush()
        self.env.cache.invalidate()
        self.assertTrue(self.employee.exists())
        self.assertFalse(self.employee.voicetel_domain)
        self.client.sip.domains.delete.assert_called_once_with('SDold')

    def test_removing_a_domain_forgets_the_credentials_it_held(self):
        self.env['connect.settings'].set_param('voicetel_auto_sync', False)
        self.employee.voicetel_sip_enabled = False
        self.assertEqual(self.employee.voicetel_sid, 'CRold')
        self.domain.unlink()
        self.assertFalse(self.employee.voicetel_sid)

    def test_linked_domain_and_label_cannot_move(self):
        other = self.env['connect.voicetel.domain'].with_context(no_voicetel_create=True).create({
            'friendly_name': 'Other', 'subdomain': 'routingother'})
        with self.assertRaises(ValidationError):
            self.employee.voicetel_domain = other
        with self.assertRaises(ValidationError):
            self.domain.subdomain = 'renamed'

    def test_ordinary_user_cannot_delete_the_credential_or_sync(self):
        user = new_test_user(
            self.env, login='vtmember', groups='base.group_user,connect.group_user')
        self.employee.user = user
        with self.assertRaises(AccessError):
            self.employee.with_user(user).voicetel_delete_sip_account()
        with self.assertRaises(AccessError):
            self.env['connect.voicetel.domain'].with_user(user).sync()
        self.credentials.delete.assert_not_called()

    def test_user_voicemail_continues_and_then_ends(self):
        self._call()
        request = {'CallSid': 'CArouting', 'Caller': '+15550001111'}
        self.employee.voicemail_prompt = '{{ user.missing( }}'
        self.assertIn('<Sip', self.employee.voicetel_render(request))
        with self.assertLogs('odoo.addons.connect_voicetel.models.user', 'ERROR'):
            voicemail = self.employee.voicetel_render(request)
        self.assertIn('<Record action="https://odoo.test/voicetel/webhook/connect.user/call_action/', voicemail)
        self.assertIn('<Hangup', self.employee.voicetel_on_call_action(
            self.employee.id, dict(request, CallStatus='in-progress', Digits='#')))

    def test_callflow_without_devices_goes_to_voicemail(self):
        idle = self._create_connect_user('vtidle')
        flow = self.env['connect.voicetel.callflow'].create({
            'name': 'Idle', 'ring_users': idle.ids, 'voicemail_enabled': True, 'voicemail_prompt': 'Leave a message'})
        response = str(flow.render({'Caller': '+15550001111'}))
        self.assertNotIn('<Dial', response)
        self.assertIn('<Record action="https://odoo.test/voicetel/webhook/callaction"', response)

    def test_speech_choice_ignores_case_and_prefers_the_longest_phrase(self):
        extens = self.env['connect.voicetel.exten']
        for number, text in (('7392', 'General'), ('7393', 'Technical')):
            app = self.env['connect.voicetel.voiceml'].with_context(no_voicetel_create=True).create({
                'name': text, 'voiceml': '<Response><Say>%s</Say></Response>' % text})
            extens += extens.create({'number': number, 'model': app._name, 'res_id': app.id})
        flow = self.env['connect.voicetel.callflow'].create({'name': 'Speech', 'choices': [
            (0, 0, {'choice_digits': '1', 'speech': 'support', 'exten': extens[0].id}),
            (0, 0, {'choice_digits': '2', 'speech': 'technical support', 'exten': extens[1].id})]})
        self.assertIn('Technical', flow.gather_action(flow.id, {'SpeechResult': 'Technical support.'}))

    def test_voiceml_escapes_request_values(self):
        app = self.env['connect.voicetel.voiceml'].with_context(no_voicetel_create=True).create({
            'name': 'Echo', 'voiceml': '<Response><Say>{{ CallerName }}</Say></Response>'})
        self.assertNotIn('<Dial>', app.render({'CallerName': '</Say><Dial>+1900</Dial><Say>'}))

    def test_python_app_is_not_run_on_save(self):
        app = self.env['connect.voicetel.voiceml'].with_context(no_voicetel_create=True).create({
            'name': 'Script', 'code_type': 'python',
            'python_code': "def text():\n    return request['From']\nself.voiceml = text()"})
        self.assertEqual(app.render({'From': 'caller'}), 'caller')
        with self.assertRaises(ValidationError):
            app.python_code = 'def broken('

    def test_copied_extensions_take_free_numbers(self):
        extens = self.env['connect.voicetel.exten']
        first = extens.create({'number': '0737'})
        extens.create({'number': '0738'})
        self.assertEqual(first.copy().number, '0739')
        with self.assertRaises(ValidationError):
            extens.create({'number': '*98'}).copy()

    def test_number_entered_by_hand_is_adopted(self):
        numbers = self.env['connect.voicetel.number']
        line = numbers.create({'phone_number': '+15550003333', 'destination': 'user', 'user': self.employee.id})
        line.friendly_name = 'Local'
        self.client.incoming_phone_numbers.update.assert_not_called()
        self.client.incoming_phone_numbers.iter.return_value = iter([
            SimpleNamespace(sid='PNadopt', phone_number='+15550003333', friendly_name='Line')])
        numbers.sync()
        self.assertEqual(line.sid, 'PNadopt')
        self.assertEqual(numbers.search_count([('phone_number', '=', '+15550003333')]), 1)
        self.assertEqual(line.user, self.employee)

    def test_unverified_own_caller_id_is_not_used(self):
        callerids = self.env['connect.voicetel.outgoing_callerid']
        callerids.search([]).is_default = False
        callerids.create({'number': '+15550004444', 'friendly_name': 'Default',
                          'callerid_type': 'number', 'is_default': True})
        self.employee.voicetel_outgoing_callerid = callerids.create(
            {'number': '+15550005555', 'friendly_name': 'Pending', 'callerid_type': 'outgoing_callerid'})
        self.assertEqual(self.employee.voicetel_caller_id(), '+15550004444')

    def test_dialplan_is_not_callable_over_rpc(self):
        member = new_test_user(
            self.env, login='vtrpc', groups='base.group_user,connect.group_admin')
        for model, name in (
                ('connect.user', 'voicetel_render'),
                ('connect.user', 'voicetel_on_call_action'),
                ('connect.voicetel.exten', 'render'),
                ('connect.voicetel.callflow', 'render'),
                ('connect.voicetel.callflow', 'gather_action'),
                ('connect.voicetel.callflow', 'voicetel_on_call_action'),
                ('connect.voicetel.domain', 'route_call'),
                ('connect.voicetel.domain', 'originate_external_call'),
                ('connect.voicetel.number', 'render'),
                ('connect.voicetel.number', 'route_call'),
                ('connect.voicetel.voiceml', 'render'),
                ('connect.voicetel.voiceml', 'render_voiceml'),
                ('connect.voicetel.voiceml', 'render_python')):
            # Neither an administrator nor a forged context may pass.
            records = self.env[model].with_user(member).with_context(voicetel_preview=True)
            with self.assertRaises(AccessError, msg=name):
                getattr(records, name)()

    def test_the_webhook_user_and_the_form_preview_still_render(self):
        app = self.env['connect.voicetel.voiceml'].with_context(no_voicetel_create=True).create({
            'name': 'Preview', 'voiceml': '<Response><Say>Preview</Say></Response>'})
        exten = self.env['connect.voicetel.exten'].create({
            'number': '7394', 'model': app._name, 'res_id': app.id})
        webhook = self.env.ref('connect.user_connect_webhook')
        self.assertIn('Preview', app.with_user(webhook).render({}))
        member = new_test_user(
            self.env, login='vtpreview', groups='base.group_user,connect.group_user')
        self.assertIn('Preview', exten.with_user(member).dialplan)
        with self.assertRaises(AccessError):
            exten.with_user(member).render()

    def test_enabling_sip_takes_over_an_existing_credential(self):
        self.credentials.create.side_effect = from_response(400, 21632, None, 'HTTP 400')
        first, second = SimpleNamespace(credentials=[]), SimpleNamespace(
            credentials=[SimpleNamespace(sid='CRtaken', username='vtrouting')])
        self.credentials.list.return_value = first
        self.credentials.next_page.side_effect = [second, None]
        self.assertEqual(
            self.employee._voicetel_create_sip_account('vtrouting', 'NewSecret1234'), 'CRtaken')
        self.credentials.update.assert_called_once_with('CRtaken', password='NewSecret1234')

    def test_missing_credential_does_not_block_disabling_sip(self):
        self.credentials.delete.side_effect = not_found()
        self.employee.voicetel_sip_enabled = False
        self.assertFalse(self.employee.voicetel_sid)

    def test_app_used_by_a_domain_is_not_deleted_in_voiceml(self):
        app = self.env['connect.voicetel.voiceml'].with_context(no_voicetel_create=True).create({
            'name': 'Used', 'sid': 'APused'})
        self.domain.application = app
        with mute_logger('odoo.sql_db'), self.assertRaises(IntegrityError):
            app.unlink()
        self.client.applications.delete.assert_not_called()

    def test_copied_call_flow_keeps_its_menu(self):
        exten = self.env['connect.voicetel.exten'].create({'number': '7394'})
        flow = self.env['connect.voicetel.callflow'].create({'name': 'Menu', 'choices': [
            (0, 0, {'choice_digits': '1', 'exten': exten.id})]})
        copy = flow.copy()
        self.assertEqual(copy.choices.mapped('choice_digits'), ['1'])
        self.assertEqual(len(flow.choices), 1)

    def test_copies_do_not_share_remote_objects(self):
        app = self.env['connect.voicetel.voiceml'].with_context(no_voicetel_create=True).create({
            'name': 'Original', 'sid': 'APoriginal'})
        self.assertFalse(app.copy().sid)

    def test_synced_phone_number_cannot_change(self):
        line = self.env['connect.voicetel.number'].create({
            'phone_number': '+15550006666', 'sid': 'PNfixed'})
        with self.assertRaises(ValidationError):
            line.phone_number = '+15550006667'
        vals = {'destination': 'user', 'user': self.employee.id}
        line.write(vals)
        self.assertEqual(vals, {'destination': 'user', 'user': self.employee.id})

    def test_caller_address_with_port_and_echoed_extension(self):
        users = self.env['connect.user']
        self.assertEqual(
            users.get_user_by_uri('sip:%s:5061' % self.employee.voicetel_uri), self.employee)
        self.env['connect.voicetel.exten'].create({'number': '7391'})
        self.assertEqual(users._voicetel_get_caller_id({'Caller': '+7391'}, {}), '7391')

    def test_request_without_a_sid_matches_no_call(self):
        call = self.env['connect.call'].create({'status': 'in-progress'})
        self.env['connect.channel'].create({'status': 'in-progress', 'call': call.id})
        self.assertFalse(self.env['connect.user']._voicetel_request_call({}))

    def test_account_completed_later_gets_the_voicemail_step(self):
        user = self._create_connect_user('vtlater', voicemail_enabled=True)
        flows = self.env['connect.voicetel.user_callflow']
        # As for a user that existed before the module was installed.
        flows.search([('user', '=', user.id)]).unlink()
        user.voicetel_username = 'vtlater'
        self.assertEqual(
            flows.search([('user', '=', user.id)]).mapped('callflow_type'), ['voicemail'])

    def test_number_of_a_previous_account_keeps_its_route(self):
        numbers = self.env['connect.voicetel.number']
        line = numbers.with_context(skip_voicetel_sync=True).create({
            'phone_number': '+15550003334', 'sid': 'PNformer',
            'destination': 'user', 'user': self.employee.id})
        config = self.env['connect.voicetel.message_configuration'].create({'number': line.id})
        self.client.incoming_phone_numbers.iter.return_value = iter([
            SimpleNamespace(sid='PNcurrent', phone_number='+15550003334', friendly_name='Line')])
        numbers.sync()
        self.assertTrue(config.exists())
        self.assertEqual((line.sid, line.user), ('PNcurrent', self.employee))

    def test_sync_creates_a_missing_credential_only(self):
        self.env['connect.settings'].set_param('voicetel_auto_sync', False)
        added = self._create_connect_user(
            'vtadded', voicetel_username='vtadded', voicetel_domain=self.domain.id,
            voicetel_sip_enabled=True)
        self.client.sip.domains.iter.return_value = iter([
            SimpleNamespace(sid=domain.sid) for domain in self.domain.search([])])
        self.credentials.create.return_value.sid = 'CRadded'
        self.env['connect.voicetel.domain'].sync()
        self.assertEqual(added.voicetel_sid, 'CRadded')
        self.assertEqual(self.employee.voicetel_sid, 'CRold')
        self.assertNotIn('vtrouting', [
            call.kwargs['username'] for call in self.credentials.create.call_args_list])

    def test_routed_number_is_adopted_before_an_empty_one(self):
        numbers = self.env['connect.voicetel.number'].with_context(skip_voicetel_sync=True)
        numbers.create({'phone_number': '+15550003335'})
        routed = numbers.create({
            'phone_number': '+15550003335', 'sid': 'PNformer',
            'destination': 'user', 'user': self.employee.id})
        self.client.incoming_phone_numbers.iter.return_value = iter([
            SimpleNamespace(sid='PNcurrent', phone_number='+15550003335', friendly_name='Line')])
        self.env['connect.voicetel.number'].sync()
        self.assertEqual((routed.sid, routed.user), ('PNcurrent', self.employee))

    def test_call_uses_the_routed_entry_of_a_duplicated_number(self):
        numbers = self.env['connect.voicetel.number'].with_context(skip_voicetel_sync=True)
        route = {'destination': 'user', 'user': self.employee.id}
        for index, (first, second) in enumerate((
                ({}, dict(route, sid='PNrouted')), ({'sid': 'PNempty'}, route))):
            number = '+1555000333%s' % (6 + index)
            numbers.create([dict(first, phone_number=number), dict(second, phone_number=number)])
            response = numbers.route_call({
                'CallSid': 'CAduplicate%s' % index, 'Caller': '+15550001111', 'Called': number,
                'To': number, 'Direction': 'inbound', 'CallStatus': 'ringing'})
            self.assertIn('<Sip', str(response))

    def test_sync_removes_the_credential_of_a_disabled_user(self):
        self.env['connect.settings'].set_param('voicetel_auto_sync', False)
        self.employee.voicetel_sip_enabled = False
        self.assertEqual(self.employee.voicetel_sid, 'CRold')
        self.client.sip.domains.iter.return_value = iter([
            SimpleNamespace(sid=domain.sid) for domain in self.domain.search([])])
        self.env['connect.voicetel.domain'].sync()
        self.credentials.delete.assert_called_once_with('CRold')
        self.assertFalse(self.employee.voicetel_sid)

    def test_ordinary_user_cannot_sync_caller_ids(self):
        user = new_test_user(
            self.env, login='vtcallerids', groups='base.group_user,connect.group_user')
        with self.assertRaises(AccessError):
            self.env['connect.voicetel.outgoing_callerid'].with_user(user).sync()
        self.client.outgoing_caller_ids.iter.assert_not_called()
