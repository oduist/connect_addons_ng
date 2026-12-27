from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from odoo.addons.connect.system_parameters import set_system_param
from odoo import fields
from odoo.exceptions import ValidationError
from odoo.tests import tagged

from .common import TwilioTestCommon


@tagged('at_install', '-post_install')
class TestMessageEvents(TwilioTestCommon):
    def setUp(self):
        super().setUp()
        self.settings = self.env['connect.settings'].sudo()
        set_system_param(self.env, 'connect.api_url', 'https://messages.example.org/')
        self.settings.invalidate_model(['api_url'])
        self.settings.set_param('account_sid', 'ACtest')
        self.messages = self.env['connect.message']
        self.events = self.env['connect.twilio.message.event']
        self.permissions = self.env['connect.twilio.whatsapp.permission']
        self.sender = self.env['connect.whatsapp_sender'].create({'number': '+12025550128', 'status': 'ONLINE'})
        self.number = '+12025550127'
        self.client = MagicMock()
        self.startPatcher(patch.object(type(self.settings), 'get_client', return_value=self.client))
        self.startPatcher(patch.object(type(self.settings), '_get_message_provider', return_value='twilio'))
        self.client.messages.create.side_effect = [
            SimpleNamespace(sid='SM%032x' % i, account_sid='ACtest', status='queued') for i in range(4)]
        self.inbound = {'AccountSid': 'ACtest', 'SmsSid': 'SManswer', 'SmsStatus': 'received',
                        'From': 'whatsapp:' + self.number, 'To': 'whatsapp:' + self.sender.number,
                        'Body': 'VOICE_CALL_REQUEST', 'ButtonPayload': 'ACCEPTED'}

    def test_callback_lookups_use_an_index(self):
        for table, column in (('connect_message', 'message_sid'), ('connect_channel', 'parent_sid')):
            self.env.cr.execute('SELECT 1 FROM pg_indexes WHERE tablename = %s AND indexdef LIKE %s',
                                (table, '%(' + column + ')%'))
            self.assertTrue(self.env.cr.fetchone(), '%s.%s' % (table, column))

    def test_early_and_late_receipts(self):
        data = {'AccountSid': 'ACtest', 'MessageSid': 'SM' + '0' * 32, 'MessageStatus': 'delivered'}
        self.assertFalse(self.events._ingest(dict(data, AccountSid='ACforeign')))
        self.events._ingest(data)
        msg = self.messages.send(self.number, 'hello', outgoing_callerid=self.sender.number)
        self.assertEqual(msg.status, 'queued')
        self.assertIn('twilio/webhook/message_status', self.client.messages.create.call_args.kwargs['status_callback'])
        self.events._reconcile()
        self.assertEqual(msg.status, 'delivered')
        for status in ('sent', 'delivered', 'read', 'failed'):
            self.messages.receive(dict(data, MessageStatus=status))
        self.assertEqual(msg.status, 'read')
        self.assertFalse(msg.has_error)
        self.assertEqual(self.events.search_count([('message_sid', '=', msg.message_sid)]), 4)

    def test_template_and_retry(self):
        template = self.env['connect.message_content_template'].with_context(skip_twilio_create=True).create({
            'sid': 'HXtest', 'friendly_name': 'greeting', 'language': self.env.ref('base.lang_en').id,
            'content_type': 'twilio/text', 'body': 'Hi {{1}}', 'status': 'approved'})
        variables = '{"1": "Alice"}'
        msg = self.sender.send_whatsapp(self.number, 'Hi Alice', content_sid=template.sid,
                                        content_variables=variables)
        request = self.client.messages.create.call_args.kwargs
        self.assertNotIn('body', request)
        self.assertNotIn('media_url', request)
        self.assertEqual(request['content_variables'], variables)
        self.assertEqual(request['content_sid'], 'HXtest')
        self.events._ingest({'AccountSid': 'ACtest', 'SmsSid': msg.message_sid, 'ChannelPrefix': 'whatsapp',
                             'SmsStatus': 'undelivered', 'ErrorCode': '63016',
                             'ChannelStatusMessage': 'Outside the allowed window'})
        self.assertTrue(msg.has_error)
        self.assertEqual(msg.error_message, 'Outside the allowed window')
        self.assertEqual(msg.error_code, '63016')
        msg.action_retry()
        self.assertEqual(request, self.client.messages.create.call_args.kwargs)
        self.assertEqual(self.client.messages.create.call_count, 2)
        self.assertEqual(msg.status, 'undelivered')
        with self.assertRaisesRegex(ValidationError, 'was retried'):
            msg.action_retry()
        self.assertEqual(self.client.messages.create.call_count, 2)
        with self.assertRaises(ValidationError):
            self.sender.send_whatsapp(self.number, 'preview', content_sid=template.sid, content_variables='[]')

    def test_scoped_permission_and_revocation(self):
        self.messages.receive(dict(self.inbound, SmsSid='SMunverified'))
        self.assertFalse(self.permissions.search([
            ('account_sid', '=', 'ACtest'), ('sender', '=', self.sender.number), ('recipient', '=', self.number)]))
        for _ in range(2):
            self.messages._receive_twilio(self.inbound, verified=True)
        msg = self.messages.search([('message_sid', '=', 'SManswer')])
        self.assertEqual(msg.twilio_call_permission, 'accepted')
        grant = self.permissions.search([('message_sid', '=', 'SManswer')])
        self.assertEqual(len(grant), 1)
        self.assertEqual(self.permissions._state('ACtest', '+12025550125', self.number), 'unknown')
        grant.expires_at = fields.Datetime.now() - timedelta(seconds=1)
        self.assertEqual(self.permissions._state('ACtest', self.sender.number, self.number), 'expired')
        self.messages._receive_twilio(dict(self.inbound, SmsSid='SMperm', CallPermissionIsPermanent='true'),
                                      verified=True)
        self.permissions._require_grant(self.sender.number, self.number)
        self.messages._receive_twilio(dict(self.inbound, SmsSid='SMdeny', ButtonPayload='REJECTED'), verified=True)
        with self.assertRaises(ValidationError):
            self.permissions._require_grant(self.sender.number, self.number)

    def test_call_request_needs_window_and_limits(self):
        template = self.env.ref('connect_twilio.voice_call_request')
        template.sid = 'HXrequest'
        with patch.object(type(template), '_twilio_submit_for_approval') as approve:
            template.action_approve()
            approve.assert_not_called()
        with self.assertRaises(ValidationError):
            self.sender.send_whatsapp(self.number, template.body, content_sid=template.sid)
        self.messages.receive(dict(self.inbound, Body='Hello'))
        self.sender.send_whatsapp(self.number, template.body, content_sid=template.sid)
        with self.assertRaises(ValidationError):
            self.sender.send_whatsapp(self.number, template.body, content_sid=template.sid)
        self.client.messages.create.assert_called_once()

    def test_opaque_address_and_safe_chatter(self):
        self.messages.receive(dict(self.inbound, From='whatsapp:US.ABC123', ExternalUserId='US.ABC123'))
        msg = self.messages.search([('message_sid', '=', 'SManswer')])
        self.assertEqual(msg.from_number, 'US.ABC123')
        self.assertFalse(msg.partner)
        context = msg.action_twilio_reply()['context']
        wizard = self.env['connect.whatsapp_composer'].with_context(**context).create({'body': 'Reply'})
        self.assertEqual(wizard.whatsapp_sender_id, self.sender)
        wizard.action_send_whatsapp()
        self.assertEqual(self.client.messages.create.call_args.kwargs['to'], 'whatsapp:US.ABC123')
        self.messages.receive(dict(self.inbound, SmsSid='SMhtml', Body='<b>inbound</b>'))
        post = self.env['mail.message'].search([('connect_message.message_sid', '=', 'SMhtml')])
        self.assertIn('&lt;b&gt;', post.body)
        # An unknown number has no partner, and the post still needs an author.
        inbound = self.messages.search([('message_sid', '=', 'SMhtml')])
        self.assertEqual(post.author_id, inbound.partner or self.env.ref('connect.user_connect_webhook').partner_id)

    def test_preview_uses_default_us_messaging_hosts_only_in_us1(self):
        for region in ('us1', 'ie1'):
            client = MagicMock(region=region, edge='ashburn' if region == 'us1' else 'dublin')
            settings = self.settings.search([], limit=1)
            settings.twilio_region = region
            with patch.object(type(settings), 'get_client', side_effect=[self.client, client]), \
                    patch.object(type(settings), '_twilio_client', return_value=client) as regional:
                settings.action_twilio_preview()
            if region == 'ie1':
                regional.assert_called_once_with(ie_sms=True)
            else:
                regional.assert_not_called()
            self.assertEqual(client.edge, None if region == 'us1' else 'dublin')
            self.assertEqual(client.region, None if region == 'us1' else 'ie1')
            client.messaging.v1.services.page.assert_called_once_with(page_size=50)
            if region == 'us1':
                client.messaging.v2.channels_senders.page.assert_called_once_with(
                    page_size=50, channel='whatsapp')
                client.content.v1.contents.page.assert_called_once_with(page_size=50)
            else:
                client.messaging.v2.channels_senders.page.assert_not_called()
                client.content.v1.contents.page.assert_not_called()
            client.messages.create.assert_not_called()
