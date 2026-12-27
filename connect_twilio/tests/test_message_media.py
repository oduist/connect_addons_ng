"""Message and media behavior through the real Twilio client with a local transport."""

from odoo.addons.connect import compat
from datetime import timedelta, timezone
from email.utils import format_datetime
from unittest.mock import patch
from urllib.parse import urlsplit
from uuid import uuid4

from odoo.addons.connect.system_parameters import set_system_param
from odoo import fields
from odoo.addons.connect.compat import binary_value
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import HttpCase, new_test_user, tagged
from twilio.request_validator import RequestValidator
from twilio.rest import Client

from .common import TwilioTestCommon, fixture_number, response

PDF = b'%PDF-1.4\n1 0 obj\n<< /Type /Catalog >>\nendobj\n%%EOF\n'
BUSINESS = fixture_number(10)
CUSTOMER = fixture_number(11)
# Odoo validates the numbering plan when adding a phone blacklist entry.
EXCLUDED_PHONE = '+12025550183'


def key(prefix):
    return prefix + uuid4().hex


def inbound(account, message, *media):
    data = dict(AccountSid=account, MessageSid=message, SmsStatus='received', From=CUSTOMER,
                To=BUSINESS, Body='two files', NumMedia=str(len(media)))
    for index, sid in enumerate(media):
        data['MediaContentType%d' % index] = 'application/pdf'
        data['MediaUrl%d' % index] = ('https://api.twilio.com/2010-04-01/Accounts/%s/Messages/%s/Media/%s'
                                      % (account, message, sid))
    return data


class Transport:
    def __init__(self, account):
        self.account = account
        self.requests = []
        self.rows = {}
        self.files = {}
        self.fail_send = None

    def add_inbound(self):
        sid = key('MM')
        self.rows[sid] = {'sid': sid, 'from': CUSTOMER, 'to': BUSINESS, 'account_sid': self.account,
                          'direction': 'inbound', 'status': 'received', 'body': 'private',
                          'date_created': 'Mon, 15 Jan 2024 14:25:00 +0000', 'num_media': '2'}
        self.files[sid] = [{'sid': key('ME'), 'parent_sid': sid, 'account_sid': self.account,
                            'content_type': 'application/pdf'} for _ in range(2)]
        return sid

    def __call__(self, method, url, **kwargs):
        path = urlsplit(url).path.split(self.account + '/')[-1].removesuffix('.json')
        body = kwargs.get('data') or {}
        self.requests.append((method, path, body, kwargs.get('params') or {}))
        if path == 'Messages':
            if method == 'GET':
                return response({'messages': list(self.rows.values())})
            if self.fail_send == 'timeout':
                raise TimeoutError('request acknowledgement missing')
            if self.fail_send == 'rejected':
                return response({'message': 'Invalid media', 'code': 21620}, 400)
            sid = key('MM' if body.get('MediaUrl') else 'SM')
            self.rows[sid] = {
                'account_sid': self.account, 'from': body['From'], 'to': body['To'], 'direction': 'outbound-api',
                'status': 'scheduled' if 'SendAt' in body else 'queued', 'sid': sid, 'body': body.get('Body', ''),
                'messaging_service_sid': body.get('MessagingServiceSid'), 'num_media': str(len(body.get('MediaUrl', []))),
            }
            return response(self.rows[sid], 201)
        parts = path.split('/')
        sid = parts[1]
        if len(parts) == 2:
            if method == 'DELETE':
                del self.rows[sid]
                return response(status=204)
            if 'Status' in body:
                self.rows[sid]['status'] = body['Status']
            if 'Body' in body:
                self.rows[sid]['body'] = body['Body']
            return response(self.rows[sid])
        if parts[2] == 'Feedback':
            return response(dict(message_sid=sid, account_sid=self.account, outcome=body['Outcome']))
        if parts[2] == 'Media':
            if len(parts) == 3:
                return response({'media_list': self.files[sid]})
            item = next(item for item in self.files[sid] if item['sid'] == parts[3])
            if method == 'DELETE':
                self.files[sid].remove(item)
                return response(status=204)
            return response(item)
        raise AssertionError(path)


class Download:
    def __init__(self, content=PDF, redirect=None, mime='application/pdf'):
        self.data = content
        self.status_code = 302 if redirect else 200
        self.headers = {'Content-Type': mime, 'Content-Length': str(len(content)), 'Location': redirect}

    def iter_content(self, chunk_size):
        yield self.data

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass


