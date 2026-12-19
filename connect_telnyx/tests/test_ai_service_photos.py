from datetime import timedelta
from io import BytesIO
from unittest.mock import MagicMock, patch

from PIL import Image

from odoo import fields
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import tagged

from ..models.ai_service_photos import MAX_BYTES, media_items
from ..models.queue_agent import SIGNED_DOMAIN
from .test_ai_messaging import MessagingCase


@tagged('post_install', '-at_install')
class TestTelnyxServicePhotos(MessagingCase):

    def setUp(self):
        super().setUp()
        self.settings.set_param('telnyx_private_analysis', False)
        self.profile.write({
            'keep_service_photos': True, 'service_image_caption': 'Brake setup',
            'service_image_urls': 'https://manuals.example.com/brake.png\nhttps://manuals.example.com/cable.jpg',
        })
        self.enable()
        self.call = self.env['connect.call'].create({
            'caller': '+12025550049', 'called': self.number.phone_number, 'direction': 'incoming',
            'status': 'in-progress', 'routing_company_id': self.env.company.id,
            'telnyx_call_sid': 'photos-sid', 'telnyx_ai_assistant': self.assistant.id,
            'telnyx_ai_conversation_id': 'photos-chat',
        })
        self.env['connect.channel'].create({'sid': self.call.telnyx_call_sid, 'call': self.call.id})
        self.signed = self.call.with_user(self.env.ref('connect.user_connect_webhook')).with_context(
            telnyx_signed_domain=SIGNED_DOMAIN)
        stream = BytesIO()
        Image.new('RGB', (4, 3), 'blue').save(stream, 'PNG')
        self.image = stream.getvalue()
        self.payload = {
            'id': 'photo-event', 'type': 'MMS', 'from': {'phone_number': self.call.caller},
            'to': [{'phone_number': self.call.called}], 'messaging_profile_id': self.profile.profile_sid,
            'media': [{'url': 'https://media.telnyx.com/delivery/%s.png' % n, 'size': len(self.image),
                       'content_type': 'image/png'} for n in range(2)],
        }

    def invoke(self, name='request_service_photos', **kwargs):
        return self.assistant._execute_tool(name, kwargs, self.call.telnyx_call_sid)

    def offer(self):
        tool = self.invoke(confirmed=True)
        self.assertTrue(tool['ok'])
        self.assertEqual(len(tool['code']), 8)
        self.assertEqual(tool, self.invoke(confirmed=True))
        self.payload['text'] = tool['code']

    def response(self, status=200):
        response = MagicMock()
        response.__enter__.return_value = response
        response.status_code = status
        response.headers = {'Content-Type': 'image/png'}
        response.iter_content.return_value = [self.image]
        return response

    def test_require_consent_and_match_signed_receipt(self):
        self.assertFalse(self.invoke(confirmed=False)['ok'])
        self.assertFalse(self.invoke(confirmed='true')['ok'])
        self.assertFalse(self.invoke(confirmed=True, phone=self.call.called)['ok'])
        self.assertFalse(self.call.telnyx_photo_request)
        self.offer()
        self.call._receive_telnyx_photos(self.payload)
        for changes in ({'from': {'phone_number': '+12025550180'}}, {'text': 'wrong'},
                        {'messaging_profile_id': 'another'}, {'media': []}):
            self.signed._receive_telnyx_photos(dict(self.payload, **changes))
        self.assertEqual(self.call.telnyx_photo_status, 'waiting')
        self.signed._receive_telnyx_photos(self.payload)
        self.signed._receive_telnyx_photos(self.payload)
        self.assertEqual(self.call.telnyx_photo_status, 'pending')
        self.assertFalse(self.call.telnyx_photo_request)
        receipts = self.env['connect.message'].search([('message_sid', '=', 'photo-event')])
        self.assertEqual(len(receipts), 1)
        self.assertEqual(receipts.num_media, 2)
        self.assertFalse(receipts.media_url)
        self.assertNotIn(self.payload['text'], receipts.body)

    def test_multiple_calls_same_sender_need_unique_match(self):
        self.offer()
        other = self.call.copy({'telnyx_call_sid': 'other-line', 'telnyx_ai_assistant': self.assistant.id,
                                'telnyx_ai_conversation_id': 'other-chat', 'telnyx_photo_status': 'waiting',
                                'telnyx_photo_expires': self.call.telnyx_photo_expires,
                                'telnyx_photo_request': self.payload['text'], 'caller': self.call.caller,
                                'called': self.call.called})
        self.signed._receive_telnyx_photos(self.payload)
        self.assertEqual(self.call.telnyx_photo_status, 'waiting')
        other.telnyx_photo_request = False
        self.signed._receive_telnyx_photos(self.payload)
        self.assertEqual(self.call.telnyx_photo_status, 'pending')
        self.assertEqual(other.telnyx_photo_status, 'waiting')

    def test_download_after_hangup_stores_only_private_files(self):
        self.offer()
        self.signed._receive_telnyx_photos(self.payload)
        self.call.status = 'completed'
        with patch('requests.get', side_effect=[self.response(), self.response()]) as get:
            self.call._process_telnyx_photos()
            self.call._process_telnyx_photos()
            self.assertEqual(get.call_count, 2)
            self.assertFalse(get.call_args.kwargs['allow_redirects'])
            self.assertNotIn('headers', get.call_args.kwargs)
        self.assertFalse(self.call.telnyx_photo_job)
        self.assertEqual(self.call.telnyx_photo_status, 'saved')
        self.assertEqual(len(self.call.telnyx_service_photos), 2)
        for photo in self.call.telnyx_service_photos:
            self.assertFalse(photo.public)
            self.assertEqual((photo.res_model, photo.res_id), ('connect.call', self.call.id))
            self.assertEqual(photo.mimetype, 'image/jpeg')
        other = self._create_connect_user('no_private_photos').user
        self._grant_group(other, 'connect.group_user')
        employee = self._create_connect_user('photo_recipient').user
        self._grant_group(employee, 'connect.group_user')
        self.call.answered_user = employee
        visible = self.env['connect.message'].with_user(employee).search([('message_sid', '=', 'photo-event')])
        self.assertEqual(visible.telnyx_service_call_id, self.call)
        self.assertTrue(self.call.telnyx_service_photos.with_user(employee).read(['raw'])[0]['raw'])
        ledger = self.env['connect.message'].with_user(other)
        self.assertFalse(ledger.search([('message_sid', '=', 'photo-event')]))
        with self.assertRaises(AccessError):
            self.call.telnyx_service_photos.with_user(other).read(['raw'])

    def test_redirect_or_oversize_never_saves_partial_batch(self):
        first = self.payload['media'][0]
        for changes in ({'size': MAX_BYTES + 1}, {'url': 'https://example.com/image.jpg'},
                        {'url': 'http://media.telnyx.com/a'}, {'content_type': 'image/svg+xml'}):
            self.assertFalse(media_items([dict(first, **changes)]))
        self.offer()
        self.signed._receive_telnyx_photos(self.payload)
        with patch('requests.get', side_effect=[self.response(), self.response(302)]):
            self.call._process_telnyx_photos()
        self.assertEqual(self.call.telnyx_photo_status, 'failed')
        self.assertFalse(self.call.telnyx_service_photos)
        self.assertFalse(self.call.telnyx_photo_job)

    def test_privacy_and_expiry_stop_storage(self):
        self.settings.set_param('telnyx_private_analysis', True)
        self.assertFalse(self.invoke(confirmed=True)['ok'])
        self.settings.set_param('telnyx_private_analysis', False)
        self.offer()
        self.call.telnyx_photo_expires = fields.Datetime.now() - timedelta(seconds=2)
        self.signed._receive_telnyx_photos(self.payload)
        self.call._process_telnyx_photos()
        self.assertFalse(self.call.telnyx_photo_request)
        self.assertEqual(self.call.telnyx_photo_status, 'expired')

    def test_send_only_one_fixed_image_set_to_the_caller(self):
        self.assertFalse(self.invoke('send_service_images', confirmed=True, to='+12025550094')['ok'])
        self.assertFalse(self.invoke('send_service_images', confirmed=False)['ok'])
        with self.assertRaises(ValidationError):
            self.profile.write({'service_image_urls': 'https://manuals.example.com/a.jpg?token=private'})
        self.provider['messages'] = {'id': 'sent-images'}
        result = self.invoke('send_service_images', confirmed=True)
        self.assertEqual(result['count'], 2)
        self.assertEqual(self.invoke('send_service_images', confirmed=True)['status'], 'already_sent')
        sends = [c for c in self.request.call_args_list if c.args == ('POST', 'messages')]
        self.assertEqual(len(sends), 1)
        self.assertTrue(sends[0].kwargs['idempotency_key'])
        payload = sends[0].kwargs['payload']
        self.assertEqual(payload['from'], self.call.called)
        self.assertEqual(payload['to'], self.call.caller)
        self.assertEqual(payload['media_urls'], self.profile._service_images())
