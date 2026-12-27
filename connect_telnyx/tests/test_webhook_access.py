# -*- coding: utf-8 -*-
from unittest.mock import patch
from xml.etree import ElementTree

from odoo.exceptions import AccessError, ValidationError
from odoo.tests import tagged

from .common import TelnyxTestCommon


@tagged('post_install', '-at_install')
class TestTelnyxWebhookAccess(TelnyxTestCommon):
    """Webhook handlers run as the restricted webhook user, which has no
    access to connect.user and the PBX configuration models."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env['connect.settings'].sudo().set_param('telnyx_auto_sync', False)
        cls.user = cls._create_web_phone_user('telnyx_webhook_acl')
        cls.exten = cls.env['connect.telnyx.exten'].create({
            'number': '101',
            'dst': 'connect.user,{}'.format(cls.user.id),
        })
        cls.callflow = cls.env['connect.telnyx.callflow'].create({
            'name': 'ACL IVR',
            'prompt_message': 'Press one.',
            'gather_input': True,
            'gather_digits': 1,
        })
        cls.env['connect.telnyx.callflow_choice'].create({
            'callflow': cls.callflow.id,
            'choice_digits': '1',
            'exten': cls.exten.id,
        })
        cls.webhook_user = cls.env.ref('connect.user_connect_webhook')

    def _as_webhook(self, model):
        return self.env[model].with_user(self.webhook_user)

    def test_private_api_rejects_an_external_origin(self):
        settings = self.env['connect.settings'].sudo()
        with patch('requests.request') as request:
            with self.assertRaises(ValidationError):
                settings._telnyx_api_request('GET', 'https://other.example.test/path')
        request.assert_not_called()

    def test_connect_admin_cannot_author_executable_texml(self):
        self._grant_group(self.user.user, 'connect.group_admin')
        app = self.env.ref('connect_telnyx.texml_reject').with_user(self.user.user)
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            app.write({'code_type': 'texpy', 'texpy': 'pass'})

    def test_only_connect_admin_reads_the_application_handler(self):
        app = self.env.ref('connect_telnyx.number_route_call')
        handler = ['texpy', 'model', 'method']
        self._grant_group(self.user.user, 'connect.group_user')
        reader = app.with_user(self.user.user)
        self.assertEqual(reader.read(['name', 'code_type'])[0]['code_type'], 'model_method')
        self.assertFalse(set(handler) & set(reader.fields_get()))
        for name in handler:
            with self.assertRaises(AccessError):
                reader.read([name])
            with self.assertRaises(AccessError):
                reader.search([(name, '!=', False)])
        view = reader.fields_view_get(self.env.ref('connect_telnyx.view_connect_texml_form').id, 'form')
        self.assertNotIn('name="texpy"', view['arch'])
        # Internal lookups still work for employees and webhooks.
        numbers = self.env['connect.telnyx.number']
        current = numbers.get_number_app(create_if_missing=False)
        for user in (self.user.user, self.webhook_user):
            self.assertEqual(numbers.with_user(user).get_number_app(create_if_missing=False), current)
        self._grant_group(self.user.user, 'connect.group_admin')
        self.assertEqual(reader.read(handler)[0]['method'], 'route_call')

    def test_extension_change_does_not_update_the_remote_application(self):
        self.env['connect.settings'].sudo().set_param('telnyx_auto_sync', True)
        app = self.env.ref('connect_telnyx.texml_reject')
        app.with_context(skip_telnyx_sync=True).sid = 'reject-app'
        with patch.object(type(app), '_update_telnyx_app') as update, patch.object(
                type(self.env['connect.settings']), '_get_telnyx_client'):
            extension = self.env['connect.telnyx.exten'].create({
                'number': '8399', 'dst': f'connect.telnyx.texml,{app.id}'})
            self.assertEqual(app.exten, extension)
            update.assert_not_called()
            app.name = 'Decline'
            update.assert_called_once()

    def test_texml_template_escapes_webhook_values(self):
        app = self.env.ref('connect_telnyx.texml_reject')
        app.with_context(skip_telnyx_sync=True).texml = '<Response><Say>{{ CallerName }}</Say></Response>'
        caller = '</Say><Dial>+15550009999</Dial><Say>A & B'
        root = ElementTree.fromstring(app._render_texml(request={'CallerName': caller}))
        self.assertEqual([verb.tag for verb in root], ['Say'])
        self.assertEqual(root.findtext('Say'), caller)

    def test_shared_domain_application_is_rejected(self):
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            self.env['connect.telnyx.domain'].with_context(
                no_telnyx_create=True).create({
                    'subdomain': 'duplicate-app',
                    'friendly_name': 'Second domain',
                    'application': self.domain.application.id,
                })

    def test_caller_identity_survives_extension_mapping(self):
        params = self.env['connect.channel']._map_telnyx_params({
            'CallSid': 'acl-map', 'Direction': 'inbound',
            'From': 'sip:{}@sip.telnyx.com'.format(self.user.telnyx_client_username),
            'To': '+15550002222',
        })
        self.assertEqual(params['caller'], self.exten.number)
        self.assertEqual(params['caller_pbx_user_id'], self.user.id)

    def test_ring_group_can_render_without_a_webhook(self):
        self.callflow.write({'ring_users': [(6, 0, self.user.ids)]})
        self.assertIn(self.user.telnyx_client_username,
                      str(self.callflow._render(request=None, params=None)))

    def test_gather_action_routes_to_a_user_choice(self):
        result = str(self._as_webhook('connect.telnyx.callflow')._gather_action(
            self.callflow.id, {'Digits': '1'}))
        self.assertIn('<Dial', result)

    def test_duplicate_flow_keeps_independent_choices_and_needs_its_own_extension(self):
        extension = self.env['connect.telnyx.exten'].create({
            'number': '8300', 'dst': f'connect.telnyx.callflow,{self.callflow.id}'})
        duplicate = self.callflow.copy()
        self.assertEqual(self.callflow.exten, extension)
        self.assertFalse(duplicate.exten)
        self.assertFalse(duplicate.create_extension()['res_id'])
        self.assertNotEqual(duplicate.choices, self.callflow.choices)
        for flow in (self.callflow, duplicate):
            self.assertEqual(flow.choices.exten, self.exten)
            result = self._as_webhook(flow._name)._gather_action(flow.id, {'Digits': '1'})
            self.assertIn(self.user.telnyx_client_username, str(result))
        duplicate.choices.choice_digits = '2'
        self.assertEqual(self.callflow.choices.choice_digits, '1')

    def test_gather_action_replays_prompt_on_invalid_input(self):
        result = str(self._as_webhook('connect.telnyx.callflow')._gather_action(
            self.callflow.id, {'Digits': '9'}))
        self.assertIn('<Gather', result)

    def test_user_call_action_completed_dial_wins_over_parent_status(self):
        with patch.object(
                type(self.env['connect.user']), '_telnyx_render',
                autospec=True) as render:
            result = str(
                self._as_webhook('connect.user')._telnyx_on_call_action(
                    self.user.id,
                    {
                        'CallStatus': 'in-progress',
                        'DialCallStatus': 'completed',
                    },
                )
            )

        render.assert_not_called()
        self.assertIn('<Hangup', result)
        self.assertNotIn('<Dial', result)
        self.assertNotIn('<Say', result)
        self.assertNotIn('<Record', result)

    def test_user_call_action_explicit_failure_advances(self):
        for status in ('busy', 'no-answer', 'failed', 'canceled'):
            with self.subTest(status=status), patch.object(
                    type(self.env['connect.user']), '_telnyx_render',
                    autospec=True, return_value='next-step') as render:
                result = self._as_webhook(
                    'connect.user'
                )._telnyx_on_call_action(
                    self.user.id,
                    {
                        'CallStatus': 'in-progress',
                        'DialCallStatus': status,
                    },
                )

            self.assertEqual(result, 'next-step')
            render.assert_called_once()

    def test_user_call_action_does_not_advance_after_caller_hangup(self):
        with patch.object(type(self.env['connect.user']), '_telnyx_render', autospec=True) as render:
            response = self._as_webhook('connect.user')._telnyx_on_call_action(
                self.user.id, {'CallStatus': 'completed', 'DialCallStatus': 'no-answer'},
            )
        render.assert_not_called()
        self.assertIn('<Hangup', response)

    def test_user_call_action_unknown_or_missing_status_hangs_up(self):
        requests = (
            {},
            {'DialCallStatus': ''},
            {'DialCallStatus': 'unexpected'},
        )
        for request in requests:
            with self.subTest(request=request), patch.object(
                    type(self.env['connect.user']), '_telnyx_render',
                    autospec=True) as render:
                result = str(
                    self._as_webhook(
                        'connect.user'
                    )._telnyx_on_call_action(self.user.id, request)
                )

            render.assert_not_called()
            self.assertIn('<Hangup', result)

    def test_user_call_action_uses_legacy_parent_status_fallback(self):
        with patch.object(
                type(self.env['connect.user']), '_telnyx_render',
                autospec=True, return_value='next-step') as render:
            result = self._as_webhook(
                'connect.user'
            )._telnyx_on_call_action(
                self.user.id, {'CallStatus': 'no-answer'}
            )

        self.assertEqual(result, 'next-step')
        render.assert_called_once()

        with patch.object(
                type(self.env['connect.user']), '_telnyx_render',
                autospec=True) as render:
            result = str(
                self._as_webhook('connect.user')._telnyx_on_call_action(
                    self.user.id, {'CallStatus': 'completed'}
                )
            )

        render.assert_not_called()
        self.assertIn('<Hangup', result)

    def test_callflow_call_action_renders_the_next_step(self):
        result = str(self._as_webhook('connect.telnyx.callflow')._on_call_action(
            self.callflow.id, {'DialCallStatus': 'no-answer'}))
        self.assertIn('<Response', result)

    def test_number_route_call_renders_for_the_webhook_user(self):
        number = self.env['connect.telnyx.number'].with_context(
            skip_telnyx_sync=True).create({
                'phone_number': '+15550004444',
                'sid': 'acl-number',
                'destination': 'user',
                'user': self.user.id,
            })
        with patch.object(type(self.env['connect.call']),
                          '_on_telnyx_call_status', autospec=True):
            result = str(self._as_webhook('connect.telnyx.number')._route_call({
                'To': number.phone_number,
                'Called': number.phone_number,
                'CallSid': 'acl-call',
            }))
        self.assertIn('<Dial', result)
