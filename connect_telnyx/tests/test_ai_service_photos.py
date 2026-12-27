from datetime import timedelta
from io import BytesIO
import struct
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from PIL import Image

from odoo import fields
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import tagged

from ..models.ai_assistant import TelnyxAIAssistant
from ..models.ai_service_photos import MAX_BYTES, clean_photo, fetch_photo, media_items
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

    def test_disconnected_number_keeps_only_matching_replies_private(self):
        self.offer()
        self.profile.action_disconnect()
        receive = self.signed._receive_telnyx_photos
        for _ in range(2):
            self.assertTrue(receive(dict(self.payload, messaging_profile_id='ordinary')))
        self.assertFalse(receive(dict(self.payload, text='Ordinary message')))
        self.assertFalse(receive(dict(self.payload, **{'from': {'phone_number': '+12025550180'}})))
        self.assertFalse(receive(dict(self.payload, to=[{'phone_number': '+12025550181'}])))
        self.assertEqual(self.call.telnyx_photo_status, 'waiting')
        self.assertFalse(self.env['connect.message'].search([('message_sid', '=', self.payload['id'])]))

    def _replace_profile(self):
        self.profile.action_disconnect()
        self.profile.write({'profile_sid': 'replacement', 'rcs_id': False})
        self.provider['messaging_profiles/replacement'] = {
            'id': 'replacement', 'enabled': True, 'ai_assistant_id': self.assistant.sid}
        self.provider['messaging_profiles/replacement/phone_numbers'] = [
            dict(self.provider['messaging_profiles/assistant-profile/phone_numbers'][0],
                 messaging_profile_id='replacement')]
        self.provider['ai/assistants/assistant-test']['messaging_settings'].update(
            default_messaging_profile_id='replacement')
        self.profile.action_review()
        self.assertEqual(self.profile.state, 'active')

    def test_replacement_profile_cannot_consume_old_code(self):
        self.offer()
        self._replace_profile()
        self.assertEqual(self.invoke(confirmed=True)['error'], 'profile_changed')
        self.assertTrue(self.signed._receive_telnyx_photos(dict(self.payload, messaging_profile_id='replacement')))
        self.assertEqual(self.call.telnyx_photo_status, 'waiting')

    def test_consumed_code_replay_and_pending_download_after_profile_change(self):
        self.offer()
        self.assertTrue(self.signed._receive_telnyx_photos(self.payload))
        self.assertEqual(self.call.telnyx_photo_status, 'pending')
        self._replace_profile()
        with patch('requests.get') as get:
            self.call._process_telnyx_photos()
            get.assert_not_called()
        self.assertEqual(self.call.telnyx_photo_status, 'failed')
        self.assertFalse(self.call.telnyx_photo_job)
        self.profile.action_disconnect()
        self.assertTrue(self.signed._receive_telnyx_photos(self.payload))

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

    def test_failed_dial_does_not_discard_photos_on_the_live_caller_line(self):
        self.offer()
        self.call.channels.write({'status': 'in-progress', 'technical_direction': 'inbound'})
        self.call._on_telnyx_call_status({
            'CallSid': 'busy-employee', 'ParentCallSid': self.call.telnyx_call_sid,
            'Direction': 'outbound-dial', 'CallStatus': 'busy',
            'From': self.call.caller, 'To': 'sip:employee@example.test'})
        self.signed._receive_telnyx_photos(self.payload)
        self.assertEqual(self.call.telnyx_photo_status, 'pending')

    def test_download_after_hangup_stores_only_private_files(self):
        self.offer()
        self.signed._receive_telnyx_photos(self.payload)
        self.call.status = 'completed'
        cron_company = self.env['res.company'].create({'name': 'Photo scheduler company'})
        cron = self.call.sudo().with_company(cron_company)
        with patch('requests.get', side_effect=[self.response(), self.response()]) as get:
            cron._process_telnyx_photos()
            cron._process_telnyx_photos()
            self.assertEqual(get.call_count, 2)
            self.assertFalse(get.call_args.kwargs['allow_redirects'])
            self.assertNotIn('headers', get.call_args.kwargs)
        self.assertFalse(self.call.telnyx_photo_job)
        self.assertEqual(self.call.telnyx_photo_status, 'saved')
        self.assertEqual(len(self.call.telnyx_service_photos), 2)
        for photo in self.call.telnyx_service_photos:
            self.assertFalse(photo.public)
            self.assertEqual(photo.company_id, self.call.company_id)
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

    def test_corrupt_photo_fails_without_stopping_the_queue(self):
        for error in (EOFError('truncated'), struct.error('bad metadata')):
            self.call.write({'telnyx_photo_status': False, 'telnyx_photo_request': False})
            self.offer()
            self.payload['id'] = 'corrupt-' + type(error).__name__
            self.signed._receive_telnyx_photos(self.payload)
            with patch('odoo.addons.connect_telnyx.models.ai_service_photos.fetch_photo', side_effect=error):
                self.call._process_telnyx_photos()
            self.assertEqual(self.call.telnyx_photo_status, 'failed')
            self.assertFalse(self.call.telnyx_photo_job)

    def test_attachment_rejection_rolls_back_only_the_failed_job(self):
        self.offer()
        self.signed._receive_telnyx_photos(self.payload)
        other = self.call.copy({'telnyx_call_sid': 'other-line', 'telnyx_photo_status': 'pending',
                                'telnyx_photo_expires': self.call.telnyx_photo_expires})

        def save(call):
            call.write({'telnyx_photo_status': 'saved', 'telnyx_photo_job': False})
            if call == self.call:
                call.telnyx_photo_ticket = 123
                raise ValidationError('Attachment rejected.')

        with patch.object(type(self.call), '_save_telnyx_photos', autospec=True, side_effect=save):
            self.call._process_telnyx_photos()
        self.assertEqual(self.call.telnyx_photo_status, 'failed')
        self.assertFalse(self.call.telnyx_photo_job)
        self.assertFalse(self.call.telnyx_photo_ticket)
        self.assertEqual(other.telnyx_photo_status, 'saved')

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
        self.provider['messages'] = {
            'id': 'sent-images', 'type': 'MMS', 'messaging_profile_id': self.profile.profile_sid,
            'from': {'phone_number': self.call.called},
            'to': [{'phone_number': self.call.caller, 'status': 'queued'}],
        }
        result = self.invoke('send_service_images', confirmed=True)
        receipt = self.env['connect.message'].sudo().search([('message_sid', '=', 'sent-images')])
        self.assertEqual(receipt.status, 'queued')
        self.assertEqual(receipt.telnyx_sms_profile_sid, self.profile.profile_sid)
        self.assertEqual(result['count'], 2)
        self.assertEqual(self.invoke('send_service_images', confirmed=True)['status'], 'already_sent')
        sends = [c for c in self.request.call_args_list if c.args == ('POST', 'messages')]
        self.assertEqual(len(sends), 1)
        self.assertTrue(sends[0].kwargs['idempotency_key'])
        payload = sends[0].kwargs['payload']
        self.assertEqual(payload['from'], self.call.called)
        self.assertEqual(payload['to'], self.call.caller)
        self.assertEqual(payload['media_urls'], self.profile._service_images())

    def test_blank_image_lines_do_not_offer_or_send_images(self):
        self.profile.write({'service_image_caption': False, 'service_image_urls': ' \n'})
        names = [tool.get('webhook', {}).get('name') for tool in self.assistant._tool_payload()]
        self.assertIn('request_service_photos', names)
        self.assertNotIn('send_service_images', names)
        self.assertEqual(self.invoke('send_service_images', confirmed=True)['error'], 'photos_disabled')

    def test_diagrams_cannot_claim_an_existing_delivery_receipt(self):
        sid = 'previous-images'
        self.provider['messages'] = {
            'id': sid, 'type': 'MMS', 'messaging_profile_id': self.profile.profile_sid,
            'from': {'phone_number': self.call.called},
            'to': [{'phone_number': self.call.caller, 'status': 'queued'}],
        }
        messages = self.env['connect.message'].sudo()
        receipt = self.call._photo_ledger(sid, 2, incoming=False, profile=self.profile.profile_sid)
        self.assertEqual(self.invoke('send_service_images', confirmed=True)['error'], 'delivery_unconfirmed')
        self.assertFalse(self.call.telnyx_diagrams_sid)
        self.assertEqual(messages.search([('message_sid', '=', sid)]), receipt)
        payload = dict(self.provider['messages'], to=[{'phone_number': self.call.caller, 'status': 'delivered'}])
        self.signed.env['connect.message']._telnyx_receive({
            'data': {'event_type': 'message.finalized', 'payload': payload}})
        self.assertEqual(receipt.status, 'delivered')
        self.provider['messages']['id'] = 'calendar-reserved'
        with patch.object(type(messages), '_pending_delivery_target', return_value=(self.call.caller, False)):
            self.assertEqual(self.invoke('send_service_images', confirmed=True)['error'], 'delivery_unconfirmed')
        self.assertFalse(self.call.telnyx_diagrams_sid)
        self.assertFalse(messages.search([('message_sid', '=', 'calendar-reserved')]))

    def test_diagram_error_envelope_cannot_confirm_delivery(self):
        original = self.request.side_effect

        def carrier(method, path, **kwargs):
            if path == 'messages':
                data = {'id': 'rejected-images', 'type': 'MMS', 'messaging_profile_id': self.profile.profile_sid,
                        'from': {'phone_number': self.call.called},
                        'to': [{'phone_number': self.call.caller, 'status': 'queued'}]}
                return {'data': dict(data, **issue)} if nested else dict(issue, data=data)
            return original(method, path, **kwargs)

        self.request.side_effect = carrier
        for issue in ({'errors': ['rejected']}, {'error': 'rejected'}):
            for nested in (True, False):
                self.assertEqual(self.invoke('send_service_images', confirmed=True)['error'], 'delivery_unconfirmed')
                self.assertFalse(self.call.telnyx_diagrams_sid)

    def test_diagram_receipt_for_another_caller_does_not_confirm_delivery(self):
        self.provider['messages'] = {'id': 'wrong-recipient', 'to': [{'phone_number': '+12025550094'}]}
        result = self.invoke('send_service_images', confirmed=True)
        self.assertEqual(result['error'], 'delivery_unconfirmed')
        self.assertFalse(self.call.telnyx_diagrams_sid)
        self.assertFalse(self.env['connect.message'].sudo().search_count([('message_sid', '=', 'wrong-recipient')]))

    def _saved_photos_and_ticket(self):
        partner = self.env['res.partner'].create({'name': 'Workshop guest', 'phone': self.call.caller})
        self.call.partner = partner
        self.offer()
        self.signed._receive_telnyx_photos(self.payload)
        with patch('requests.get', side_effect=[self.response(), self.response()]):
            self.call._process_telnyx_photos()
        self.assertEqual(self.call.telnyx_photo_status, 'saved')
        return SimpleNamespace(_name='helpdesk.ticket', id=411, company_id=self.env.company, partner_id=partner,
                               partner_phone=self.call.caller, message_post=MagicMock())

    def test_only_confirmed_ticket_from_odoo_can_receive_private_copies_once(self):
        ticket = self._saved_photos_and_ticket()
        ticket.partner_phone = '+1 (202) 555-0049'
        with patch.object(TelnyxAIAssistant, '_execute_tool',
                          side_effect=lambda *a, **k: {'ok': True, 'ticket_id': ticket.id}), \
                patch.object(type(self.assistant), '_helpdesk_tool_available', return_value=True), \
                patch.object(type(self.call), '_telnyx_photo_destination', return_value=ticket) as destination, \
                patch.object(type(self.env['ir.attachment']), 'copy', autospec=True) as copy:
            for consent in (False, 'true', 1):
                self.invoke('upsert_helpdesk_ticket', attach_service_photos=consent, ticket_id=99)
            destination.assert_not_called()
            for _i in range(2):
                result = self.invoke('upsert_helpdesk_ticket', attach_service_photos=True, ticket_id=99)
                self.assertTrue(result['photos_attached'])
            destination.assert_called_with(ticket.id)
            self.assertEqual(self.call.telnyx_photo_ticket, ticket.id)
            self.assertEqual(copy.call_count, 2)
            self.assertEqual({c.args[0].id for c in copy.call_args_list}, set(self.call.telnyx_service_photos.ids))
            for call in copy.call_args_list:
                self.assertEqual(call.args[1], {'res_model': 'helpdesk.ticket', 'res_id': ticket.id,
                                                'company_id': ticket.company_id.id,
                                                'public': False, 'access_token': False})
            ticket.message_post.assert_called_once()

    def test_photo_copy_refuses_unrelated_ticket_or_moved_attachment(self):
        ticket = self._saved_photos_and_ticket()
        with patch.object(type(self.assistant), '_helpdesk_tool_available', return_value=True), \
                patch.object(type(self.call), '_telnyx_photo_destination', return_value=ticket), \
                patch.object(type(self.env['ir.attachment']), 'copy') as copy:
            attach = self.call._attach_telnyx_photos
            self.assertFalse(attach(self.assistant, 77, self.call.caller))
            self.assertFalse(attach(self.assistant, ticket.id, '+12025550007'))
            for field, value in (('company_id', False), ('partner_id', False), ('partner_phone', '+12025550008')):
                with patch.object(ticket, field, value):
                    self.assertFalse(attach(self.assistant, ticket.id, self.call.caller))
            self.call.telnyx_service_photos[:1].write({'res_id': self.call.partner.id, 'res_model': 'res.partner'})
            self.assertFalse(attach(self.assistant, ticket.id, self.call.caller))
            self.assertFalse(self.call.telnyx_photo_ticket)
            copy.assert_not_called()
            ticket.message_post.assert_not_called()

    def test_stop_blocks_diagrams_on_assistant_profile(self):
        from .common import receive_subscription

        receive_subscription(self.env, recipient=self.call.caller, sender=self.call.called,
                             profile=self.profile.profile_sid)
        with patch.object(type(self.profile), '_profile') as read:
            self.assertEqual(self.call._send_telnyx_diagrams(self.profile).get('error'), 'recipient_opted_out')
            read.assert_not_called()

    def test_photo_request_locks_the_call_before_dispatch(self):
        writes = self.assistant._local_voice_writes()
        self.assertIn('request_service_photos', writes)
        # An external message is never part of the retried local writes.
        self.assertNotIn('send_service_images', writes)

    def test_common_camera_resolution_is_accepted(self):
        for size, accepted in (((4032, 3024), True), ((4200, 3024), False)):
            stream = BytesIO()
            Image.new('RGB', size, 'blue').save(stream, 'PNG')
            image = stream.getvalue()
            response = self.response()
            response.iter_content.return_value = [image]
            item = {'url': 'https://media.telnyx.com/photo.png', 'content_type': 'image/png', 'size': len(image)}
            with self.subTest(size=size), patch('requests.get', return_value=response):
                if accepted:
                    self.assertTrue(fetch_photo(item))
                else:
                    with self.assertRaises(ValueError):
                        fetch_photo(item)

    def test_unexpected_decoder_error_rejects_only_the_photo(self):
        response = self.response()
        response.iter_content.return_value = [self.image]
        item = {'url': 'https://media.telnyx.com/photo.png', 'content_type': 'image/png', 'size': len(self.image)}
        with patch('requests.get', return_value=response), patch(
                'odoo.addons.connect_telnyx.models.ai_service_photos.ImageOps.exif_transpose',
                side_effect=TypeError('metadata')):
            with self.assertRaises(ValueError):
                fetch_photo(item)

    def test_reencoding_does_not_inflate_a_photo_past_the_limit(self):
        stream = BytesIO()
        Image.effect_noise((600, 600), 80).convert('RGB').save(stream, 'JPEG', quality=75)
        self.assertLessEqual(len(clean_photo(stream.getvalue(), 'image/jpeg')), len(stream.getvalue()))

    def test_phone_jpeg_with_an_embedded_preview_is_accepted(self):
        stream = BytesIO()
        Image.new('RGB', (8, 8), 'red').save(
            stream, 'MPO', save_all=True, append_images=[Image.new('RGB', (4, 4), 'blue')])
        image = stream.getvalue()
        response = self.response()
        response.iter_content.return_value = [image]
        response.headers['Content-Type'] = 'image/jpeg'
        item = {'url': 'https://media.telnyx.com/photo.jpg', 'content_type': 'image/jpeg', 'size': len(image)}
        with patch('requests.get', return_value=response):
            with Image.open(BytesIO(fetch_photo(item))) as clean:
                self.assertEqual(clean.size, (8, 8))
