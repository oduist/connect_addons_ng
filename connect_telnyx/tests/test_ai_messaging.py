import base64
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock, patch

from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import tagged

from .test_ai_assistant import TelnyxAssistantCommon


class MessagingCase(TelnyxAssistantCommon):

    def enable_receipt_transactions(self):
        self.env['base'].flush()
        if hasattr(self, 'registry_enter_test_mode'):
            self.registry_enter_test_mode()
        else:
            self.registry.enter_test_mode(self.env.cr)
            self.addCleanup(self.registry.leave_test_mode)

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
            if path == 'messages':
                # The POST uses number strings. The receipt contains address objects.
                return {'data': deepcopy(row)}
            row.update(kwargs['payload'])
            if path.startswith('ai/assistants/'):
                row['version_id'] = 'v2'
        if isinstance(row, list):
            return {'data': deepcopy(row), 'meta': {'page_number': 1, 'total_pages': 1, 'total_results': len(row)}}
        return {'data': deepcopy(row)}

    def enable(self):
        self.profile.action_review()
        self.profile.action_prepare()
        self.profile.action_connect()


@tagged('post_install', '-at_install')
class TestTelnyxMessagingProfile(MessagingCase):

    def test_submission_cannot_approve_different_whatsapp_text(self):
        template = self.env['connect.telnyx.whatsapp_template'].create({
            'name': 'order_result', 'language': 'en_US', 'body': 'Order accepted.', 'waba_id': self.wa.waba_id})
        result = {'id': 'order-result', 'name': template.name, 'language': template.language,
                  'status': 'APPROVED', 'whatsapp_business_account': {'id': self.wa.waba_id},
                  'components': [{'type': 'BODY', 'text': 'Order cancelled.'}]}
        with patch.object(type(self.settings), '_telnyx_api_request', return_value={'data': result}) as request:
            with self.assertRaises(UserError):
                template.create_in_telnyx()
            request.assert_called_once()
        self.assertEqual(template.status, 'unsubmitted')
        self.assertFalse(template.telnyx_id)
        self.assertEqual(template.body, 'Order accepted.')

    def test_approved_inventory_without_body_cannot_approve_local_draft(self):
        draft = self.env['connect.telnyx.whatsapp_template'].create({
            'name': 'order_result', 'language': 'en_US', 'body': 'Order accepted.', 'waba_id': self.wa.waba_id})
        self.provider['whatsapp/message_templates'] = [{
            'id': 'order-result', 'name': draft.name, 'language': draft.language, 'category': 'UTILITY',
            'status': 'APPROVED', 'whatsapp_business_account': {'id': self.wa.waba_id},
            'components': [{'type': 'FOOTER', 'text': 'Contact our office.'}]}]
        draft.sync()
        self.assertFalse(draft.telnyx_id)
        self.assertEqual(draft.status, 'unsubmitted')
        self.assertEqual(draft.body, 'Order accepted.')

    def test_copy_of_approved_template_does_not_inherit_provider_approval(self):
        templates = self.env['connect.telnyx.whatsapp_template']
        item = {'id': 'order-template', 'template_id': 'meta-order', 'name': 'order_update',
                'language': 'en_US', 'category': 'UTILITY', 'status': 'APPROVED',
                'whatsapp_business_account': {'id': self.wa.waba_id},
                'components': [{'type': 'BODY', 'text': 'Order received.'}]}
        self.provider['whatsapp/message_templates'] = [item]
        templates.sync()
        template = templates.search([('telnyx_id', '=', item['id'])]).ensure_one()
        draft = template.copy()
        item['status'] = 'PAUSED'
        templates.sync()
        self.assertEqual(templates.search([('telnyx_id', '=', item['id'])]), template)
        self.assertEqual(template.status, 'PAUSED')
        self.assertFalse(draft.telnyx_id or draft.template_id)
        self.assertEqual(draft.status, 'unsubmitted')
        draft.body = 'Order dispatched.'
        self.assertEqual(template.body, 'Order received.')

    def test_approved_template_text_follows_sync_and_receipt(self):
        templates = self.env['connect.telnyx.whatsapp_template']
        item = {'id': 'order-template', 'name': 'order_update', 'status': 'APPROVED',
                'language': 'en_US', 'category': 'UTILITY', 'whatsapp_business_account': {'id': self.wa.waba_id},
                'components': [{'type': 'BODY', 'text': 'Order {{1}} confirmed.'}]}
        self.provider['whatsapp/message_templates'] = [item]
        templates.sync()
        template = templates.search([('telnyx_id', '=', item['id'])]).ensure_one()
        with self.assertRaises(UserError):
            template.body = 'Order {{1}} cancelled.'
        self.assertEqual(template.body, 'Order {{1}} confirmed.')
        composer = self.env['connect.telnyx.whatsapp_composer'].create({
            'phone': '+12025550120', 'whatsapp_sender_id': self.wa.id,
            'template_id': template.id, 'template_variables': '{"1": "42"}'})
        composer._onchange_template_variables()
        self.assertEqual(composer.body, 'Order 42 confirmed.')
        item['components'][0]['text'] = 'Order {{1}} shipped.'
        templates.sync()
        with patch.object(type(self.settings), '_get_telnyx_client') as client:
            with self.assertRaises(UserError):
                composer.action_send_whatsapp()
            client.return_value.with_options.return_value.messages.whatsapp.assert_not_called()
        self.assertEqual(composer.body, 'Order 42 confirmed.')
        composer._onchange_template_variables()
        self.assertEqual(composer.body, 'Order 42 shipped.')
        with patch.object(type(self.settings), '_get_telnyx_client') as client:
            send = client.return_value.with_options.return_value.messages.whatsapp
            send.return_value.data = SimpleNamespace(id='shipped-order', errors=[])
            composer.action_send_whatsapp()
            send.assert_called_once()
            self.assertEqual(send.call_args.kwargs['whatsapp_message']['template']['name'], item['name'])
        receipt = self.env['connect.message'].search([('message_sid', '=', 'shipped-order')]).ensure_one()
        self.assertEqual(receipt.body, composer.body)

    def test_outbound_voice_is_bound_before_messaging_assistant_initializes(self):
        self.enable()
        customer = self.env['res.partner'].create({
            'name': 'Voice customer', 'phone': '+12025550144', 'company_id': self.env.company.id})
        line = self.env['connect.telnyx.outgoing_callerid'].create({
            'number': '+12025550145', 'friendly_name': 'Outbound voice'})
        wizard = self.env['connect.telnyx.ai_call_wizard'].create({
            'assistant': self.assistant.id, 'caller_id': line.id, 'to_number': customer.phone})
        sid = 'v3:outbound-voice'
        self.provider['texml/ai_calls/' + self.number_app.sid] = {'call_sid': sid}
        wizard.action_call()
        calls = self.env['connect.call']
        call = calls._telnyx_call_for_sid(sid)
        self.assertTrue(self.assistant._messaging_call_allowed(call))
        self.assertEqual(call.partner, customer)
        self.assertEqual(call.telnyx_call_sid, sid)
        self.assertEqual(calls._telnyx_link_ai_conversation({
            'assistant_id': self.assistant.sid, 'call_control_id': sid,
            'conversation_id': 'voice-chat'}), call)
        self.assertEqual(calls._on_telnyx_call_status({
            'CallSid': sid, 'CallStatus': 'in-progress', 'Direction': 'outbound-api'}), call.id)
        self.assertEqual(self.assistant._voice_tool_call(sid), call)
        self.assertEqual(call.telnyx_ai_conversation_id, 'voice-chat')

    def test_only_connected_dedicated_mms_profile_can_recover_its_own_blocks(self):
        with self.assertRaises(UserError):
            self.profile.action_import_optouts()
        self.enable()
        original = self.carrier

        def provider(method, path, **kwargs):
            if path != 'messaging_optouts':
                return original(method, path, **kwargs)
            self.assertEqual(method, 'GET')
            self.assertEqual(kwargs['params']['filter[messaging_profile_id]'], self.profile.profile_sid)
            return {'data': [{'from': self.number.phone_number, 'to': '+12025550168',
                              'created_at': '2026-03-03T11:00:00Z',
                              'messaging_profile_id': self.profile.profile_sid}],
                    'meta': {'page_size': 250, 'page_number': 1, 'total_pages': 1, 'total_results': 1}}

        self.request.side_effect = provider
        self.profile.action_import_optouts()
        self.assertIn('Added to history 1', self.profile.optout_summary)
        self.assertTrue(self.env['connect.telnyx.sms.consent']._latest(
            '+12025550168', self.profile.profile_sid).blocked)
        with self.assertRaises(AccessError):
            self.profile.write({'optout_checked_at': False})
        self.provider['messaging_profiles/assistant-profile']['ai_assistant_id'] = 'another'
        with self.assertRaises(UserError):
            self.profile.action_import_optouts()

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
            self.number._update_telnyx_number(client)
        client.phone_numbers.update.assert_called_once()
        client.phone_numbers.messaging.update.assert_not_called()

    def _check_missing_inbound_sender(self, linked):
        from ..models.queue_agent import SIGNED_DOMAIN
        from .test_whatsapp_routing import event, inventory, route_fixture

        self.settings.set_param('telnyx_public_key', base64.b64encode(b'a' * 32).decode())
        sender = route_fixture(self.env)
        with patch.object(type(self.settings), '_telnyx_api_request', side_effect=inventory):
            sender.action_check_byon()
        if linked:
            self.profile.whatsapp_id = sender
            self.assertEqual(self.profile.state, 'draft')
        self.assertEqual(sender.byon_status, 'active')
        self.provider['whatsapp/phone_numbers'] = []
        sender.sync()
        self.assertTrue(sender.exists())
        self.assertEqual(sender.byon_status, 'paused')
        if linked:
            self.assertEqual(self.profile.whatsapp_id, sender)
        hook = sender.with_user(self.env.ref('connect.user_connect_webhook')).with_context(
            telnyx_signed_domain=SIGNED_DOMAIN)
        self.assertIn('Reject', hook._byon_event(event(), progress=False))
        self.assertFalse(self.env['connect.channel'].search_count([('sid', '=', event()['CallSid'])]))

    def test_missing_inbound_sender_pauses_with_messaging_draft(self):
        self._check_missing_inbound_sender(True)

    def test_missing_inbound_sender_pauses_without_messaging_draft(self):
        self._check_missing_inbound_sender(False)

    def test_missing_sender_linked_to_a_draft_is_unavailable_until_resynced(self):
        self.assertEqual(self.profile.state, 'draft')
        self.wa.is_default = True
        employee = self._create_connect_user('personal_whatsapp', telnyx_whatsapp_sender_id=self.wa.id)
        composer = self.env['connect.telnyx.whatsapp_composer']
        template = self.env['connect.telnyx.whatsapp_template'].create({
            'name': 'order_status', 'body': 'Order shipped.', 'status': 'APPROVED',
            'waba_id': self.wa.waba_id, 'telnyx_id': 'order-status'})
        wizard = composer.create({'phone': '+12025550120', 'whatsapp_sender_id': self.wa.id,
                                  'template_id': template.id, 'body': template.body})
        self.assertEqual(composer.default_get(['whatsapp_sender_id'])['whatsapp_sender_id'], self.wa.id)
        self.provider['whatsapp/phone_numbers'] = []
        self.wa.sync()
        self.assertEqual(self.profile.whatsapp_id, self.wa)
        self.assertFalse(self.wa.search([('number', '=', self.wa.number)]))
        self.assertNotEqual(self.wa.get_default_sender(employee), self.wa)
        self.assertNotEqual(composer.default_get(['whatsapp_sender_id']).get('whatsapp_sender_id'), self.wa.id)
        with patch.object(type(self.settings), '_get_telnyx_client') as client:
            with self.assertRaises(UserError):
                wizard.action_send_whatsapp()
            client.return_value.with_options.return_value.messages.whatsapp.assert_not_called()
        self.provider['whatsapp/phone_numbers'] = [self.provider['whatsapp/phone_numbers/' + self.wa.number]]
        self.provider['whatsapp/phone_numbers/' + self.wa.number + '/profile'] = {}
        self.wa.sync()
        self.assertEqual(self.wa.search([('number', '=', self.wa.number)]), self.wa)

    def test_missing_sender_sync_keeps_link_and_rechecks_status(self):
        self.enable()
        self.provider['whatsapp/phone_numbers'] = []
        self.wa.sync()
        self.assertTrue(self.wa.exists())
        self.provider['whatsapp/phone_numbers/' + self.wa.number]['enabled'] = False
        with self.assertRaises(UserError):
            self.profile.action_review()
        self.provider['messaging/rcs/agents'] = []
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

    def test_draft_profile_does_not_block_the_first_push(self):
        self.assistant.with_context(skip_telnyx_ai_sync=True).sid = False
        self.request.reset_mock()
        self.assistant._before_assistant_sync()
        self.request.assert_not_called()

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


