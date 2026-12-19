from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock, patch

from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import tagged

from .test_ai_assistant import TelnyxAssistantCommon


class MessagingCase(TelnyxAssistantCommon):

    def setUp(self):
        super().setUp()
        self.settings = self.env['connect.settings'].sudo()
        self.settings.set_param('telnyx_verify_requests', True)
        self.settings.set_param('telnyx_messaging_profile_id', 'ordinary')
        self.wa = self.env['connect.telnyx.whatsapp_sender'].create({
            'number': '+12025550060', 'phone_number_id': 'wa60', 'waba_id': 'business60',
        })
        self.rcs = self.env['connect.telnyx.rcs_agent'].create({
            'agent_id': 'agent-rcs', 'agent_name': 'Workshop chat', 'profile_id': 'assistant-profile',
            'enabled': True,
        })
        self.number = self.env['connect.telnyx.number'].with_context(no_telnyx_create=True).create({
            'phone_number': self.wa.number, 'sid': 'number60', 'routing_company_id': self.env.company.id})
        self.profile = self.env['connect.telnyx.ai.messaging'].create({
            'name': 'Customer service', 'assistant_id': self.assistant.id,
            'profile_sid': 'assistant-profile', 'whatsapp_id': self.wa.id, 'rcs_id': self.rcs.id,
            'mms_number_id': self.number.id, 'vision_confirmed': True,
        })
        self.provider = {
            'ai/assistants/assistant-test': {
                'id': self.assistant.sid, 'version_id': 'v1', 'enabled_features': ['telephony'],
                'privacy_settings': {'data_retention': True, 'pii_redaction': 'disabled'},
                'tools': [{'type': 'whatsapp_template', 'shared': True, 'id': 'wa-tool'}],
            },
            'messaging_profiles/assistant-profile': {
                'id': self.profile.profile_sid, 'name': 'Workshop', 'enabled': True, 'ai_assistant_id': None,
            },
            'messaging_profiles/assistant-profile/phone_numbers': [
                {'id': 'number60', 'phone_number': self.number.phone_number,
                 'messaging_profile_id': self.profile.profile_sid, 'features': {'mms': {'domestic_two_way': True}}},
            ],
            'whatsapp/phone_numbers/' + self.wa.number: {
                'phone_number': self.wa.number, 'phone_number_id': self.wa.phone_number_id,
                'waba_id': self.wa.waba_id, 'enabled': True,
            },
            'messaging/rcs/agents': [
                {'agent_id': self.rcs.agent_id, 'profile_id': self.profile.profile_sid, 'enabled': True},
            ],
        }
        self.writes = []
        req = patch.object(type(self.settings), '_telnyx_api_request', side_effect=self.carrier)
        self.request = req.start()
        self.addCleanup(req.stop)

    def carrier(self, method, path, **kwargs):
        if path.endswith('/canary-deploys') and method == 'GET':
            return None
        row = self.provider[path]
        if method != 'GET':
            self.writes.append((method, path, kwargs['payload']))
            row.update(kwargs['payload'])
            if path.startswith('ai/assistants/'):
                row['version_id'] = 'v2'
        if isinstance(row, list):
            return {'data': deepcopy(row), 'meta': {'total_pages': 1, 'total_results': len(row)}}
        return {'data': deepcopy(row)}

    def enable(self):
        self.profile.action_review()
        self.profile.action_prepare()
        self.profile.action_connect()