@tagged('at_install', '-post_install')
class TestMessageMedia(TwilioTestCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.settings = cls.env['connect.settings'].sudo()
        cls.account = key('AC')
        cls.service = key('MG')
        set_system_param(cls.env, 'connect.api_url', 'https://messages.example.org/')
        cls.settings.invalidate_cache(['api_url'])
        for field, value in {
            'account_sid': cls.account, 'auth_token': 'fixture', 'twilio_auto_sync': False,
            'twilio_verify_requests': True, 'twilio_message_service_sid': cls.service,
            'twilio_allow_uploads': True, 'twilio_allow_message_removal': False,
        }.items():
            cls.settings.set_param(field, value)
        cls.panel = cls.settings.search([], limit=1)
        cls.env['connect.twilio.number'].create({'phone_number': BUSINESS})
        cls.alice = new_test_user(cls.env, login='twfilea',
                                  groups='base.group_user,base.group_partner_manager,connect.group_user')
        cls.bob = new_test_user(cls.env, login='twfileb', groups='base.group_user,connect.group_user')
        cls.partner = cls.env['res.partner'].create({'name': 'Customer', 'phone': CUSTOMER})
        cls.messages = cls.env['connect.message']
        cls.registry_files = cls.env['connect.twilio.message.media']

    def setUp(self):
        super().setUp()
        self.api = Transport(self.account)
        self.client = Client(self.account, 'fixture')
        self.startPatcher(patch.object(self.client.http_client, 'request', side_effect=self.api))
        self.startPatcher(patch.object(type(self.settings), 'get_client', return_value=self.client))
        self.startPatcher(patch.object(type(self.settings), '_get_message_provider', return_value='twilio'))

    def _receive(self, verified=True, **extra):
        sid = self.api.add_inbound()
        data = dict(inbound(self.account, sid, *(row['sid'] for row in self.api.files[sid])), **extra)
        for _ in range(2):
            self.messages._receive_twilio(data, verified=verified)
        msg = self.messages.search([('message_sid', '=', sid)])
        self.assertEqual(len(msg), 1)
        return msg

    def _send(self, customer=CUSTOMER, **kw):
        return self.messages.with_user(self.alice).send(customer, 'Test', outgoing_callerid=BUSINESS, **kw)

    def test_incoming_two_files_once_and_no_chatter_urls(self):
        msg = self._receive()
        self.assertEqual(msg.res_id, self.partner.id)
        self.assertEqual(msg.num_media, 2)
        self.assertFalse(msg.media_url)
        self.assertEqual(len(msg.twilio_media_ids), 2)
        self.assertEqual(msg.with_user(self.alice).twilio_files.count('Pending'), 2)
        chatter = self.env['mail.message'].search([('connect_message', '=', msg.id)])
        self.assertEqual(len(chatter), 1)
        self.assertNotIn('twilio.com', chatter.body)
        with patch('requests.Session.get', side_effect=[
                Download(redirect='https://mms.twiliocdn.com/signed'), Download(), Download()]) as get:
            self.registry_files._cron_download()
            self.assertEqual(get.call_count, 3)
            self.assertEqual(get.call_args_list[0].kwargs['auth'], (self.account, 'fixture'))
            self.assertIsNone(get.call_args_list[1].kwargs['auth'])
            self.assertFalse(get.call_args_list[1].kwargs['allow_redirects'])
        self.assertEqual(msg.with_user(self.alice).twilio_files.count('/twilio/media/file/'), 2)
        self.assertNotIn('ME', msg.with_user(self.alice).twilio_files)
        self.assertEqual(msg.twilio_media_ids.mapped('size'), [len(PDF), len(PDF)])
        msg.action_twilio_list_media()
        self.assertEqual(len(msg.twilio_media_ids), 2)
        self.assertEqual(msg.twilio_media_ids.mapped('state'), ['ready', 'ready'])

    def test_registry_and_document_access(self):
        msg = self._receive()
        with patch('requests.Session.get', return_value=Download()):
            self.registry_files._cron_download()
        alice = msg.with_user(self.alice)
        self.assertTrue(alice.twilio_files)
        self.assertTrue(compat.has_access(alice, 'read'))
        msg.twilio_unmatched = True
        self.assertFalse(compat.has_access(alice, 'read'))
        msg.twilio_unmatched = False
        self.assertTrue(compat.has_access(alice, 'read'))
        for op in ('read', 'write', 'create', 'unlink'):
            self.assertFalse(compat.has_access(self.registry_files.with_user(self.alice), op))
        with self.assertRaises(AccessError):
            alice.read(['twilio_media_ids'])
        with self.assertRaises(AccessError):
            alice.write({'res_id': self.alice.partner_id.id})
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            self.messages.with_user(self.alice).with_context(default_account_sid=self.account).create({
                'from_number': BUSINESS, 'to_number': CUSTOMER, 'status': 'received'})
        secret = self.env['connect.twilio.message_configuration'].create({
            'number': self.env['connect.twilio.number'].search([('phone_number', '=', BUSINESS)]).id})
        msg.write({'res_model': secret._name, 'res_id': secret.id})
        self.assertFalse(alice.twilio_files)
        with self.assertRaises(AccessError):
            alice.action_twilio_refresh()
        attachments = self.env['ir.attachment'].search([
            ('res_model', '=', self.registry_files._name), ('res_id', 'in', msg.twilio_media_ids.ids),
            ('res_field', '=', 'content')])
        self.assertEqual(len(attachments), 2)
        self.assertFalse(compat.has_access(attachments.with_user(self.alice), 'read'))
        with self.assertRaises(AccessError):
            attachments.with_user(self.alice).read(['raw'])
        msg.unlink()
        self.assertFalse(attachments.exists())

    def test_callback_never_controls_download_target(self):
        msg = self._receive(MediaUrl0='https://other.invalid/private', MediaUrl1='https://api.twilio.com/other')
        self.assertEqual(msg.twilio_media_ids.mapped('state'), ['blocked', 'blocked'])
        self.assertFalse(self._receive(verified=False).twilio_media_ids.filtered('sid'))
        with patch('requests.Session.get') as get:
            self.registry_files._cron_download()
            get.assert_not_called()
        self.assertFalse(self.api.requests)
        msg.action_twilio_list_media()
        self.assertEqual(msg.twilio_media_ids.mapped('state'), ['pending', 'pending'])

    def test_reject_other_parent_and_cdn(self):
        msg = self._receive()
        self.api.files[msg.message_sid][0]['parent_sid'] = key('MM')
        with patch('requests.Session.get', return_value=Download(redirect='https://other.invalid/blob')) as get:
            self.registry_files._cron_download()
            self.assertEqual(get.call_count, 1)
        self.assertEqual(msg.twilio_media_ids.mapped('state'), ['blocked', 'blocked'])
        self.assertFalse(msg.twilio_media_ids.filtered('content'))

    def test_bounded_download_and_retries(self):
        msg = self._receive()
        first, second = msg.twilio_media_ids
        with patch('requests.Session.get', side_effect=[Download(content=b'not a PDF'), TimeoutError()]):
            self.registry_files._cron_download()
        self.assertEqual(first.state, 'blocked')
        self.assertEqual(second.attempts, 1)
        with patch('requests.Session.get', side_effect=TimeoutError()):
            for _ in range(2):
                second.retry_at = False
                self.registry_files._cron_download()
        self.assertEqual(second.state, 'error')
        second.action_retry_download()
        bad = Download()
        bad.headers['Content-Length'] = '7000000'
        with patch('requests.Session.get', return_value=bad):
            self.registry_files._cron_download()
        self.assertEqual(second.state, 'blocked')
        self.assertEqual(msg.status, 'received')

    def test_schedule_in_utc_and_cancel_once(self):
        for delta in (timedelta(minutes=10), timedelta(days=36)):
            with self.assertRaises(ValidationError):
                self._send(twilio_send_at=fields.Datetime.now() + delta)
        self.assertFalse(self.api.requests)
        send_at = fields.Datetime.now() + timedelta(days=2)
        msg = self._send(twilio_send_at=send_at)
        payload = self.api.requests[0][2]
        self.assertEqual(payload['ScheduleType'], 'fixed')
        self.assertEqual(payload['SendAt'], send_at.strftime('%Y-%m-%dT%H:%M:%SZ'))
        self.assertEqual(payload['MessagingServiceSid'], self.service)
        self.assertFalse(compat.has_access(msg.with_user(self.bob), 'read'))
        msg.action_twilio_cancel()
        self.assertEqual(msg.status, 'canceled')
        self.assertEqual(self.api.requests[-1][2], {'Status': 'canceled'})
        with self.assertRaises(UserError):
            msg.action_twilio_cancel()
        self.messages.receive(dict(AccountSid=self.account, MessageSid=msg.message_sid, MessageStatus='queued'))
        self.assertEqual(msg.status, 'canceled')

    def test_late_cancel_reconciles_without_a_post(self):
        msg = self._send(twilio_send_at=fields.Datetime.now() + timedelta(hours=2))
        self.api.rows[msg.message_sid]['status'] = 'delivered'
        msg.action_twilio_cancel()
        self.assertEqual(msg.status, 'delivered')
        self.assertEqual(self.api.requests[-1][0], 'GET')
        self.api.rows[msg.message_sid]['status'] = 'sent'
        msg.action_twilio_refresh()
        self.assertEqual(msg.status, 'delivered')
        self.api.rows[msg.message_sid]['to'] = BUSINESS
        with self.assertRaises(UserError):
            msg.action_twilio_refresh()

    def test_feedback_requires_enrollment_and_deliberate_confirmation(self):
        msg = self._send(twilio_feedback=True)
        self.assertEqual(self.api.requests[-1][2]['ProvideFeedback'], 'true')
        with self.assertRaises(UserError):
            msg.action_twilio_feedback()
        self.api.rows[msg.message_sid]['status'] = 'delivered'
        msg.action_twilio_refresh()
        self.assertEqual(msg.twilio_feedback, 'pending')
        msg.action_twilio_feedback()
        self.assertEqual(self.api.requests[-1][2], {'Outcome': 'confirmed'})
        self.assertEqual(msg.twilio_feedback, 'confirmed')
        with self.assertRaises(UserError):
            msg.action_twilio_feedback()
        with self.assertRaises(UserError):
            self._send().action_twilio_feedback()

    def test_search_recover_and_original_timestamp(self):
        sid = self.api.add_inbound()
        call_sid = key('CA')
        self.panel.twilio_recover_sid = call_sid
        self.panel.twilio_search_from = CUSTOMER
        self.panel.action_twilio_search_messages()
        self.assertEqual(self.api.requests[-1][-1]['From'], CUSTOMER)
        self.assertIn(sid, self.panel.twilio_search_result)
        self.assertNotIn('private', self.panel.twilio_search_result)
        self.assertFalse(self.messages.search([('message_sid', '=', sid)]))
        self.panel.twilio_recover_message_sid = sid
        action = self.panel.with_context(
            twilio_recovery=[self.account, 'us1', sid]).action_twilio_recover_message()
        self.assertEqual(action['res_id'], self.panel.action_twilio_recover_message()['res_id'])
        self.assertEqual(self.panel.twilio_recover_sid, call_sid)
        msg = self.messages.browse(action['res_id'])
        self.assertEqual(len(msg.twilio_media_ids), 2)
        self.assertEqual(fields.Datetime.to_string(msg.twilio_received_at), '2024-01-15 14:25:00')
        self.assertEqual(self.env['mail.message'].search_count([('connect_message', '=', msg.id)]), 1)
        self.assertFalse(self.env['connect.twilio.whatsapp.permission'].search([('message_sid', '=', sid)]))

    def test_recovered_whatsapp_does_not_reopen_window(self):
        sid = self.api.add_inbound()
        sender = self.env['connect.whatsapp_sender'].create({'number': BUSINESS, 'status': 'ONLINE'})
        self.api.rows[sid].update({'from': 'whatsapp:' + CUSTOMER, 'to': 'whatsapp:' + BUSINESS})
        self.panel.twilio_recover_message_sid = sid
        self.panel.action_twilio_recover_message()
        with self.assertRaisesRegex(ValidationError, '24-hour'):
            sender.send_whatsapp(CUSTOMER, 'late response')

    def test_remote_removal_keeps_private_copies(self):
        msg = self._receive()
        with patch('requests.Session.get', return_value=Download()):
            self.registry_files._cron_download()
        item = msg.twilio_media_ids[0]
        for action in (msg.action_twilio_redact, msg.action_twilio_delete, item.action_delete_remote):
            with self.assertRaises(AccessError):
                action()
        self.settings.set_param('twilio_allow_message_removal', True)
        with self.assertRaises(AccessError):
            msg.with_user(self.alice).action_twilio_delete()
        item.action_delete_remote()
        self.assertTrue(item.removed)
        self.assertTrue(item.content)
        msg.action_twilio_redact()
        self.assertEqual(self.api.requests[-1][2], {'Body': ''})
        self.assertTrue(msg.twilio_redacted)
        msg.action_twilio_delete()
        self.assertTrue(msg.twilio_deleted)
        self.assertEqual(msg.body, 'two files')
        self.assertNotIn(msg.message_sid, self.api.rows)
        self.assertEqual(msg.with_user(self.alice).twilio_files.count('/twilio/media/file/'), 2)
        with self.assertRaises(ValidationError):
            msg.action_twilio_refresh()

    def test_files_are_locked_before_the_remote_copy_is_removed(self):
        msg = self._receive()
        self.settings.set_param('twilio_allow_message_removal', True)
        locked = []

        def lock(files):
            self.assertFalse([call for call in self.api.requests if call[0] == 'DELETE'][len(locked):])
            locked.append(files)

        item = msg.twilio_media_ids[0]
        with patch.object(type(self.registry_files), '_lock_files', autospec=True, side_effect=lock):
            item.action_delete_remote()
            msg.action_twilio_delete()
        self.assertEqual(locked, [item, msg.twilio_media_ids])

    def test_no_send_without_document_write_access(self):
        with self.assertRaises(AccessError):
            self.messages.with_user(self.bob).send(CUSTOMER, 'Test', res_model='res.partner',
                                                    res_id=self.partner.id, outgoing_callerid=BUSINESS)
        self.assertFalse(self.api.requests)

    def test_ambiguous_documents_require_a_scoped_reply(self):
        second = self.env['res.partner'].create({'name': 'Different document'})
        sent = [self._send(res_model='res.partner', res_id=p.id) for p in (self.alice.partner_id, second)]
        msg = self._receive()
        self.assertTrue(msg.twilio_unmatched)
        self.assertFalse(msg.res_id or msg.partner)
        self.assertFalse(compat.has_access(msg.with_user(self.alice), 'read'))
        quoted = self._receive(OriginalRepliedMessageSid=sent[0].message_sid)
        self.assertEqual(quoted.res_id, self.alice.partner_id.id)
        self.assertFalse(quoted.twilio_unmatched)
        own = self._receive(OriginalRepliedMessageSid=quoted.message_sid)
        self.assertEqual((own.parent_message, own.res_id), (quoted, self.alice.partner_id.id))
        self.assertFalse(own.twilio_unmatched)
        self.assertTrue(self._receive(OriginalRepliedMessageSid=msg.message_sid).twilio_unmatched)
        other = self._receive(OriginalRepliedMessageSid=key('SM'))
        self.assertTrue(other.twilio_unmatched)

    def test_replies_keep_the_document_after_legacy_and_unlinked_sends(self):
        target = self.alice.partner_id
        legacy = self._send(res_model='res.partner', res_id=target.id)
        # Receipts created before company scoping have no company.
        legacy.sudo().twilio_company_id = False
        self._send(res_model='res.partner', res_id=target.id)
        # The web phone sends without a document.
        self._send()
        msg = self._receive()
        self.assertFalse(msg.twilio_unmatched)
        self.assertEqual((msg.res_model, msg.res_id), ('res.partner', target.id))
        self.assertEqual(msg.twilio_company_id, self.env.company)
        self.assertTrue(compat.has_access(msg.with_user(self.alice), 'read'))

    def test_unlinked_send_from_another_company_stays_ambiguous(self):
        self._send(res_model='res.partner', res_id=self.alice.partner_id.id)
        other = self._send()
        other.sudo().twilio_company_id = self.env['res.company'].create({'name': 'Second office'})
        msg = self._receive()
        self.assertTrue(msg.twilio_unmatched)
        self.assertFalse(msg.res_id)

    def test_same_phone_in_two_companies_has_no_automatic_target(self):
        company = self.env['res.company'].create({'name': 'Second office'})
        self.env['res.partner'].create({'name': 'Other customer', 'phone': CUSTOMER, 'company_id': company.id})
        msg = self._receive()
        self.assertTrue(msg.twilio_unmatched)
        self.assertFalse(msg.partner or msg.res_id)
        self.assertFalse(self.env['mail.message'].search([('connect_message', '=', msg.id)]))

    def _wizard(self, count=2, customer=CUSTOMER):
        wizard = self.env['sms.composer'].with_user(self.alice).create({
            'composition_mode': 'numbers', 'recipient_single_number_itf': customer,
            'outgoing_callerid': BUSINESS, 'body': 'Test'})
        files = self.env['ir.attachment'].with_user(self.alice).create([{
            'name': 'upload-%s.pdf' % index, 'raw': PDF, 'res_model': wizard._name, 'res_id': wizard.id,
        } for index in range(count)])
        wizard.twilio_upload_ids = files
        return wizard, files

    def _stage(self, wizard, customer=CUSTOMER):
        with patch.object(type(self.messages), '_twilio_after_commit', autospec=True) as staged:
            msg = self._send(customer=customer, twilio_composer_id=wizard.id)
        self.assertFalse(self.api.requests)
        self.assertFalse(msg.message_sid)
        self.assertEqual(msg.status, 'unconfirmed')
        return msg.sudo(), staged.call_args.args[-1]

    def test_verified_opt_out_between_staging_and_delivery(self):
        wizard, _ = self._wizard(customer=EXCLUDED_PHONE)
        msg, payload = self._stage(wizard, customer=EXCLUDED_PHONE)
        self.messages._receive_twilio(dict(AccountSid=msg.account_sid, MessageSid=key('SM'), From=EXCLUDED_PHONE,
                                           To=BUSINESS, SmsStatus='received', Body='STOP'), verified=True)
        msg._twilio_submit_files(payload)
        self.assertFalse(self.api.requests)
        self.assertEqual(msg.status, 'failed')
        self.assertNotIn('opted out', msg.error_message)
        self.assertIn('opted out', msg.with_user(self.alice).twilio_exclusion_notice)
        self.assertFalse(msg.twilio_upload_attempted)
        self.assertFalse(any(msg.twilio_media_ids.mapped('fetch_digest')))

    def test_new_phone_exclusion_between_staging_and_delivery(self):
        wizard, _ = self._wizard(customer=EXCLUDED_PHONE)
        msg, payload = self._stage(wizard, customer=EXCLUDED_PHONE)
        self.env['phone.blacklist'].sudo().create({'number': EXCLUDED_PHONE})
        msg._twilio_submit_files(payload)
        self.assertFalse(self.api.requests)
        self.assertEqual(msg.status, 'failed')
        self.assertNotIn('phone blacklist', msg.error_message)
        self.assertIn('phone blacklist', msg.with_user(self.alice).twilio_exclusion_notice)
        self.assertFalse(msg.twilio_upload_attempted)
        self.assertEqual(len(msg.twilio_media_ids), 2)
        self.assertFalse(any(msg.twilio_media_ids.mapped('fetch_digest')))

    def test_phone_exclusion_prevents_reservation(self):
        wizard, files = self._wizard(customer=EXCLUDED_PHONE)
        self.env['phone.blacklist'].sudo().create({'number': EXCLUDED_PHONE})
        with self.assertRaisesRegex(ValidationError, 'phone blacklist'):
            self._send(customer=EXCLUDED_PHONE, twilio_composer_id=wizard.id)
        self.assertEqual(len(files.exists()), 2)
        self.assertFalse(self.api.requests)

    def test_uploads_reserve_then_post_once(self):
        wizard, files = self._wizard()
        msg, payload = self._stage(wizard)
        self.assertFalse(files.exists())
        self.assertEqual(len(set(payload['media_url'])), 2)
        self.assertNotIn('fetch', msg.with_user(self.alice).twilio_files)
        self.assertFalse(msg.with_user(self.bob)._twilio_can_read_files())
        msg._twilio_submit_files(payload)
        msg._twilio_submit_files(payload)
        self.assertEqual(len(self.api.requests), 1)
        self.assertEqual(self.api.requests[0][2]['MediaUrl'], payload['media_url'])
        self.assertEqual(msg.message_type, 'mms')
        self.assertEqual(msg.status, 'queued')
        first, second = msg.twilio_media_ids
        token = payload['media_url'][0].split('/')[-1]
        self.assertTrue(first._fetch_allowed(token))
        self.assertFalse(second._fetch_allowed(token))
        first.expires_at = fields.Datetime.now()
        self.assertFalse(first._fetch_allowed(token))

    def test_retry_once_per_receipt_keeps_feedback_and_requires_the_sender(self):
        msg = self._send(twilio_feedback=True)
        msg.sudo()._apply_twilio_status('undelivered', '30003', 'unavailable')
        with self.assertRaises(AccessError):
            msg.with_user(self.bob).action_retry()
        with self.assertRaises(AccessError):
            msg.twilio_retried = True
        self.api.fail_send = 'rejected'
        with self.assertRaises(ValidationError):
            msg.action_retry()
        self.assertFalse(msg.twilio_retried)
        self.api.fail_send = None
        msg.action_retry()
        self.assertTrue(msg.twilio_retried)
        method, path, original, params = self.api.requests[0]
        self.assertEqual(self.api.requests[-1], (method, path, dict(original, Attempt=2), params))
        self.assertTrue(self.api.requests[-1][2]['ProvideFeedback'])
        with self.assertRaisesRegex(ValidationError, 'was retried'):
            msg.action_retry()
        self.assertEqual(len(self.api.requests), 3)
        new = self.messages.search([('account_sid', '=', self.account), ('id', '!=', msg.id)])
        self.assertEqual(new.twilio_feedback, 'pending')
        self.assertFalse(new.twilio_retried)
        self.assertEqual(new.sender_user, self.alice)

    def test_ownerless_failure_does_not_authorize_an_operator_retry(self):
        msg = self._send()
        msg.sudo().write({'sender_user': False, 'status': 'failed'})
        self.assertFalse(msg.twilio_own_send)
        with self.assertRaises(AccessError):
            msg.action_retry()
        self.assertEqual(len(self.api.requests), 1)
        msg.with_user(self.env.ref('base.user_root')).action_retry()
        self.assertEqual(len(self.api.requests), 2)

    def test_missing_retry_response_consumes_the_retry(self):
        msg = self._send()
        msg.sudo()._apply_twilio_status('failed', '30003', 'unavailable')
        self.api.fail_send = 'timeout'
        msg.action_retry()
        with self.assertRaisesRegex(ValidationError, 'was retried'):
            msg.action_retry()
        self.assertEqual(len(self.api.requests), 2)
        new = self.messages.search([('account_sid', '=', self.account), ('id', '!=', msg.id)])
        self.assertEqual(new.status, 'unconfirmed')
        self.assertFalse(new.message_sid)

    def test_retry_never_sends_a_scheduled_message_immediately(self):
        msg = self._send(twilio_send_at=fields.Datetime.now() + timedelta(days=1))
        msg.sudo()._apply_twilio_status('failed', '30003', 'unavailable')
        with self.assertRaisesRegex(ValidationError, 'choose a new time'):
            msg.action_retry()
        self.assertFalse(msg.twilio_retried)
        self.assertEqual(len(self.api.requests), 1)

    def test_timeout_keeps_immediate_text_for_manual_receipt_matching(self):
        self.api.fail_send = 'timeout'
        with patch.object(type(self.settings), 'connect_notify') as notify:
            msg = self._send(res_model='res.partner', res_id=self.partner.id)
        self.assertEqual(msg.status, 'unconfirmed')
        self.assertFalse(msg.message_sid)
        self.assertTrue(msg.has_error)
        self.assertTrue(notify.call_args.kwargs['sticky'])
        self.assertEqual(notify.call_args.kwargs['notify_uid'], self.alice.id)
        self.assertFalse(self.env['mail.message'].search_count([('connect_message', '=', msg.id)]))
        msg.action_retry()
        self.assertEqual(len(self.api.requests), 1)
        msg = msg.with_user(self.env.user)
        self.assertTrue(msg.twilio_can_match)
        sid = key('SM')
        self.api.rows[sid] = dict(account_sid=self.account, sid=sid, to=CUSTOMER, direction='outbound-api',
                                  status='queued', body='Test', num_media='0',
                                  date_created=format_datetime(msg.create_date.replace(tzinfo=timezone.utc)),
                                  **{'from': BUSINESS})
        msg.twilio_candidate_sid = sid
        self.messages.receive(dict(AccountSid=self.account, MessageSid=sid, MessageStatus='delivered'))
        msg.action_twilio_match_send()
        self.assertEqual((msg.message_sid, msg.status), (sid, 'delivered'))
        self.assertFalse(msg.has_error or msg.error_message or msg.twilio_can_match)
        self.assertEqual(self.env['mail.message'].search_count([('connect_message', '=', msg.id)]), 1)
        self.assertEqual([r[0] for r in self.api.requests], ['POST', 'GET'])

    def test_cannot_infer_scheduled_time_or_feedback_from_a_receipt(self):
        self.api.fail_send = 'timeout'
        for option in ({'twilio_send_at': fields.Datetime.now() + timedelta(days=1)},
                       {'twilio_feedback': True}):
            msg = self._send(**option).with_user(self.env.user)
            self.assertEqual(msg.status, 'unconfirmed')
            self.assertFalse(msg.twilio_can_match)
            msg.twilio_candidate_sid = key('SM')
            with self.assertRaises(ValidationError):
                msg.action_twilio_match_send()
        self.assertEqual([r[0] for r in self.api.requests], ['POST', 'POST'])

    def test_old_account_suppresses_actions_but_preserves_permitted_files(self):
        msg = self._receive()
        with patch('requests.Session.get', return_value=Download()):
            self.registry_files._cron_download()
        self.settings.set_param('account_sid', key('AC'))
        card = msg.with_user(self.alice)
        self.assertFalse(card.twilio_current_account or card.twilio_can_access)
        self.assertTrue(card.twilio_files)
        with self.assertRaises(ValidationError):
            card.action_twilio_refresh()
        file = msg.twilio_media_ids[0]
        file.state = 'error'
        with self.assertRaises(UserError):
            file.action_retry_download()

    def test_recover_requires_a_number_in_the_same_account(self):
        sid = self.api.add_inbound()
        number = self.env['connect.twilio.number'].search([('phone_number', '=', BUSINESS)])
        number.twilio_account_sid = key('AC')
        self.panel.twilio_recover_message_sid = sid
        with self.assertRaises(ValidationError):
            self.panel.action_twilio_recover_message()
        self.assertFalse(self.messages.search_count([('message_sid', '=', sid)]))

    def test_timeout_keeps_reservation_without_an_automatic_retry(self):
        self.api.fail_send = 'timeout'
        wizard, _ = self._wizard()
        msg, payload = self._stage(wizard)
        msg._twilio_submit_files(payload)
        msg._twilio_submit_files(payload)
        self.assertEqual(msg.status, 'unconfirmed')
        self.assertTrue(msg.has_error)
        self.assertEqual(len(self.api.requests), 1)
        self.assertFalse(msg.message_sid)
        self.assertNotIn('/fetch/', msg.error_message)

    def test_unconfirmed_lookup_does_not_send_and_recovers_early_receipts(self):
        wizard, _ = self._wizard()
        msg, payload = self._stage(wizard)
        msg = msg.with_user(self.env.user)
        sid = key('MM')
        row = self.api.rows[sid] = {
            'account_sid': self.account, 'from': BUSINESS, 'to': CUSTOMER, 'direction': 'outbound-api',
            'status': 'queued', 'sid': sid, 'body': 'other message', 'num_media': '2',
            'date_created': format_datetime(msg.create_date.replace(tzinfo=timezone.utc))}
        msg.twilio_candidate_sid = sid
        with self.assertRaises(AccessError):
            msg.with_user(self.alice).action_twilio_match_send()
        with self.assertRaises(UserError):
            msg.action_twilio_match_send()
        self.assertFalse(msg.message_sid)
        row['body'] = 'Test'
        self.messages.receive(dict(AccountSid=self.account, MessageSid=sid, MessageStatus='delivered'))
        msg.action_twilio_match_send()
        self.assertEqual(msg.message_sid, sid)
        self.assertEqual(msg.status, 'delivered')
        msg._twilio_submit_files(payload)
        self.assertTrue(all(call[0] == 'GET' for call in self.api.requests))

    def test_deleted_document_stops_files_even_for_a_privileged_worker(self):
        wizard, _ = self._wizard()
        with patch.object(type(self.messages), '_twilio_after_commit', autospec=True) as staged:
            msg = self._send(res_id=self.partner.id, res_model='res.partner', twilio_composer_id=wizard.id)
        self.partner.unlink()
        msg = msg.sudo()
        msg._twilio_submit_files(staged.call_args.args[-1])
        self.assertEqual(msg.status, 'failed')
        self.assertIn('linked document', msg.error_message)
        self.assertFalse(msg.twilio_media_ids.filtered('fetch_digest'))
        self.assertFalse(self.api.requests)

    def test_inactive_author_stops_files(self):
        wizard, _ = self._wizard()
        msg, payload = self._stage(wizard)
        self.alice.active = False
        msg._twilio_submit_files(payload)
        self.assertFalse(msg.twilio_upload_attempted)
        self.assertEqual(msg.status, 'failed')
        self.assertFalse(self.api.requests)

    def test_provider_change_stops_files(self):
        wizard, _ = self._wizard()
        msg, payload = self._stage(wizard)
        with patch.object(type(self.settings), '_get_message_provider', return_value='other'):
            msg._twilio_submit_files(payload)
        self.assertEqual(msg.status, 'failed')
        self.assertFalse(self.api.requests)

    def _stage_whatsapp_file(self):
        sender = self.env['connect.whatsapp_sender'].create({'number': BUSINESS, 'status': 'ONLINE'})
        wizard = self.env['connect.whatsapp_composer'].with_user(self.alice).create({
            'whatsapp_sender_id': sender.id, 'phone': CUSTOMER})
        wizard.twilio_upload_ids = self.env['ir.attachment'].with_user(self.alice).create({
            'name': 'invoice.pdf', 'raw': PDF, 'res_model': wizard._name, 'res_id': wizard.id})
        sid = key('SM')
        self.messages._receive_twilio(dict(inbound(self.account, sid),
            From='whatsapp:' + CUSTOMER, To='whatsapp:' + BUSINESS), verified=True)
        with patch.object(type(self.messages), '_twilio_after_commit', autospec=True) as staged:
            wizard.action_send_whatsapp()
        return sender, self.messages.search([('message_sid', '=', sid)]), staged.call_args.args

    def test_new_whatsapp_registration_stops_reserved_upload(self):
        sender, incoming, (msg, payload) = self._stage_whatsapp_file()
        sender.sid = key('XE')
        msg._twilio_submit_files(payload)
        self.assertEqual(msg.status, 'failed')
        self.assertFalse(msg.twilio_media_ids.fetch_digest)
        self.assertFalse(self.api.requests)

    def test_closed_whatsapp_window_stops_reserved_upload(self):
        sender, incoming, (msg, payload) = self._stage_whatsapp_file()
        incoming.twilio_received_at = fields.Datetime.now() - timedelta(days=1)
        msg._twilio_submit_files(payload)
        self.assertIn('24-hour WhatsApp window', msg.error_message)
        self.assertEqual(msg.status, 'failed')
        self.assertFalse(msg.twilio_media_ids.fetch_digest)
        self.assertFalse(self.api.requests)

    def test_whatsapp_media_only_in_window_and_scheduled_template(self):
        sender = self.env['connect.whatsapp_sender'].create({'number': BUSINESS, 'status': 'ONLINE'})
        wizard = self.env['connect.whatsapp_composer'].with_user(self.alice).create({
            'whatsapp_sender_id': sender.id, 'phone': CUSTOMER})
        item = self.env['ir.attachment'].with_user(self.alice).create({
            'name': 'invoice.pdf', 'raw': PDF, 'res_model': wizard._name, 'res_id': 0})
        wizard.twilio_upload_ids = item
        with self.assertRaisesRegex(ValidationError, '24-hour'):
            wizard.action_send_whatsapp()
        self.messages._receive_twilio(dict(inbound(self.account, key('SM')),
            From='whatsapp:' + CUSTOMER, To='whatsapp:' + BUSINESS), verified=True)
        with patch.object(type(self.messages), '_twilio_after_commit', autospec=True) as staged:
            wizard.action_send_whatsapp()
        msg, payload = staged.call_args.args
        self.assertEqual(payload['from_'], 'whatsapp:' + BUSINESS)
        self.assertEqual(payload['to'], 'whatsapp:' + CUSTOMER)
        self.assertNotIn('body', payload)
        self.assertEqual(len(payload['media_url']), 1)
        msg._twilio_submit_files(payload)
        self.assertEqual(msg.status, 'queued')
        template = self.env['connect.message_content_template'].with_context(skip_twilio_create=True).create({
            'sid': key('HX'), 'friendly_name': 'notification', 'language': self.env.ref('base.lang_en').id,
            'content_type': 'twilio/text', 'body': 'Hello {{1}}', 'status': 'approved'})
        extra = self.env['ir.attachment'].create({'name': 'second.pdf', 'raw': PDF, 'res_model': wizard._name})
        draft = self.env['connect.whatsapp_composer'].new({
            'whatsapp_sender_id': sender.id, 'phone': CUSTOMER, 'twilio_upload_ids': [(6, 0, extra.ids)]})
        draft.content_template_id = template
        draft._onchange_content_template()
        self.assertFalse(draft.twilio_upload_ids)
        scheduled = sender.send_whatsapp(CUSTOMER, 'Hello Alice', content_sid=template.sid,
            content_variables='{"1":"Alice"}', send_at=fields.Datetime.now() + timedelta(days=1))
        self.assertEqual(scheduled.status, 'scheduled')
        self.assertEqual(self.api.requests[-1][2]['ContentSid'], template.sid)
        self.assertEqual(self.api.requests[-1][2]['ContentVariables'], '{"1":"Alice"}')
        self.assertNotIn('Body', self.api.requests[-1][2])

    def test_uploads_reject_wrong_owner_size_and_template(self):
        wizard, files = self._wizard(1)
        with self.assertRaises(AccessError):
            self.messages.with_user(self.bob).send(CUSTOMER, 'Test', outgoing_callerid=BUSINESS,
                                                    twilio_composer_id=wizard.id)
        with self.assertRaises(ValidationError):
            self._send(twilio_send_at=fields.Datetime.now() + timedelta(days=1), twilio_composer_id=wizard.id)
        files.sudo().raw = PDF + b'x' * 500_000
        with self.assertRaises(ValidationError):
            self._send(twilio_composer_id=wizard.id)
        files.sudo().write({'raw': PDF, 'public': True})
        with self.assertRaises(AccessError):
            self._send(twilio_composer_id=wizard.id)
        self.assertFalse(self.api.requests)


@tagged('post_install', '-at_install')
class TestMediaHTTP(HttpCase):
    def test_signed_ingest_and_file_access(self):
        account, sid = key('AC'), key('MM')
        user = new_test_user(self.env, login='file-reader', password='local', groups='base.group_user,connect.group_user')
        settings = self.env['connect.settings'].sudo()
        for field, value in {'twilio_signature_mode': 'token', 'account_sid': account,
                             'twilio_verify_requests': True, 'auth_token': 'fixture'}.items():
            settings.set_param(field, value)
        data = inbound(account, sid, key('ME'), key('ME'))
        url = self.base_url() + '/twilio/webhook/message'
        headers = {'X-Twilio-Signature': RequestValidator('fixture').compute_signature(
            url.replace('http:', 'https:'), data)}
        self.url_open(url, data=dict(data, Body='changed'), headers=headers)
        messages = self.env['connect.message']
        self.assertFalse(messages.search([('message_sid', '=', sid)]))
        for _ in range(2):
            self.url_open(url, data=data, headers=headers)
        msg = messages.search([('message_sid', '=', sid)])
        self.assertEqual(len(msg), 1)
        self.assertEqual(len(msg.twilio_media_ids), 2)
        msg.twilio_media_ids.write({'content': binary_value(PDF), 'size': len(PDF), 'state': 'ready'})
        self.authenticate(user.login, 'local')
        for item in msg.twilio_media_ids:
            route = '/twilio/media/file/%s/%s' % (msg.id, item.id)
            result = self.url_open(route)
            self.assertEqual(result.content, PDF)
            self.assertEqual(result.headers['Content-Type'], 'application/pdf')
            self.assertIn('no-store', result.headers['Cache-Control'])
            raw = self.url_open('/web/content/connect.twilio.message.media/%s/content' % item.id)
            self.assertNotEqual(raw.content, PDF)
            attachment = self.env['ir.attachment'].search([
                ('res_model', '=', item._name), ('res_id', '=', item.id), ('res_field', '=', 'content')])
            self.assertEqual(len(attachment), 1)
            raw = self.url_open('/web/content/%s?download=true' % attachment.id)
            self.assertNotEqual(raw.content, PDF)
        msg.write({'res_model': 'connect.settings', 'res_id': settings.search([], limit=1).id})
        self.assertEqual(self.url_open(route).status_code, 404)

    def test_short_lived_provider_route(self):
        import hashlib
        import secrets

        account = key('AC')
        settings = self.env['connect.settings'].sudo()
        settings.set_param('account_sid', account)
        settings.set_param('twilio_allow_uploads', True)
        msg = self.env['connect.message'].create({'account_sid': account, 'from_number': BUSINESS,
            'to_number': CUSTOMER, 'sender_user': self.env.uid, 'status': 'unconfirmed'})
        key_value = secrets.token_urlsafe(32)
        row = self.env['connect.twilio.message.media'].create({
            'message_id': msg.id, 'upload': True, 'position': 1, 'state': 'ready', 'filename': 'invoice.pdf',
            'content': binary_value(PDF), 'size': len(PDF), 'mimetype': 'application/pdf',
            'expires_at': fields.Datetime.now() + timedelta(minutes=10),
            'fetch_digest': hashlib.sha256(key_value.encode()).hexdigest()})
        base = '/twilio/media/fetch/%d/' % row.id
        self.assertEqual(self.url_open(base + 'a' * 43).status_code, 404)
        self.assertEqual(self.url_open(base + key_value).content, PDF)
        row.expires_at = fields.Datetime.now()
        self.assertEqual(self.url_open(base + key_value).status_code, 404)
