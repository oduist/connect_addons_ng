import re
from io import BytesIO
import time
from urllib.parse import urlsplit
from unittest.mock import patch

from lxml import etree
from PIL import Image, MpoImagePlugin  # noqa: F401

from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import HttpCase, new_test_user, tagged
from odoo.addons.connect import compat

from ..models.mms import MAX_BYTES, fetch, incoming, media_base, normalize, pack
from ..models.queue_agent import SIGNED_DOMAIN
from .common import TelnyxTestCommon, phone_jpeg


def picture():
    data = BytesIO()
    image = Image.new('RGB', (8, 8), 'red')
    image.save(data, format='PNG')
    return data.getvalue()


def media():
    return [{'url': 'https://media.telnyx.com/example-%s.png' % index, 'size': len(picture()),
             'content_type': 'image/png'} for index in (1, 2)]


@tagged('post_install', '-at_install')
class TestTelnyxMms(TelnyxTestCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.user = cls._create_connect_user('ordinary_mms', message_provider='telnyx').user
        cls._grant_group(cls.user, 'connect.group_user')
        cls.settings = cls.env['connect.settings'].sudo()
        cls.settings.set_param('telnyx_messaging_profile_id', 'ordinary-mms')
        cls.settings.set_param('telnyx_verify_requests', True)
        cls.number = cls.env['connect.telnyx.number'].with_context(no_telnyx_create=True).create({
            'phone_number': '+12025550092', 'sid': 'mms-sender', 'routing_company_id': cls.env.company.id})
        cls.Messages = cls.env['connect.message'].with_user(cls.user)
        cls.signed = cls.Messages.with_user(cls.env.ref('connect.user_connect_webhook')).with_context(
            telnyx_signed_domain=SIGNED_DOMAIN)

    def setUp(self):
        super().setUp()
        self.writes = []
        self.line = {'id': self.number.sid, 'phone_number': self.number.phone_number,
                     'messaging_profile_id': 'ordinary-mms',
                     'features': {'sms': {'domestic_two_way': True}, 'mms': {'domestic_two_way': True}}}
        for model, method, kwargs in [
                (type(self.settings), '_telnyx_api_request', {'side_effect': self.provider}),
                (type(self.settings), '_telnyx_check_binding', {'return_value': True}),
                (type(self.settings), '_telnyx_binding_state', {'return_value': 'ready'})]:
            obj = patch.object(model, method, **kwargs)
            obj.start()
            self.addCleanup(obj.stop)
        profiles = self.env['connect.telnyx.sms.profile']
        self.profile = profiles.browse(profiles.action_open_current()['res_id'])

    def provider(self, method, path, **kwargs):
        if method == 'GET' and path == 'messaging_profiles/ordinary-mms':
            return {'data': {'id': 'ordinary-mms', 'name': 'Standard', 'enabled': True}}
        if method == 'GET' and path == 'phone_numbers/messaging':
            return {'data': [self.line], 'meta': {'page_number': 1, 'total_pages': 1, 'total_results': 1}}
        if method == 'POST' and path == 'messages':
            self.writes.append(kwargs['payload'])
            return {'data': {'id': 'test-mms-submitted'}}
        raise AssertionError((method, path))

    def test_composer_preserves_native_editors_in_both_provider_orders(self):
        form = self.env.ref('sms.sms_composer_view_form')
        telnyx = self.env.ref('connect_telnyx.view_sms_composer_form_connect')
        twilio = self.env.ref('connect_twilio.view_sms_composer_form_connect', raise_if_not_found=False)
        priorities = (twilio.priority - 1, twilio.priority + 1) if twilio else (telnyx.priority,)
        for priority in priorities:
            with self.subTest(priority=priority):
                telnyx.priority = priority
                bodies = form._get_combined_arch().xpath("//field[@name='body']")
                # Odoo has two native editors before 18. Twilio adds its own RCS and MMS
                # editors. The wrappers keep the attrs of either provider.
                self.assertEqual([body.get('widget') for body in bodies[:2]], ['sms_widget'] * 2)
                for body in bodies[:2]:
                    self.assertTrue(body.xpath("ancestor::div[contains(@attrs, 'telnyx_uploads')]"))
                    self.assertIn('comment_single_recipient', body.get('attrs', ''))
                self.assertEqual(sum(
                    body.get('attrs') == "{'invisible': [('telnyx_uploads', '=', [])]}" for body in bodies), 1)

    def test_repeated_fields_keep_the_widget_of_the_original(self):
        # Odoo 15 applies the widget of the last copy of a field to all of them.
        views = self.env['ir.ui.view'].search([('type', '=', 'form'), ('inherit_id', '!=', False)]).filtered(
            lambda v: (v.xml_id or '').startswith('connect_telnyx') and v.model in self.env)
        checked = 0
        for view in views:
            # Twilio adds plain editors to the same SMS form.
            parent, own = view.inherit_id, etree.fromstring(view.arch_db)
            original = {}
            for field in etree.fromstring(parent.arch_db).xpath('//field[not(ancestor::field)]'):
                original.setdefault(field.get('name'), field.get('widget'))
            # Leave out the columns of embedded lists.
            for field in own.xpath('//field[not(@position) and not(ancestor::field[not(@position)])]'):
                if original.get(field.get('name')):
                    checked += 1
                    self.assertEqual(field.get('widget'), original[field.get('name')], (view.xml_id, field.get('name')))
        self.assertGreaterEqual(checked, 3)

    def test_list_conditions_compare_with_an_empty_list(self):
        # The web client reads an empty x2many as [], which never equals False in attrs.
        views = self.env['ir.model.data'].search([
            ('model', '=', 'ir.ui.view'), ('module', '=like', 'connect_telnyx%')]).mapped('res_id')
        checked = 0
        for view in self.env['ir.ui.view'].browse(views).filtered(lambda v: v.model in self.env):
            columns = self.env[view.model]._fields
            attrs = etree.fromstring(view.arch_db).xpath("//@attrs | //attribute[@name='attrs']/text()")
            for name, value in re.findall(r"\('(\w+)', '!?=', (False|True|\[\])\)", ' '.join(attrs)):
                if name in columns and columns[name].type in ('one2many', 'many2many'):
                    checked += 1
                    self.assertEqual(value, '[]', '%s: %s' % (view.xml_id, name))
        self.assertGreater(checked, 5)

    def test_media_base_allows_https_root_and_keeps_path(self):
        for root in ('https://odoo.example.test', 'https://odoo.example.test/prefix'):
            self.assertEqual(media_base(root), root + '/')
            self.assertEqual(media_base(root + '/'), root + '/')
        for root in ('', 'http://example.test', 'https://user@example.test', 'https://example.test/#oops',
                     'https://example.test/path?query'):
            with self.assertRaises(UserError):
                media_base(root)

    def test_batch_types_count_size_and_metadata(self):
        with self.assertRaises(ValidationError):
            pack([('image/png', picture())] * 11)
        with self.assertRaises(ValidationError):
            pack([('image/png', b'x' * (MAX_BYTES + 1))])
        for mime, blob in [('image/jpeg', picture()), ('image/svg+xml', b'<svg/>'),
                           ('application/pdf', b'invalid'), ('image/png', b'')]:
            with self.assertRaises(ValidationError):
                pack([(mime, blob)])
        buf = BytesIO()
        Image.new('RGB', (4, 4), 'red').save(buf, format='JPEG', exif=b'Exif\x00\x00secret-gps')
        self.assertNotIn(b'secret-gps', normalize(buf.getvalue(), 'image/jpeg'))

    def test_phone_jpeg_with_an_embedded_preview_keeps_only_the_main_picture(self):
        photo, preview = Image.new('RGB', (8, 8), 'red'), Image.new('RGB', (4, 4), 'blue')
        with Image.open(BytesIO(normalize(phone_jpeg(photo, preview), 'image/jpeg'))) as clean:
            self.assertEqual((clean.format, clean.size), ('JPEG', (8, 8)))
            self.assertGreater(clean.getpixel((4, 4))[0], 200)

    def test_damaged_metadata_is_a_validation_error(self):
        data = BytesIO()
        Image.new('RGB', (4, 4), 'red').save(data, format='PNG', exif=b'Exif\x00\x00II*\x00')
        with self.assertRaises(ValidationError):
            normalize(data.getvalue(), 'image/png')

    def test_indexed_and_gray_png_keep_their_compact_mode(self):
        for mode in ('1', 'L', 'P'):
            data = BytesIO()
            Image.new(mode, (8, 8)).save(data, format='PNG')
            with Image.open(BytesIO(normalize(data.getvalue(), 'image/png'))) as clean:
                self.assertEqual(clean.mode, mode)

    def test_reencoding_does_not_inflate_a_photo_past_the_limit(self):
        photo = BytesIO()
        Image.effect_noise((600, 600), 80).convert('RGB').save(photo, format='JPEG', quality=75)
        self.assertLessEqual(len(normalize(photo.getvalue(), 'image/jpeg')), len(photo.getvalue()))

    def test_still_webp_is_accepted_and_animation_is_rejected(self):
        photo, still, animated = Image.new('RGB', (8, 8), 'red'), BytesIO(), BytesIO()
        photo.save(still, format='WEBP')
        photo.save(animated, format='WEBP', save_all=True, duration=100, append_images=[Image.new('RGB', (8, 8), 'blue')])
        with Image.open(BytesIO(normalize(still.getvalue(), 'image/webp'))) as clean:
            self.assertEqual((clean.format, clean.size), ('WEBP', (8, 8)))
        with self.assertRaises(ValidationError):
            normalize(animated.getvalue(), 'image/webp')

    def test_ordinary_composer_batch_one_submission_and_private_vault(self):
        wizard = self.env['sms.composer'].with_user(self.user).create({
            'body': 'Reference shots', 'composition_mode': 'numbers', 'outgoing_callerid': self.number.phone_number})
        uploads = self.env['ir.attachment'].with_user(self.user).create([
            {'name': 'test-%s.png' % index, 'res_model': wizard._name, 'res_id': wizard.id,
             'raw': picture()} for index in (1, 2)])
        wizard.telnyx_uploads = [(6, 0, uploads.ids)]
        self.assertFalse(wizard.telnyx_mms_issue)
        wizard.outgoing_callerid = False
        self.assertIn('From', wizard.telnyx_mms_issue)
        wizard.outgoing_callerid = self.number.phone_number
        wizard._send_telnyx_attachments('+12025550137')
        self.assertFalse(uploads.exists())
        self.assertFalse(self.writes)
        row = self.Messages.search([('body', '=', 'Reference shots'), ('sender_user', '=', self.user.id)])
        self.assertEqual(row.message_type, 'mms')
        self.assertEqual(row.num_media, 2)
        self.assertIn('Download file 2', row.telnyx_mms_links)
        self.assertEqual(row.sudo()._mms_file(1)[1], 'image/png')
        with self.assertRaises(AccessError):
            row.read(['telnyx_mms_data'])
        with self.assertRaises(AccessError):
            row.write({'body': 'Replacement'})
        with self.assertRaises(UserError):
            wizard._send_telnyx_attachments('+12025550137')
        for _attempt in range(2):
            row._submit_mms('+12025550137', row.body, self.settings.get_param('api_url'))
        self.assertEqual(row.status, 'queued')
        self.assertEqual(len(self.writes), 1)
        self.assertEqual(len(set(self.writes[0]['media_urls'])), 2)
        self.assertEqual(self.writes[0]['from'], self.number.phone_number)
        self.assertTrue(all(u.startswith('https://odoo.example.test/telnyx/media/mms/')
                            for u in self.writes[0]['media_urls']))

    def test_repeated_mms_sid_leaves_second_submission_unconfirmed(self):
        phone = '+12025550137'
        first, second = [self.Messages._queue_mms(phone, self.number.phone_number, False, text,
                                                  [('image/png', picture())], False, False)
                         for text in ('One', 'Two')]
        base = self.settings.get_param('api_url')
        first._submit_mms(phone, first.body, base)
        with self.assertRaisesRegex(UserError, 'already used'):
            second._submit_mms(phone, second.body, base)
        self.assertEqual(second.status, 'unconfirmed')
        self.assertIn('Delivery unconfirmed', second.status_display)
        self.assertFalse(second.message_sid)
        self.assertEqual(first.message_sid, 'test-mms-submitted')

    def test_service_receipt_cannot_lose_call_on_copy(self):
        call = self.env['connect.call'].create({'caller': '+12025550137', 'called': self.number.phone_number})
        call._photo_ledger('service-mms', 1, incoming=True)
        receipt = self.Messages.sudo().search([('message_sid', '=', 'service-mms')]).ensure_one()
        with self.assertRaises(UserError):
            receipt.copy()
        self.assertEqual(receipt.telnyx_service_call_id, call)

    def test_queued_files_recheck_destination_and_consent_before_submission(self):
        from .common import receive_subscription

        phone = '+12025550137'
        row = self.Messages._queue_mms(phone, self.number.phone_number, False, 'Photos',
                                       [('image/png', picture())], False, False)
        base = self.settings.get_param('api_url')
        with self.assertRaises(UserError):
            row._submit_mms('+12025550138', row.body, base)
        receive_subscription(self.env, profile='ordinary-mms', sender=self.number.phone_number)
        with self.assertRaisesRegex(ValidationError, 'opted out'):
            row._submit_mms(phone, row.body, base)
        self.assertFalse(self.writes)
        self.assertFalse(row.message_sid)

    def test_delivery_matches_both_numbers_and_channel_without_changing_inbound_files(self):
        base = {'id': 'mms-confirmation', 'type': 'MMS', 'messaging_profile_id': 'ordinary-mms',
                'from': {'phone_number': self.number.phone_number},
                'to': [{'phone_number': '+12025550137', 'status': 'delivered'}]}
        row = self.Messages.sudo().create({
            'message_sid': base['id'], 'from_number': self.number.phone_number, 'to_number': '+12025550137',
            'message_type': 'mms', 'status': 'queued', 'telnyx_mms_state': 'saved',
            'telnyx_sms_profile_sid': 'ordinary-mms'})
        webhook = self.Messages.with_user(self.env.ref('connect.user_connect_webhook')).with_context(
            telnyx_signed_domain=SIGNED_DOMAIN)
        for change in ({'type': 'SMS'}, {'from': {'phone_number': '+12025550150'}},
                       {'to': [{'phone_number': '+12025550139', 'status': 'delivered'}]}):
            webhook._telnyx_receive({'data': {'event_type': 'message.finalized', 'payload': dict(base, **change)}})
            self.assertEqual(row.status, 'queued')
        event = {'data': {'event_type': 'message.finalized', 'payload': base}}
        webhook._telnyx_receive(event)
        self.assertEqual(row.status, 'delivered')
        row.status = 'received'
        webhook._telnyx_receive(event)
        self.assertEqual((row.status, row.telnyx_mms_state), ('received', 'saved'))

    def test_masked_batch_expires_without_exposing_links(self):
        self.profile.mask_local = True
        row = self.Messages._queue_mms('+12025550137', self.number.phone_number, False, 'Secret',
                                       [('image/png', picture())], False, False)
        self.assertFalse(row.body or row.telnyx_mms_links or row.partner)
        self.assertTrue(row.to_number.endswith('****'))
        self.assertTrue(row._mms_file(1))
        row.telnyx_mms_until = int(time.time()) - 1
        self.Messages.sudo()._cron_mms_files()
        self.assertFalse(row._mms_file(1))
        self.assertFalse(row.telnyx_mms_data)

    def test_no_import_of_other_records_or_reused_uploads(self):
        wizard = self.env['sms.composer'].with_user(self.user).create({'body': 'Files'})
        other = self.env['sms.composer'].with_user(self.user).create({'body': 'Unrelated'})
        private = self.env['ir.attachment'].with_user(self.user).create({
            'name': 'test.png', 'res_model': other._name, 'res_id': other.id, 'raw': picture()})
        wizard.telnyx_uploads = [(6, 0, private.ids)]
        with self.assertRaises(UserError):
            wizard._send_telnyx_attachments('+12025550137')
        self.assertTrue(private.exists())
        self.assertFalse(self.writes)

    def test_incoming_files_retry_a_temporary_carrier_error(self):
        row = self.Messages.sudo().create({
            'message_type': 'mms', 'message_sid': 'temporary-error', 'status': 'received', 'num_media': 2,
            'from_number': '+12025550137', 'to_number': self.number.phone_number,
            'telnyx_mms_state': 'pending', 'telnyx_mms_job': media(), 'telnyx_sms_profile_sid': 'ordinary-mms'})
        with patch('odoo.addons.connect_telnyx.models.mms.requests.get') as request:
            response = request.return_value.__enter__.return_value
            response.status_code = 503
            row._cron_mms_files()
            self.assertEqual(row.telnyx_mms_state, 'pending')
            self.assertTrue(row.telnyx_mms_job)
            self.env.cr.execute(
                "UPDATE connect_message SET create_date = create_date - INTERVAL '2 hours' WHERE id = %s", [row.id])
            compat.invalidate_recordset(row, ['create_date'])
            row._cron_mms_files()
            self.assertEqual(row.telnyx_mms_state, 'failed')
            self.assertFalse(row.telnyx_mms_job)

    def test_damaged_picture_does_not_stop_other_incoming_files(self):
        data = BytesIO()
        Image.new('RGB', (4, 4), 'red').save(data, format='PNG', exif=b'Exif\x00\x00II*\x00')
        damaged = data.getvalue()
        blobs = {'https://media.telnyx.com/damaged.png': damaged, 'https://media.telnyx.com/good.png': picture()}
        rows = self.Messages.sudo().create([{
            'message_type': 'mms', 'message_sid': url, 'status': 'received', 'num_media': 1,
            'from_number': '+12025550137', 'to_number': self.number.phone_number, 'telnyx_mms_state': 'pending',
            'telnyx_mms_job': [{'url': url, 'size': len(blob), 'content_type': 'image/png'}],
            'telnyx_sms_profile_sid': 'ordinary-mms'} for url, blob in blobs.items()])
        with patch('odoo.addons.connect_telnyx.models.mms.fetch',
                   side_effect=lambda item, key: (item['content_type'], blobs[item['url']])):
            rows._cron_mms_files()
        self.assertEqual(rows.mapped('telnyx_mms_state'), ['failed', 'saved'])

    def test_incoming_two_protected_files_and_no_external_redirect(self):
        payload = {'media': media(), 'id': 'incoming-batch', 'type': 'MMS', 'messaging_profile_id': 'ordinary-mms',
                   'text': 'Attached', 'from': {'phone_number': '+12025550137'},
                   'to': [{'phone_number': self.number.phone_number}]}
        self.assertEqual(self.Messages._mms_incoming_values(payload)['telnyx_mms_state'], 'failed')
        event = {'data': {'event_type': 'message.received', 'payload': payload}}
        self.signed._telnyx_receive(event)
        self.signed._telnyx_receive(event)
        row = self.Messages.sudo().search([('message_sid', '=', payload['id'])])
        self.assertEqual(row.message_type, 'mms')
        self.assertEqual(row.telnyx_mms_state, 'pending')
        self.assertFalse(row.media_url)
        with patch('odoo.addons.connect_telnyx.models.mms.requests.get') as request:
            response = request.return_value.__enter__.return_value
            response.status_code = 200
            response.headers = {'Content-Type': 'image/png'}
            response.iter_content.return_value = [picture()]
            row._cron_mms_files()
            self.assertEqual(request.call_count, 2)
            self.assertFalse(request.call_args.kwargs['allow_redirects'])
            self.assertEqual(row.telnyx_mms_state, 'saved')
            self.assertFalse(row.telnyx_mms_job)
            self.assertEqual(row._mms_file(2)[2], normalize(picture(), 'image/png'))
            response.status_code = 302
            with self.assertRaises(ValueError):
                fetch(media()[0], 'mock')
            request.reset_mock()
            with self.assertRaises(ValueError):
                fetch(dict(media()[0], url='https://outside.example/image.png'), 'mock')
            request.assert_not_called()
        self.assertFalse(incoming([media()[0], media()[0]]))
        self.assertFalse(incoming([dict(media()[0], size=MAX_BYTES + 1)]))


@tagged('post_install', '-at_install')
class TestTelnyxMmsHttp(HttpCase):
    def test_provider_link_scoped_by_file_expiry_and_ledger_owner(self):
        user = new_test_user(self.env, login='mms-owner', password='mms-owner',
                             groups='base.group_user,connect.group_user')
        peer = new_test_user(self.env, login='mms-peer', password='mms-peer',
                             groups='base.group_user,connect.group_user')
        row = self.env['connect.message'].sudo().create({
            'message_type': 'sms', 'from_number': '+12025550192', 'to_number': '+12025550137',
            'num_media': 2, 'sender_user': user.id, 'telnyx_mms_state': 'saved',
            'telnyx_mms_until': int(time.time()) + 600, 'telnyx_mms_data': pack([('image/png', picture())] * 2)})
        links = row._mms_urls('/')
        self.assertEqual(self.url_open(links[0]).content, normalize(picture(), 'image/png'))
        self.assertEqual(self.url_open(links[1]).status_code, 200)
        wrong = urlsplit(links[0]).path + '?' + urlsplit(links[1]).query
        self.assertEqual(self.url_open(wrong).status_code, 404)
        row.telnyx_mms_until = int(time.time()) - 1
        self.assertEqual(self.url_open(row._mms_urls('/')[0]).status_code, 404)
        path = '/telnyx/mms/%s/1' % row.id
        self.authenticate(peer.login, 'mms-peer')
        self.assertEqual(self.url_open(path).status_code, 404)
        self.authenticate(user.login, 'mms-owner')
        self.assertEqual(self.url_open(path).status_code, 200)
        row.telnyx_masked = True
        self.assertEqual(self.url_open(path).status_code, 404)