@tagged('post_install', '-at_install')
class TestTelnyxMessagingProfile(MessagingCase):

    def test_explicit_activation_preserves_voice_and_other_tools(self):
        self.profile.action_review()
        self.assertEqual(self.profile.state, 'reviewed')
        self.assertFalse(self.writes)
        self.assertIn(self.wa.number, self.profile.overview)
        self.profile.action_prepare()
        self.assertEqual(self.profile.state, 'prepared')
        self.assertEqual(self.assistant.version_id, 'v2')
        self.assertEqual(self.writes, [('POST', 'ai/assistants/assistant-test', {
            'enabled_features': ['telephony', 'messaging'],
            'messaging_settings': {'default_messaging_profile_id': 'assistant-profile',
                                   'conversation_inactivity_minutes': 60},
        })])
        self.profile.action_connect()
        self.assertEqual(self.profile.state, 'active')
        self.assertEqual(self.writes[-1], ('PATCH', 'messaging_profiles/assistant-profile',
                                           {'ai_assistant_id': self.assistant.sid}))
        self.assistant._before_assistant_sync()
        payload = self.assistant._remote_payload()
        self.assertIn('wa-tool', payload['tool_ids'])
        self.assertEqual(payload['enabled_features'], ['telephony', 'messaging'])
        self.assertIn('photo', payload['instructions'])
        with self.assertRaises(UserError):
            self.profile.write({'idle_minutes': 5})
        with self.assertRaises(UserError):
            self.profile.unlink()
        self.profile.action_disconnect()
        self.assertEqual(self.writes[-1][2], {'ai_assistant_id': None})
        self.assertEqual(self.profile.state, 'draft')

    def test_preflight_rechecks_profile_before_connect(self):
        self.profile.action_review()
        self.profile.action_prepare()
        self.provider['messaging_profiles/assistant-profile/phone_numbers'].append({
            'id': 'foreign', 'phone_number': '+12025550183', 'messaging_profile_id': 'assistant-profile'})
        with self.assertRaises(UserError):
            self.profile.action_connect()
        self.assertEqual(len(self.writes), 1)

    def test_other_assistant_or_changed_version_blocks_writes(self):
        self.profile.action_review()
        self.provider['ai/assistants/assistant-test']['version_id'] = 'manual'
        with self.assertRaises(UserError):
            self.profile.action_prepare()
        self.provider['messaging_profiles/assistant-profile']['ai_assistant_id'] = 'other'
        for operation in (self.profile.action_review, self.profile.action_disconnect):
            with self.assertRaises(UserError):
                operation()
        self.assertFalse(self.writes)

    def test_profile_privacy_and_endpoint_checks(self):
        agent = self.provider['ai/assistants/assistant-test']
        agent['privacy_settings']['pii_redaction'] = 'redact'
        with self.assertRaises(UserError):
            self.profile.action_review()
        agent['privacy_settings']['pii_redaction'] = 'disabled'
        self.provider['messaging/rcs/agents'][0]['enabled'] = False
        with self.assertRaises(UserError):
            self.profile.action_review()
        self.provider['messaging/rcs/agents'][0]['enabled'] = True
        self.provider['messaging_profiles/assistant-profile/phone_numbers'][0]['features']['mms'] = None
        with self.assertRaises(UserError):
            self.profile.action_review()
        with self.assertRaises(ValidationError):
            self.profile.write({'vision_confirmed': False})
        self.assertFalse(self.writes)

    def test_profile_reserved_during_ordinary_number_sync(self):
        client = Mock()
        with patch.object(type(self.number), 'get_number_app', return_value=SimpleNamespace(sid='voice')):
            self.number.update_telnyx_number(client)
        client.phone_numbers.update.assert_called_once()
        client.phone_numbers.messaging.update.assert_not_called()

    def test_missing_sender_sync_keeps_link_and_rechecks_status(self):
        self.enable()
        self.provider['whatsapp/phone_numbers'] = []
        self.wa.sync()
        self.assertTrue(self.wa.exists())
        self.provider['whatsapp/phone_numbers/' + self.wa.number]['enabled'] = False
        with self.assertRaises(UserError):
            self.profile.action_review()
        client = Mock()
        client.messaging.rcs.agents.list.return_value = []
        with patch.object(type(self.settings), 'get_telnyx_client', return_value=client):
            self.rcs.sync()
        self.assertTrue(self.rcs.exists())
        self.assertFalse(self.rcs.enabled)
        self.assertEqual(self.profile.rcs_id, self.rcs)
        self.assertEqual(self.profile.whatsapp_id, self.wa)

    def test_portal_template_prevents_full_tool_replacement(self):
        self.enable()
        self.provider['ai/assistants/assistant-test']['tools'][0].pop('id')
        with self.assertRaises(UserError):
            self.assistant._update_remote()
        self.assertEqual(len(self.writes), 2)

    def test_employee_cannot_change_configuration(self):
        user = self._create_connect_user('no_chat_config').user
        self._grant_group(user, 'connect.group_user')
        with self.assertRaises(AccessError):
            self.profile.with_user(user).read(['profile_sid'])
        with self.assertRaises(AccessError):
            self.profile.with_user(user).action_review()
        with self.assertRaises(AccessError):
            self.profile.state = 'active'
        self.assertFalse(self.writes)
