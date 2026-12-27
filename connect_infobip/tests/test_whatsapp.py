from unittest.mock import patch

from odoo.exceptions import ValidationError
from odoo.tests import tagged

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
