from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch
from uuid import uuid4

from odoo.addons.connect.system_parameters import set_system_param
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import new_test_user, tagged
from twilio.base.exceptions import TwilioRestException
from twilio.base.version import Version

from odoo.addons.connect_twilio.models.twilio_api import REST_ERRORS, request
from .common import TwilioTestCommon, response


@tagged('at_install', '-post_install')
class TestTwilioApplications(TwilioTestCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.settings = cls.env['connect.settings'].sudo()
        cls.settings.set_param('account_sid', 'AC' + uuid4().hex)
        cls.settings.set_param('twilio_auto_sync', True)
        cls.settings.set_param('twilio_verify_requests', True)
        cls.settings.set_param('auth_token', 'test_signature')
        set_system_param(cls.env, 'connect.api_url', 'https://calls.example.org/')
        cls.settings.invalidate_cache(['api_url'])
        cls.settings.set_param('api_fallback_url', False)
        cls.settings.set_param('twilio_region', 'us1')
        cls.settings = cls.settings.search([], limit=1)
        cls.apps = cls.env['connect.twilio.twiml']
        cls.operator = new_test_user(cls.env, login='tw_app_reader', groups='base.group_user,connect.group_user')

    def setUp(self):
        super().setUp()
        self.client = MagicMock()
        self.startPatcher(patch.object(type(self.settings), 'get_client', return_value=self.client))
        self.app = SimpleNamespace(account_sid=self.settings.account_sid, sid='AP' + uuid4().hex,
                                   friendly_name='External support',
                                   voice_url='https://user:secret@example.net/hidden/token?secret=bad')
        self.client.applications.list.return_value = [self.app]
        self.client.applications.create.return_value = self.app
        self.remote = self.client.applications.return_value
        self.remote.fetch.return_value = self.app
        self.remote.update.return_value = self.app

    def _link(self):
        self.settings.twilio_app_sid = self.app.sid
        action = self.settings.action_twilio_link_app()
        return self.apps.browse(action['res_id'])

    def test_inventory_and_link_never_publish(self):
        self.settings.action_twilio_list_apps()
        self.assertIn(self.app.sid, self.settings.twilio_app_inventory)
        self.assertNotIn('secret', self.settings.twilio_app_inventory)
        local = self._link()
        self.assertEqual(self._link(), local)
        local.name = 'Edited local title'
        local.action_twilio_compare()
        self.assertIn('example.net', local.twilio_app_preview)
        for hidden in ('secret', 'hidden', 'token'):
            self.assertNotIn(hidden, local.twilio_app_preview)
        self.assertIn('Reject', local.render())
        self.assertTrue(local.twilio_linked)
        with self.assertRaises(UserError):
            local.action_twilio_delete_application()
        self.remote.update.assert_not_called()
        self.client.applications.create.assert_not_called()
        local.unlink()
        self.remote.delete.assert_not_called()

    def test_template_values_cannot_add_verbs(self):
        app = self.apps.with_context(twilio_local_draft=True).create({
            'name': 'Echo', 'twiml': '<Response><Say>{{ CallerName }}</Say></Response>'})
        result = app.render({'CallerName': 'A & B</Say><Dial>+15550100</Dial>'})
        self.assertIn('A &amp; B', result)
        self.assertNotIn('<Dial>', result)

    def test_taking_ownership_checks_drift(self):
        local = self._link()
        local.action_twilio_compare()
        self.app.voice_url = 'https://example.net/another-route'
        with self.assertRaises(UserError):
            local.action_twilio_publish()
        self.remote.update.assert_not_called()
        local.action_twilio_compare()
        local.action_twilio_publish()
        self.assertFalse(local.twilio_linked)
        kwargs = self.remote.update.call_args.kwargs
        self.assertIn('/twilio/webhook/twiml/%s' % local.id, kwargs['voice_url'])
        self.assertEqual(kwargs['status_callback_method'], 'POST')
        for key in ('sms_url', 'voice_caller_id_lookup', 'public_application_connect_enabled'):
            self.assertNotIn(key, kwargs)
        self.remote.update.assert_called_once()

    def test_managed_create_does_not_trigger_a_second_request(self):
        local = self.apps.create({'name': 'Published', 'twilio_manage_sms': True,
                                  'twilio_caller_lookup': 'no', 'twilio_public_connect': 'yes'})
        self.assertEqual(local.sid, self.app.sid)
        self.client.applications.create.assert_called_once()
        values = self.client.applications.create.call_args.kwargs
        self.assertIn('/message_status#', values['message_status_callback'])
        self.assertFalse(values['voice_caller_id_lookup'])
        self.assertTrue(values['public_application_connect_enabled'])
        local.description = 'Private notes'
        local.twiml = '<Response><Hangup/></Response>'
        self.remote.update.assert_not_called()
        local.name = 'Changed title'
        self.remote.update.assert_called_once()
        with self.assertRaises(AccessError):
            local.sid = 'AP' + uuid4().hex

    def test_draft_only_exposes_persisted_callback_urls(self):
        self.settings.twilio_auto_sync = False
        draft = self.apps.new({'name': 'Unpublished'})
        self.assertFalse(draft.voice_url or draft.voice_fallback_url or draft.voice_status_url)
        with self.assertRaises(AccessError):
            self.apps.with_context(default_sid=self.app.sid).create({'name': 'Injected'})
        saved = self.apps.create({'name': 'Persisted'})
        self.assertEqual(saved.voice_url, saved._publication()['voice_url'])
        self.client.applications.create.assert_not_called()

    def test_explicit_sync_and_noop(self):
        self.settings.twilio_auto_sync = False
        local = self.apps.create({'name': 'Draft'})
        self.client.applications.create.assert_not_called()
        local.action_twilio_publish()
        for key, value in local._publication().items():
            setattr(self.app, key, value)
        local.update_twilio_app(self.client)
        self.remote.update.assert_not_called()
        self.assertEqual(local.twilio_account_sid, self.settings.account_sid)

    def test_browser_grant_never_crosses_accounts(self):
        local = self._link()
        domain = self.env['connect.twilio.domain'].with_context(no_twilio_create=True).create({
            'friendly_name': 'Grant test', 'subdomain': 'granttest'})
        agent = self._create_connect_user('tw_grant', username='grant', domain=domain.id,
                                           client_enabled=True, application=local.id)
        self.settings.write({'twilio_api_key': 'SK' + uuid4().hex, 'twilio_api_secret': 'test-token'})
        with patch('odoo.addons.connect_twilio.models.user.AccessToken') as token:
            self.assertTrue(agent.with_user(agent.user).get_client_token()['outgoing'])
            token.assert_called_once()
            token.side_effect = ValueError('sensitive signing material')
            with self.assertLogs('odoo.addons.connect_twilio.models.user', 'WARNING') as logs:
                failure = agent.with_user(agent.user).get_client_token()
            self.assertIn('error', failure)
            self.assertNotIn('sensitive signing material', str(failure))
            self.assertNotIn('sensitive signing material', '\n'.join(logs.output))
            token.reset_mock()
            self.settings.account_sid = 'AC' + uuid4().hex
            self.assertEqual(agent.with_user(agent.user).get_client_token(), {'token': False})
            token.assert_not_called()

    def test_browser_phone_reports_an_unpublished_application(self):
        domain = self.env['connect.twilio.domain'].create({
            'friendly_name': 'First use', 'subdomain': 'firstuse',
            'application': self.apps.with_context(twilio_local_draft=True).create({'name': 'Draft router'}).id})
        agent = self._create_connect_user('tw_first', username='first', domain=domain.id, client_enabled=True)
        self.settings.write({'twilio_api_key': 'SK' + uuid4().hex, 'twilio_api_secret': 'test-token'})
        data = agent.with_user(agent.user).get_client_token()
        self.assertTrue(data['token'])
        self.assertFalse(data['outgoing'])

    def test_account_permissions_and_https(self):
        local = self._link()
        with self.assertRaises(AccessError):
            local.with_user(self.operator).action_twilio_compare()
        with self.assertRaises(AccessError):
            self.apps.with_user(self.operator).sync()
        with self.assertRaises(AccessError):
            self.settings.with_user(self.operator).action_twilio_list_apps()
        set_system_param(self.env, 'connect.api_url', 'http://example.org/')
        self.settings.invalidate_cache(['api_url'])
        with self.assertRaises(ValidationError):
            local.action_twilio_compare()
        self.settings.account_sid = 'AC' + uuid4().hex
        with self.assertRaises(ValidationError):
            local.action_twilio_compare()
        self.remote.update.assert_not_called()

    def test_failed_inventory_keeps_previous_view(self):
        self.settings.twilio_app_inventory = 'Last successful list'
        self.client.applications.list.side_effect = TimeoutError('secret on page two')
        with self.assertRaises(UserError) as fault:
            self.settings.action_twilio_list_apps()
        self.assertNotIn('secret', str(fault.exception))
        self.assertEqual(self.settings.twilio_app_inventory, 'Last successful list')
        self.remote.delete.assert_not_called()

    def test_reuse_verified_regional_sid_only_after_20404(self):
        previous = 'AP' + uuid4().hex
        local = self.apps.with_context(install_mode=True).create({
            'name': 'Regional', 'sid': previous, 'old_sid': self.app.sid, 'twilio_app_region': 'ie1'})
        missing = TwilioRestException(404, '/application', 'Not found', 20404)
        self.remote.fetch.side_effect = [TwilioRestException(429, '/', 'sensitive', 20429), missing, self.app]
        with self.assertRaises(UserError):
            local.update_twilio_app(self.client)
        self.assertEqual(local.sid, previous)
        local.update_twilio_app(self.client)
        self.assertEqual(local.sid, self.app.sid)
        self.assertEqual(local.old_sid, previous)
        self.client.applications.create.assert_not_called()
        self.remote.update.assert_called_once()

    def test_problem_responses_are_definite_answers(self):
        # The SDK raises another class when Twilio answers in RFC 9457 form.
        def problem(status, code):
            return Version.exception('GET', '/application', response(
                {'type': 'https://www.twilio.com/docs/api/errors', 'title': 'sensitive',
                 'status': status, 'code': code}, status), 'Unable to fetch record')
        self.assertIsInstance(problem(400, 17533), REST_ERRORS)
        self.assertIsNone(request('test', Mock(side_effect=problem(404, 20404)), allow_missing=True))
        with self.assertRaisesRegex(UserError, '17533') as fault:
            request('test', Mock(side_effect=problem(400, 17533)))
        self.assertNotIn('sensitive', str(fault.exception))

    def test_protect_referenced_app_and_remote_numbers(self):
        local = self.apps.create({'name': 'Published'})
        local.action_twilio_compare()
        queue = self.env['connect.twilio.queue'].create({'name': 'Test hold', 'wait_app': local.id})
        with self.assertRaises(UserError):
            local.action_twilio_delete_application()
        queue.wait_app = False
        numbers = self.startPatcher(patch('odoo.addons.connect_twilio.models.twiml.read_pages'))
        numbers.return_value = [
            SimpleNamespace(account_sid=self.app.account_sid, voice_application_sid=local.sid, sms_application_sid=None)]
        with self.assertRaises(UserError):
            local.action_twilio_delete_application()
        self.remote.delete.assert_not_called()
        numbers.return_value = []
        self.remote.delete.return_value = True
        local.action_twilio_delete_application()
        self.remote.delete.assert_called_once()
        self.assertFalse(local.sid)
        self.assertTrue(local.twilio_linked)

    def test_twipy_functions_see_imports_and_request(self):
        self.settings.twilio_auto_sync = False
        app = self.apps.create({'name': 'Helper function', 'code_type': 'twipy', 'twipy': (
            'from twilio.twiml.voice_response import VoiceResponse\n'
            'def build():\n'
            '    answer = VoiceResponse()\n'
            "    answer.say(request['Digits'])\n"
            '    return answer\n'
            'self.twiml = build()\n')})
        self.assertIn('<Say>42</Say>', app.render_python(request={'Digits': '42'}))

    def test_handler_contract_and_verification(self):
        self.settings.twilio_auto_sync = False
        for model, method in [('res.users', 'search'), ('connect.twilio.domain', '_domain_account'),
                              ('not.a.model', 'route_call')]:
            with self.assertRaises(ValidationError), self.env.cr.savepoint():
                self.apps.create({'name': 'Invalid handler', 'code_type': 'model_method',
                                  'model': model, 'method': method})
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            self.apps.create({'name': 'Invalid code', 'code_type': 'twipy', 'twipy': 'for :'})
        draft = self.apps.create({'name': 'Valid handler', 'code_type': 'model_method',
                                  'model': 'connect.twilio.domain', 'method': 'route_call'})
        self.settings.twilio_verify_requests = False
        with self.assertRaises(ValidationError):
            draft.action_twilio_publish()
        self.client.applications.create.assert_not_called()
