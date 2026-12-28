# -*- coding: utf-8 -*-
import json
from unittest.mock import patch

from odoo.tests import tagged
from odoo.exceptions import AccessError, ValidationError, UserError

from odoo.addons.connect.models.settings import Settings as CoreSettings

from .common import BirdTestCommon, BirdApiMock, patch_bird_request

# Live response of POST /v1/sms/messages (trimmed).
SMS_SEND_RESPONSE = {
    'id': 'sms_01kxb21qw0e9kr9hg9h609ba2n',
    'status': 'accepted',
    'direction': 'outbound',
    'from': '30300',
    'to': '+15005550006',
    'text': '123456 is your verification code. Do not share it.',
    'category': 'authentication',
    'last_error': None,
}

# Response of POST /v1/whatsapp/messages as published by Bird (trimmed).
WA_SEND_RESPONSE = {
    'id': 'wam_01kxb23s0jf9erh6cjnn9af04n',
    'status': 'accepted',
    'direction': 'outbound',
    'from': {'phone_number': '+13124495569'},
    'to': {'phone_number': '+15005550006'},
    'template': {'slug': 'bird_otp', 'language': 'en',
                 'category': 'authentication', 'components': []},
    'last_error': None,
}


@tagged('at_install', '-post_install')
class TestBirdMessageSend(BirdTestCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.sms_number = cls._make_number('+15550001', 'sms',
                                          is_default=True)
        cls.connect_user = cls._create_connect_user(
            'bird_sender', message_provider='bird',
            bird_message_number=cls.sms_number.id)
        cls.Message = cls.env['connect.message'].with_user(
            cls.connect_user.user)

    def test_send_sms_payload_and_ledger(self):
        mock = BirdApiMock(default=dict(SMS_SEND_RESPONSE, id='msg-out-1'))
        with patch_bird_request(mock):
            self.Message.send('+31612345678', 'Hi from Odoo')
        calls = mock.calls_to('POST', '/sms/messages')
        self.assertEqual(len(calls), 1)
        payload = calls[0]['payload']
        self.assertEqual(payload['to'], '+31612345678')
        self.assertEqual(payload['from'], '+15550001')
        self.assertEqual(payload['text'], 'Hi from Odoo')
        self.assertEqual(payload['category'], 'transactional')
        message = self.env['connect.message'].search(
            [('bird_message_id', '=', 'msg-out-1')])
        self.assertEqual(message.status, 'sent')
        self.assertEqual(message.direction, 'outgoing')
        # The rendered text and actual sender come from the response.
        self.assertEqual(message.from_number, '30300')
        self.assertEqual(
            message.body,
            '123456 is your verification code. Do not share it.')
        self.assertEqual(message.message_type, 'sms')
        self.assertEqual(message.sender_user, self.connect_user.user)

    def test_send_without_configured_number(self):
        # Nobody chose between the two numbers. Bird decides or refuses.
        self.connect_user.bird_message_number = False
        self.sms_number.is_default = False
        self._make_number('+15550002', 'sms')
        mock = BirdApiMock(default=dict(SMS_SEND_RESPONSE, id='msg-out-nf'))
        with patch_bird_request(mock):
            self.Message.send('+31612345678', 'No sender configured')
        payload = mock.calls_to('POST', '/sms/messages')[0]['payload']
        self.assertNotIn('from', payload)
        message = self.env['connect.message'].search(
            [('bird_message_id', '=', 'msg-out-nf')])
        self.assertEqual(message.from_number, '30300')

    def test_only_sms_number_needs_no_default_mark(self):
        # Bird refuses free text without a sender.
        self.connect_user.bird_message_number = False
        self.sms_number.is_default = False
        self._make_number('+15550002', 'voice')
        mock = BirdApiMock(default=dict(SMS_SEND_RESPONSE, id='msg-out-only'))
        with patch_bird_request(mock):
            self.Message.send('+31612345678', 'One number')
        self.assertEqual(mock.calls[0]['payload']['from'], '+15550001')

    def test_send_api_error_surfaces(self):
        # _bird_request raises (e.g. "Free-form SMS is not yet generally
        # available"): the error must reach the user.
        def gated(payload, params):
            raise ValidationError(
                'Bird API error: Free-form SMS is not yet generally '
                'available. Send a predefined template instead. (403)')

        mock = BirdApiMock({('POST', '/sms/messages'): gated})
        with patch_bird_request(mock):
            with self.assertRaises(ValidationError):
                self.Message.send('+31612345678', 'Nope')

    def test_send_dispatch_falls_through(self):
        # Another provider key resolves: the chain must end in the core
        # terminal UserError, Bird must not handle the message.
        mock = BirdApiMock(default=SMS_SEND_RESPONSE)
        with patch_bird_request(mock), \
                patch.object(CoreSettings, '_get_message_provider',
                             return_value='other-provider'):
            with self.assertRaises(UserError):
                self.Message.send('+31612345678', 'Wrong provider')
        self.assertEqual(mock.calls, [])

    def test_send_sms_template(self):
        template = self.env['connect.bird.message_template'].create({
            'sid': 'smt_6w8134jzjbadbteeca4p9e0dtm',
            'product': 'sms',
            'name': 'bird_otp_verification',
            'locale': 'en',
            'status': 'active',
            'variables': json.dumps([
                {'key': 'code', 'type': 'code', 'required': True}]),
            'body_preview': '{{ code }} is your verification code.',
        })
        mock = BirdApiMock(default=dict(SMS_SEND_RESPONSE, id='msg-tpl-sms'))
        with patch_bird_request(mock):
            self.Message.send_bird_template(
                '+31612345678', template, params={'code': '123456'})
        payload = mock.calls_to('POST', '/sms/messages')[0]['payload']
        self.assertEqual(payload['template'], {
            'id': 'smt_6w8134jzjbadbteeca4p9e0dtm',
            'language': 'en',
            'parameters': {'code': '123456'},
        })
        message = self.env['connect.message'].search(
            [('bird_message_id', '=', 'msg-tpl-sms')])
        self.assertEqual(message.message_type, 'sms')
        # Rendered text from the response is stored as the body.
        self.assertEqual(
            message.body,
            '123456 is your verification code. Do not share it.')

    def test_send_whatsapp_template(self):
        template = self.env['connect.bird.message_template'].create({
            'sid': 'wa:bird_otp:en',
            'product': 'whatsapp',
            'name': 'bird_otp',
            'locale': 'en',
            'status': 'approved',
            'variables': json.dumps([
                {'key': '1', 'type': 'text', 'required': True}]),
            'body_preview': '*{{1}}* is your verification code.',
        })
        mock = BirdApiMock(default=dict(WA_SEND_RESPONSE, id='msg-tpl-wa'))
        with patch_bird_request(mock):
            self.Message.send_bird_template(
                '+31612345678', template, params={'1': '123456'})
        payload = mock.calls_to('POST', '/whatsapp/messages')[0]['payload']
        self.assertEqual(payload['to'], '+31612345678')
        self.assertEqual(payload['template'], {
            'slug': 'bird_otp',
            'language': 'en',
            'parameters': {'1': '123456'},
        })
        message = self.env['connect.message'].search(
            [('bird_message_id', '=', 'msg-tpl-wa')])
        self.assertEqual(message.message_type, 'WhatsApp')
        # The WhatsApp sender comes from the response.
        self.assertEqual(message.from_number, '+13124495569')

    def test_send_explicit_sender(self):
        other = self._make_number('+15550002', 'sms')
        mock = BirdApiMock(default=dict(SMS_SEND_RESPONSE, id='msg-out-3',
                                        **{'from': '+15550002'}))
        with patch_bird_request(mock):
            self.Message.send(
                '+31612345678', 'Explicit', outgoing_callerid='+15550002')
        payload = mock.calls_to('POST', '/sms/messages')[0]['payload']
        self.assertEqual(payload['from'], '+15550002')
        message = self.env['connect.message'].search(
            [('bird_message_id', '=', 'msg-out-3')])
        self.assertEqual(message.bird_number, other)

    def test_target_access_before_send(self):
        mock = BirdApiMock(default=SMS_SEND_RESPONSE)
        with patch_bird_request(mock), self.assertRaises(AccessError):
            self.Message.send_bird(
                '+31612345678', 'Restricted', res_model='connect.settings',
                res_id=self.settings.id)
        self.assertFalse(mock.calls)

    def test_composer_only_shows_the_active_sms_provider(self):
        wizard = self.env['sms.composer'].with_user(self.connect_user.user)
        initial = wizard.with_context(default_composition_mode='comment', default_res_model='res.partner')
        spec = {name: {} for name in ('composition_mode', 'res_model', 'bird_can_send_sms')}
        self.assertTrue(initial.onchange({}, [], spec)['value']['bird_can_send_sms'])
        self.assertIn(self.sms_number.number, dict(wizard._list_all_numbers()))
        with patch.object(CoreSettings, '_get_message_provider', return_value='another-provider'):
            self.assertFalse(wizard.new({}).bird_can_send_sms)
            self.assertNotIn(self.sms_number.number, dict(wizard._list_all_numbers()))
        with patch.object(CoreSettings, '_get_message_provider', side_effect=UserError('Choose a provider')):
            self.assertFalse(wizard.new({}).bird_can_send_sms)
            self.assertEqual(wizard._list_all_numbers(), [])

    def test_composer_prefers_corrected_number(self):
        partner = self.env['res.partner'].create({
            'name': 'Bird SMS', 'phone': '+14155550100'})
        wizard = self.env['sms.composer'].with_user(self.connect_user.user).new({
            'composition_mode': 'comment',
            'res_model': 'res.partner', 'res_id': partner.id,
            'recipient_single_number_itf': '+14155550101', 'body': 'Test',
        })
        with patch.object(type(self.Message), 'send') as send:
            wizard._action_send_sms()
        self.assertEqual(send.call_args.args[0], '+14155550101')

    def test_mass_composer_delegates_to_odoo(self):
        wizard = self.env['sms.composer'].with_user(self.connect_user.user).new({
            'composition_mode': 'mass', 'res_model': 'res.partner',
            'res_ids': '[]', 'body': 'Test',
        })
        with patch.object(type(wizard), '_action_send_sms_mass') as mass:
            wizard._action_send_sms()
        mass.assert_called_once()

    def test_sms_template_contact_action(self):
        template = self.env['connect.bird.message_template'].create({
            'sid': 'smt_contact', 'product': 'sms', 'name': 'notice',
            'status': 'active', 'variables': '[{"key":"name"}]',
        })
        wizard = self.env['connect.bird.whatsapp_composer'].with_user(
            self.connect_user.user).with_context(default_product='sms').create({
                'phone': '+14155550101', 'template_id': template.id,
                'template_variables': '{"name":"Sam"}',
            })
        mock = BirdApiMock(default=SMS_SEND_RESPONSE)
        with patch_bird_request(mock):
            wizard.action_send_whatsapp()
        self.assertEqual(mock.calls[0]['path'], '/sms/messages')
        self.assertEqual(mock.calls[0]['payload']['template'], {
            'id': 'smt_contact', 'parameters': {'name': 'Sam'}})

    def test_contact_actions_need_the_connect_group(self):
        for name in ('action_bird_whatsapp_composer', 'action_bird_sms_template_composer'):
            self.assertEqual(self.env.ref('connect_bird.' + name).groups_id,
                             self.env.ref('connect.group_user'))

    def test_whatsapp_template_retry_keeps_channel_language_and_values(self):
        number = self._make_number('+13124495569', 'whatsapp')
        template = self.env['connect.bird.message_template'].create({
            'sid': 'wa:notice:de', 'product': 'whatsapp', 'name': 'notice',
            'locale': 'de', 'status': 'approved',
        })
        mock = BirdApiMock(default=dict(WA_SEND_RESPONSE, id='wam_first'))
        params = {str(i): str(i) for i in range(10, 0, -1)}
        with patch_bird_request(mock):
            message = self.Message.send_bird_template(
                '+14155550101', template, params=params, outgoing_callerid=number)
            message.status = 'failed'
            mock.default = dict(WA_SEND_RESPONSE, id='wam_retry')
            message.with_user(self.connect_user.user).action_retry()
        self.assertEqual(len(mock.calls_to('POST', '/whatsapp/messages')), 2)
        payload = mock.calls[0]['payload']
        self.assertEqual(payload, mock.calls[1]['payload'])
        self.assertEqual(payload['from'], number.number)
        self.assertEqual(payload['template']['language'], 'de')
        self.assertEqual(payload['template']['parameters'], params)

    def test_shared_sender_retry(self):
        self.connect_user.bird_message_number = False
        self.sms_number.is_default = False
        self._make_number('+15550002', 'sms')
        mock = BirdApiMock(default=dict(SMS_SEND_RESPONSE, id='sms_first'))
        with patch_bird_request(mock):
            message = self.Message.send_bird('+14155550101', 'Hi')
            message.status = 'failed'
            self.sms_number.is_default = True
            mock.default = dict(SMS_SEND_RESPONSE, id='sms_retry')
            message.with_user(self.connect_user.user).action_retry()
        self.assertEqual(len(mock.calls), 2)
        self.assertNotIn('from', mock.calls[1]['payload'])

    def test_note_is_posted(self):
        partner = self.env['res.partner'].create({'name': 'Bird note'})
        mock = BirdApiMock(default=dict(SMS_SEND_RESPONSE, id='sms_posted'))
        with patch_bird_request(mock):
            self.env['connect.message'].send_bird(
                '+14155550101', 'Hi', res_model='res.partner', res_id=partner.id)
        note = self.env['mail.message'].search([
            ('model', '=', 'res.partner'), ('res_id', '=', partner.id),
            ('message_type', '=', 'sms')])
        self.assertIn(SMS_SEND_RESPONSE['text'], note.body)
        notification = self.env['mail.notification'].search([
            ('mail_message_id', '=', note.id), ('notification_type', '=', 'sms')])
        self.assertEqual(notification.sms_number, '30300')

    def test_failed_note_keeps_sent_message(self):
        partner = self.env['res.partner'].create({'name': 'Bird note'})
        mock = BirdApiMock(default=dict(SMS_SEND_RESPONSE, id='sms_note'))
        with patch_bird_request(mock), \
                patch.object(type(self.Message), '_post_bird_note', autospec=True,
                             side_effect=ValueError('note')), \
                self.assertLogs('odoo.addons.connect_bird.models.message', 'ERROR'):
            message = self.env['connect.message'].send_bird(
                '+14155550101', 'Hi', res_model='res.partner', res_id=partner.id)
        self.assertEqual(message.bird_message_id, 'sms_note')

    def test_recipient_is_normalized(self):
        mock = BirdApiMock(default=dict(SMS_SEND_RESPONSE, id='sms_spaces'))
        with patch_bird_request(mock):
            message = self.Message.send_bird('+31 6 1234 5678', 'Hi')
        self.assertEqual(mock.calls[0]['payload']['to'], '+31612345678')
        self.assertEqual(message.to_number, '+31612345678')

    def test_default_sender_needs_the_channel(self):
        whatsapp = self._make_number('+13124495569', 'whatsapp')
        self.connect_user.bird_message_number = whatsapp
        mock = BirdApiMock(default=dict(SMS_SEND_RESPONSE, id='sms_capable'))
        with patch_bird_request(mock):
            self.Message.send_bird('+14155550101', 'Hi')
        self.assertEqual(mock.calls[0]['payload']['from'], self.sms_number.number)

    def test_template_values(self):
        template = self.env['connect.bird.message_template'].create({
            'sid': 'wa:greeting:en', 'product': 'whatsapp', 'name': 'greeting',
            'locale': 'en', 'status': 'approved',
            'variables': '[{"key": "first_name", "required": true},'
                         ' {"key": "header_url", "required": false}]',
        })
        wizard = self.env['connect.bird.whatsapp_composer'].with_user(
            self.connect_user.user).create({
                'phone': '+14155550101', 'template_id': template.id,
                'number_id': False,
                'template_variables': '{"first_name": null, "header_url": ""}',
            })
        mock = BirdApiMock(default=dict(WA_SEND_RESPONSE, id='wam_greeting'))
        with patch_bird_request(mock):
            with self.assertRaises(ValidationError):
                wizard.action_send_whatsapp()
            self.assertFalse(mock.calls)
            wizard.template_variables = '{"first_name": "Sam", "header_url": ""}'
            wizard.action_send_whatsapp()
        self.assertEqual(
            mock.calls[0]['payload']['template']['parameters'], {'first_name': 'Sam'})

    def test_built_in_template_selects_its_sender(self):
        template = self.env['connect.bird.message_template'].create({
            'sid': 'smt_system', 'product': 'sms', 'name': 'bird_notice',
            'status': 'active', 'scope': 'system',
        })
        mock = BirdApiMock(default=dict(SMS_SEND_RESPONSE, id='sms_system'))
        with patch_bird_request(mock):
            message = self.Message.send_bird_template(
                '+14155550101', template, outgoing_callerid=self.sms_number)
        self.assertNotIn('from', mock.calls[0]['payload'])
        self.assertEqual(message.from_number, '30300')

    def test_retry_with_removed_target_model(self):
        message = self.env['connect.message'].sudo().create({
            'bird_message_id': 'sms_orphan', 'message_type': 'sms',
            'from_number': self.sms_number.number, 'to_number': '+14155550101',
            'sender_user': self.connect_user.user.id, 'status': 'failed',
            'res_model': 'connect.removed.model', 'res_id': 1,
        })
        mock = BirdApiMock(default=SMS_SEND_RESPONSE)
        with patch_bird_request(mock), self.assertRaises(ValidationError):
            message.with_user(self.connect_user.user).action_retry()
        self.assertFalse(mock.calls)

    def test_national_recipient_uses_the_country_of_the_contact(self):
        self.env.company.country_id = self.env.ref('base.fr')
        abroad, local = self.env['res.partner'].create([
            {'name': 'Bird NL', 'country_id': self.env.ref('base.nl').id},
            {'name': 'Bird without country', 'country_id': False}])
        for partner, sent in ((abroad, '+31612345678'), (local, '+33612345678')):
            mock = BirdApiMock(default=dict(SMS_SEND_RESPONSE, id='sms_%s' % partner.id))
            with patch_bird_request(mock):
                self.env['connect.message'].send_bird(
                    '06 12345678', 'Hi', res_model='res.partner', res_id=partner.id)
            self.assertEqual(mock.calls[0]['payload']['to'], sent)