@tagged('post_install', '-at_install')
class TestTelnyxWhatsAppStart(MessagingCase):

    def setUp(self):
        super().setUp()
        self.enable()
        self.wizard = self.env['connect.telnyx.whatsapp_composer'].create({
            'ai_profile_id': self.profile.id, 'whatsapp_sender_id': self.wa.id,
            'phone': '+12025550088', 'body': 'Confirm the afternoon appointment.',
            'ai_opt_in': True,
        })
        self.template = self.env['connect.telnyx.whatsapp_template'].create({
            'name': 'workshop_appointment', 'language': 'en_US', 'status': 'APPROVED',
            'waba_id': self.wa.waba_id, 'telnyx_id': 'template-whatsapp',
        })
        self.path = 'ai/assistants/assistant-test/chat/whatsapp'
        self.enable_receipt_transactions()
        self.provider[self.path] = {'message_id': 'start-id', 'conversation_id': 'native-chat-id'}
        self.writes.clear()

    def test_submit_once_without_logging_instructions(self):
        self.wizard.action_start_assistant()
        self.assertEqual(len(self.writes), 1)
        method, path, body = self.writes[0]
        self.assertEqual((method, path), ('POST', self.path))
        self.assertEqual(body['from'], self.wa.number)
        self.assertEqual(body['to'], self.wizard.phone)
        self.assertEqual(body['content'], self.wizard.body)
        self.assertEqual(self.request.call_args.kwargs['idempotency_key'],
                         body['conversation_metadata']['odoo_request'])
        receipt = self.env['connect.message'].search([('message_sid', '=', 'start-id')])
        self.assertEqual(receipt.telnyx_whatsapp_conversation, 'native-chat-id')
        self.assertEqual(receipt.sudo().telnyx_sms_profile_sid, self.profile.profile_sid)
        payload = {'id': 'start-id', 'type': 'WHATSAPP', 'messaging_profile_id': 'other',
                   'to': [{'phone_number': self.wizard.phone, 'status': 'delivered'}]}
        event = {'data': {'event_type': 'message.finalized', 'payload': payload}}
        self.env['connect.message']._telnyx_receive(event)
        self.assertEqual(receipt.status, 'sent')
        payload['messaging_profile_id'] = self.profile.profile_sid
        payload['to'][0]['status'] = 'delivery_failed'
        self.env['connect.message']._telnyx_receive(event)
        self.assertEqual(receipt.status, 'failed')
        self.assertNotIn(self.wizard.body, receipt.body)
        self.assertEqual(receipt.telnyx_whatsapp_company, self.env.company)
        with self.assertRaises(UserError):
            self.wizard.action_start_assistant()
        self.assertEqual(len(self.writes), 1)

    def test_missing_permission_or_template_is_not_a_send(self):
        self.wizard.ai_opt_in = False
        with self.assertRaises(UserError):
            self.wizard.action_start_assistant()
        self.wizard.ai_opt_in = True
        self.template.status = 'PENDING'
        with self.assertRaises(UserError):
            self.wizard.action_start_assistant()
        with self.assertRaises(UserError):
            self.wizard.action_send_whatsapp()
        self.assertFalse(self.writes)

    def test_missing_receipt_requires_review_without_repeating_send(self):
        self.provider[self.path].pop('conversation_id')
        result = self.wizard.action_start_assistant()
        self.assertEqual(result['params']['type'], 'warning')
        receipt = self.env['connect.message'].search([('telnyx_whatsapp_request', '!=', False),
                                                      ('to_number', '=', self.wizard.phone)])
        self.assertEqual(receipt.status, 'unconfirmed')
        with self.assertRaises(UserError):
            self.wizard.action_start_assistant()
        self.assertEqual(len(self.writes), 1)

    def test_singular_error_does_not_confirm_a_template(self):
        self.provider[self.path]['error'] = 'Needs review'
        result = self.wizard.action_start_assistant()
        self.assertEqual(result['params']['type'], 'warning')
        receipt = self.env['connect.message'].sudo().search([
            ('telnyx_whatsapp_request', '!=', False), ('to_number', '=', self.wizard.phone)])
        self.assertFalse(receipt.message_sid)
        self.assertEqual(receipt.status, 'unconfirmed')

    def test_error_alongside_identifiers_does_not_confirm_a_template(self):
        self.provider[self.path]['errors'] = [{'title': 'Needs review'}]
        result = self.wizard.action_start_assistant()
        self.assertEqual(result['params']['type'], 'warning')
        receipt = self.env['connect.message'].sudo().search([
            ('telnyx_whatsapp_request', '!=', False), ('to_number', '=', self.wizard.phone)])
        self.assertEqual(receipt.status, 'unconfirmed')
        self.assertFalse(receipt.message_sid)

    def test_profile_and_assistant_are_checked_on_every_initiation(self):
        self.provider['messaging_profiles/assistant-profile']['ai_assistant_id'] = 'another-assistant'
        with self.assertRaises(UserError):
            self.wizard.action_start_assistant()
        self.assertFalse(self.writes)

    def test_template_cannot_claim_calendar_receipt(self):
        messages = self.env['connect.message'].sudo()
        with patch.object(type(messages), '_pending_delivery_target', return_value=(self.wizard.phone, False)):
            result = self.wizard.action_start_assistant()
        self.assertEqual(result['params']['type'], 'warning')
        self.assertFalse(messages.search([('message_sid', '=', 'start-id')]))
        self.assertEqual(len(self.writes), 1)

    def test_existing_template_receipt_is_not_claimed_for_another_request(self):
        self.wizard.action_start_assistant()
        message = self.env['connect.message'].sudo().search([('message_sid', '=', 'start-id')])
        self.assertTrue(message)
        with self.assertRaises(UserError):
            message._confirm_chat_receipt(self.env.company.id, message.id, 'other', 'new-id', conversation='other')
        self.assertEqual(message.message_sid, 'start-id')
        self.assertEqual(message.telnyx_whatsapp_conversation, 'native-chat-id')
        self.assertEqual(len(self.writes), 1)


