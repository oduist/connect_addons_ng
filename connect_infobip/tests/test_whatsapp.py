from unittest.mock import patch

from odoo.exceptions import ValidationError
from odoo.tests import new_test_user, tagged
from odoo.tools.safe_eval import safe_eval

from .common import InfobipTestCommon


@tagged('at_install', '-post_install')
class TestInfobipWhatsApp(InfobipTestCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.first, cls.second = cls.env['connect.infobip.whatsapp_sender'].create([
            {'number': '+15550001111'}, {'number': '+15550002222'}])
        cls.Template = cls.env['connect.infobip.whatsapp_template']
        cls.first_template, cls.second_template = cls.Template.create([
            {'name': 'hello', 'sender_id': sender.id, 'status': 'APPROVED',
             'infobip_id': 'template-%s' % sender.id}
            for sender in (cls.first, cls.second)
        ])

    def test_failed_sender_keeps_templates(self):
        def fetch(method, path):
            if self.first.number.lstrip('+') in path:
                raise ValidationError('Unavailable')
            return {'templates': []}

        with patch.object(type(self.settings), '_infobip_api_request', side_effect=fetch):
            self.Template.sync()
        self.assertTrue(self.first_template.exists())
        self.assertFalse(self.second_template.exists())

    def test_excluded_sender_survives_sync(self):
        self.first.no_sync = True
        with patch.object(type(self.settings), '_infobip_api_request',
                          return_value={'senders': []}):
            self.first.sync()
        self.assertTrue(self.first.exists())
        self.assertTrue(self.first_template.exists())
        self.assertFalse(self.second.exists())

    def test_sender_window_and_approved_template_are_independent(self):
        recipient = '+15550003333'
        self.env['connect.message'].create({
            'message_type': 'WhatsApp', 'status': 'received',
            'from_number': recipient, 'to_number': self.first.number,
        })
        self.first._check_conversation_window(recipient)
        with self.assertRaises(ValidationError):
            self.second._check_conversation_window(recipient)
        with patch.object(type(self.settings), '_infobip_api_request') as request:
            with self.assertRaises(ValidationError):
                self.second.send_whatsapp(recipient, 'hello', template=self.first_template)
            request.assert_not_called()

    def _composer(self, **values):
        return self.env['connect.infobip.whatsapp_composer'].create({
            'whatsapp_sender_id': self.first.id, 'phone': '+1 555 000-3333',
            'template_id': self.first_template.id, **values})

    def test_placeholders_are_sent_by_number(self):
        self.first_template.body = 'Hi {{2}}, order {{1}}'
        composer = self._composer(template_variables='{"1": "SO1", "2": "Ann"}')
        with patch.object(type(self.settings), '_infobip_api_request', autospec=True, return_value={
                'messages': [{'messageId': 'wa-1', 'status': {'groupName': 'PENDING'}}]}) as request:
            composer.action_send_whatsapp()
        # autospec passes the settings record first.
        payload = request.call_args.args[3]['messages'][0]
        self.assertEqual(payload['to'], '15550003333')
        self.assertEqual(
            payload['content']['templateData']['body']['placeholders'], ['SO1', 'Ann'])
        message = self.env['connect.message'].search([('message_sid', '=', 'wa-1')])
        self.assertEqual(message.body, 'Hi Ann, order SO1')
        self.assertEqual(message.to_number, '+15550003333')

    def test_incomplete_or_invalid_variables_are_not_sent(self):
        self.first_template.write({'body': 'Hi {{1}}', 'variables': '{"1": "Sample"}'})
        with patch.object(type(self.settings), '_infobip_api_request', autospec=True) as request:
            for variables in (False, '{"1": ""}', '["Ann"]', '{"1": '):
                with self.assertRaises(ValidationError):
                    self._composer(template_variables=variables).action_send_whatsapp()
            request.assert_not_called()

    def test_rejected_message_is_recorded_as_failed(self):
        with patch.object(type(self.settings), '_infobip_api_request', autospec=True, return_value={
                'messages': [{'messageId': 'wa-1', 'status': {
                    'groupName': 'REJECTED', 'id': 6, 'description': 'Forbidden'}}]}):
            message = self.first.send_whatsapp(
                '+15550003333', 'hello', template=self.first_template)
        self.assertEqual((message.status, message.has_error), ('rejected', True))

    def test_reply_uses_the_number_the_customer_wrote_to(self):
        self.first.is_default = True
        values = self.env['connect.infobip.whatsapp_composer'].with_context(
            infobip_reply_number=self.second.number).default_get(['whatsapp_sender_id'])
        self.assertEqual(values['whatsapp_sender_id'], self.second.id)

    def test_reply_never_falls_back_to_another_sender(self):
        self.first.is_default = True
        self.second.no_sync = True
        Composer = self.env['connect.infobip.whatsapp_composer']
        values = Composer.with_context(
            infobip_reply_number=self.second.number).default_get(['whatsapp_sender_id'])
        self.assertEqual(values['whatsapp_sender_id'], self.second.id)
        values = Composer.with_context(
            infobip_reply_number='+15550009999').default_get(['whatsapp_sender_id'])
        self.assertFalse(values.get('whatsapp_sender_id'))

    def test_sender_excluded_from_sync_can_be_selected(self):
        self.second.write({'no_sync': True, 'is_default': True})
        Composer = self.env['connect.infobip.whatsapp_composer']
        values = Composer.default_get(['whatsapp_sender_id'])
        self.assertEqual(values['whatsapp_sender_id'], self.second.id)
        # The list must offer the sender that the composer selects itself.
        domain = safe_eval(Composer.fields_get(
            ['whatsapp_sender_id'])['whatsapp_sender_id'].get('domain') or '[]')
        self.assertIn(self.second, self.second.search(domain))

    def test_ledger_message_selects_its_own_sender(self):
        self.first.is_default = True
        message = self.env['connect.message'].sudo().create({
            'message_type': 'WhatsApp', 'status': 'received',
            'from_number': '+15550003333', 'to_number': self.second.number})
        values = self.env['connect.infobip.whatsapp_composer'].with_context(
            active_model='connect.message', active_id=message.id,
            default_phone=message.from_number).default_get(['whatsapp_sender_id'])
        self.assertEqual(values['whatsapp_sender_id'], self.second.id)

    def test_national_number_uses_the_country_of_the_record(self):
        self.env.company.country_id = self.env.ref('base.us')
        partner = self.env['res.partner'].create({
            'name': 'Customer', 'country_id': self.env.ref('base.uk').id})
        values = self.env['connect.infobip.whatsapp_composer'].with_context(
            active_model='res.partner', active_id=partner.id,
            default_phone='020 7946 0018').default_get(['phone'])
        self.assertEqual(values['phone'], '+442079460018')
        # Only contacts have _phone_format in Odoo 16.
        user = new_test_user(self.env, login='ib_uk', country_id=self.env.ref('base.uk').id)
        for record, number, expected in (
                (user, '020 7946 0018', '+442079460018'),
                (self.first, '(202) 555-0123', '+12025550123')):
            values = self.env['connect.infobip.whatsapp_composer'].with_context(
                active_model=record._name, active_id=record.id,
                default_phone=number).default_get(['phone'])
            self.assertEqual(values['phone'], expected)

    def test_copied_template_can_be_submitted(self):
        copy = self.first_template.copy({'name': 'hello_again'})
        self.assertFalse(copy.infobip_id)
        self.assertEqual(copy.status, 'unsubmitted')

    def test_template_sync_reports_failed_senders(self):
        with patch.object(type(self.settings), '_infobip_api_request', autospec=True,
                          side_effect=ValidationError('Unavailable')), \
                patch.object(type(self.settings), 'connect_notify', autospec=True) as notify:
            self.Template.sync()
        # autospec passes the settings record first.
        self.assertIn(self.first.number, notify.call_args.args[1])

    def test_unlisted_review_status_does_not_lose_the_submission(self):
        template = self.Template.create({
            'name': 'new_template', 'sender_id': self.first.id, 'body': 'Hello'})
        with patch.object(type(self.settings), '_infobip_api_request', autospec=True,
                          return_value={'id': 77, 'status': 'IN_APPEAL'}):
            template.create_in_infobip()
        self.assertEqual((template.infobip_id, template.status), ('77', 'PENDING'))

    def test_recipient_is_stored_in_international_form(self):
        with patch.object(type(self.settings), '_infobip_api_request', autospec=True,
                          return_value={'messages': [{'messageId': 'wa-1'}]}) as request:
            message = self.first.send_whatsapp(
                '1 (555) 000-3333', 'hello', template=self.first_template)
            self.assertEqual(message.to_number, '+15550003333')
            message = self.first.send_whatsapp(
                '\u202a+1 555 000 3333\u202c', 'hello', template=self.first_template)
            self.assertEqual(message.to_number, '+15550003333')
            request.reset_mock()
            with self.assertRaises(ValidationError):
                self.first.send_whatsapp('020 7946 0018', 'hello', template=self.first_template)
            request.assert_not_called()