@tagged('post_install', '-at_install')
class TestTelnyxDedicatedMessages(MessagingCase):

    def setUp(self):
        super().setUp()
        self.enable()
        self.messages = self.env['connect.message'].with_user(self.env.ref('connect.user_connect_webhook'))
        self.event = {'id': 'private-chat-1', 'type': 'RCS', 'body': {'text': 'Private question'},
                      'from': {'phone_number': '+12025550063'}, 'to': [{'agent_id': self.rcs.agent_id}]}

    def test_inbound_chat_never_resolves_a_contact_or_creates_a_shared_message(self):
        with patch.object(type(self.env['res.partner']), 'get_partner_by_number') as lookup:
            for payload in (self.event,
                            dict(self.event, type='WHATSAPP', to=[{'phone_number': self.wa.number}]),
                            dict(self.event, messaging_profile_id=self.profile.profile_sid, to=[])):
                self.messages._telnyx_receive({'data': {'event_type': 'message.received', 'payload': payload}})
            lookup.assert_not_called()
        self.assertFalse(self.messages.sudo().search_count([('message_sid', '=', self.event['id'])]))

    def test_other_rcs_senders_keep_the_agent_address_and_nested_text(self):
        payload = dict(self.event, to=[{'agent_id': 'other-agent'}])
        self.assertFalse(self.profile._owns_inbound_chat(payload))
        vals = self.messages._telnyx_message_values(payload)
        self.assertEqual((vals['to_number'], vals['body']), ('other-agent', 'Private question'))
        self.assertFalse(self.profile._owns_inbound_chat(dict(self.event, type='MMS')))
        self.profile.action_disconnect()
        self.assertFalse(self.profile._owns_inbound_chat(self.event))

    def test_active_senders_are_reserved_for_controlled_handover(self):
        with patch.object(type(self.settings), '_get_telnyx_client') as client:
            for send in (self.wa.send_whatsapp, self.rcs.send_rcs):
                with self.assertRaisesRegex(UserError, 'reserved'):
                    send('+12025550063', 'Do not send')
            client.assert_not_called()

    def test_incomplete_delivery_event_cannot_update_an_unconfirmed_receipt(self):
        rec = self.messages.sudo().create({'status': 'unconfirmed', 'from_number': self.wa.number,
                                          'to_number': '+12025550063', 'message_type': 'RCS'})
        for target in ([{'status': 'delivered'}], {'status': 'delivered'}):
            self.messages._telnyx_receive({'data': {'event_type': 'message.finalized',
                                                   'payload': {'to': target}}})
        self.assertEqual(rec.status, 'unconfirmed')
