from odoo.addons.connect import compat
import time
from unittest.mock import patch
from xml.etree import ElementTree

from odoo.exceptions import AccessError, ValidationError
from odoo.tests import tagged

from ..models.queue_agent import SIGNED_DOMAIN
from ..models.texml_response import VoiceResponse
from .common import TelnyxTestCommon


@tagged('post_install', '-at_install')
class TestTelnyxMailbox(TelnyxTestCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env['connect.settings'].sudo().set_param('telnyx_verify_requests', True)
        cls.first = cls._create_web_phone_user('mailbox_agent')
        cls.second = cls._create_web_phone_user('mailbox_second')
        cls.other = cls._create_web_phone_user('mailbox_outside')
        for person in (cls.first, cls.second, cls.other):
            cls._grant_group(person.user, 'connect.group_user')
            person.user.email = person.user.login + '@example.test'
        cls.boxes = cls.env['connect.telnyx.mailbox']
        cls.messages = cls.env['connect.telnyx.voicemail']
        cls.personal = cls.boxes.create({'name': 'Personal', 'owner_id': cls.first.user.id})
        cls.shared = cls.boxes.create({
            'name': 'Shared', 'kind': 'shared',
            'member_ids': [(6, 0, (cls.first.user | cls.second.user).ids)]})
        cls.ext = cls.env['connect.telnyx.exten'].create({
            'number': '8766', 'dst': 'connect.telnyx.mailbox,%s' % cls.shared.id})
        cls.webhook = cls.env.ref('connect.user_connect_webhook')
        cls.call = cls.env['connect.call'].create({'caller': '+12025550129', 'status': 'in-progress'})
        cls.channel = cls.env['connect.channel'].create({
            'call': cls.call.id, 'status': 'in-progress', 'sid': 'mailbox-test', 'caller': cls.call.caller})
        cls.payload = {
            'CallSid': cls.channel.sid, 'RecordingSid': 'test-voicemail',
            'RecordingDuration': '6', 'RecordingUrl': 'https://example.test/temporary'}

    def signed(self, record):
        return record.with_user(self.webhook).sudo().with_context(telnyx_signed_domain=SIGNED_DOMAIN)

    def test_assignment_controls_messages_folders_and_extensions(self):
        message, personal = self.messages.create([
            {'mailbox_id': self.shared.id, 'recording_id': 'shared', 'call_id': self.call.id},
            {'mailbox_id': self.personal.id, 'recording_id': 'personal'}])
        for person, expected in ((self.first, message | personal), (self.second, message),
                                 (self.other, self.messages)):
            visible = self.messages.with_user(person.user).search([('id', 'in', (message | personal).ids)])
            self.assertEqual(set(visible.ids), set(expected.ids))
            self.assertEqual(compat.has_access(self.ext.with_user(person.user), 'read'), person != self.other)
        reader = message.with_user(self.second.user)
        self.assertIn('/telnyx/mailbox/message/', reader.player)
        self.assertEqual(self.shared.with_user(self.second.user).inbox_count, 1)
        self.assertEqual(self.shared.with_user(self.second.user).open_messages()['domain'],
                         [('mailbox_id', '=', self.shared.id)])
        # Check the RPC boundary. On Odoo 18 a Python attribute can come
        # from a cache populated by the privileged message creation above.
        for row, name in ((reader, 'recording_id'), (reader, 'call_id'), (reader.mailbox_id, 'member_ids')):
            with self.subTest(field=name):
                self.assertNotIn(name, row.fields_get())
                with self.assertRaises(AccessError):
                    row.read([name])
        for action in (lambda: reader.write({'folder': 'saved'}), reader.unlink,
                       lambda: reader.mailbox_id.write({'name': 'Other'}),
                       lambda: personal.with_user(self.second.user).action_save(),
                       lambda: (message | personal).with_user(self.second.user).action_save()):
            with self.assertRaises(AccessError):
                action()
        self.assertEqual(message.folder, 'inbox')
        reader.action_archive_message()
        self.assertEqual(message.with_user(self.first.user).folder, 'archive')
        reader.action_save()
        self.assertEqual(message.folder, 'saved')
        reader.action_inbox()
        self.assertEqual(message.folder, 'inbox')
        with self.assertRaises(ValidationError):
            reader.action_move('trash')
        self.shared.member_ids = self.first.user
        with self.assertRaises(AccessError):
            reader.action_save()
        with self.assertRaises(AccessError):
            reader._audio_url()

    def test_multi_company_membership_and_history(self):
        other = self.env['res.company'].create({'name': 'Mailbox Office'})
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            self.boxes.create({'name': 'Missing', 'company_id': other.id, 'owner_id': self.first.user.id})
        self.first.user.write({'company_ids': [(4, other.id)]})
        second = self.boxes.create({'name': 'Second office', 'company_id': other.id,
                                    'owner_id': self.first.user.id})
        msg = self.messages.create({'mailbox_id': second.id, 'recording_id': 'personal-office'})
        for record in (second, msg):
            record = record.with_user(self.first.user)
            self.assertFalse(compat.has_access(record.with_context(allowed_company_ids=[self.env.company.id]), 'read'))
            self.assertTrue(compat.has_access(record.with_context(allowed_company_ids=[other.id]), 'read'))
        with self.assertRaises(ValidationError):
            second.write({'company_id': self.env.company.id})

    def test_config_checks(self):
        for values in ({'kind': 'shared'}, {'owner_id': self.other.user.id, 'kind': 'shared'},
                       {'owner_id': self.other.user.id, 'max_seconds': 0},
                       {'owner_id': self.other.user.id, 'greeting': ' '}):
            with self.assertRaises(ValidationError), self.env.cr.savepoint():
                self.boxes.create(dict(values, name='Invalid'))

    def test_personal_voicemail_uses_call_company_and_blocks_unrelated_box(self):
        company = self.env['res.company'].create({'name': 'Remote office'})
        self.first.user.write({'company_ids': [(4, company.id)]})
        office = self.boxes.create({'name': 'Second office', 'company_id': company.id,
                                    'owner_id': self.first.user.id})
        self.call.routing_company_id = company
        self.assertIn('<Hangup', str(self.signed(self.ext)._render(self.payload)))
        self.assertFalse(self.call.telnyx_mailbox_id)
        response = VoiceResponse()
        self.signed(self.first)._telnyx_render_voicemail(response, self.payload, {})
        self.assertIn('<Record', str(response))
        self.assertEqual(self.call.telnyx_mailbox_id, office)
        self.assertEqual(self.call.company_id, company)
        self.signed(self.call)._handle_mailbox_callback(self.payload)
        message = self.messages.search([('call_id', '=', self.call.id)])
        self.assertEqual(message.company_id, company)
        self.assertEqual(message.mailbox_id, office)
        self.assertFalse(compat.has_access(message.with_user(self.first.user).with_context(
            allowed_company_ids=[self.env.company.id]), 'read'))

    def test_menu_waits_for_silence_before_binding_voicemail(self):
        flow = self.env['connect.telnyx.callflow'].create({
            'name': 'Voice', 'voicemail_enabled': True, 'mailbox_id': self.personal.id,
            'prompt_message': 'Choose', 'gather_input': True, 'silence_action': 'continue',
            'choices': [(0, 0, {'choice_digits': '1', 'exten': self.ext.id})]})
        signed = self.signed(flow)
        self.assertIn('silence=1', str(signed._render(self.payload)))
        self.assertFalse(self.call.telnyx_mailbox_id)
        self.assertIn('<Record', str(signed._gather_action(flow.id, dict(self.payload, Digits='1'))))
        self.assertEqual(self.call.telnyx_mailbox_id, self.shared)

    def _check_recording_policy(self, initial, changed):
        settings = self.env['connect.settings'].sudo()
        settings.set_param('telnyx_recording_redaction', initial)
        self.channel._telnyx_capture_leg({})
        settings.set_param('telnyx_recording_redaction', changed)
        flow = self.signed(self.env['connect.telnyx.callflow'].create({
            'name': 'Message', 'voicemail_enabled': True, 'voicemail_prompt': 'Leave a message'}))
        expected = None if initial == 'off' else initial
        for _ in range(2):
            personal = VoiceResponse()
            self.signed(self.other)._telnyx_render_voicemail(personal, self.payload, {})
            for xml in (personal, flow._after_menu(self.payload, VoiceResponse()),
                        flow._on_call_action(flow.id, dict(self.payload, DialCallStatus='busy')),
                        self.signed(self.shared)._render(self.payload)):
                self.assertEqual(ElementTree.fromstring(str(xml)).find('Record').get('redaction'), expected)

    def test_voicemail_keeps_initial_redaction_on_replay(self):
        self._check_recording_policy('pci', 'off')

    def test_voicemail_does_not_enable_redaction_on_replay(self):
        self._check_recording_policy('off', 'pci')

    def test_direct_and_flow_recording(self):
        response = VoiceResponse()
        self.signed(self.first)._telnyx_render_voicemail(response, self.payload, {})
        record = ElementTree.fromstring(str(response)).find('Record')
        self.assertEqual(record.get('maxLength'), '120')
        self.assertEqual(record.get('finishOnKey'), '#')
        self.assertEqual(self.call.telnyx_mailbox_id, self.personal)
        self.assertNotIn('<Record', str(self.signed(self.ext)._render(self.payload)))
        self.assertEqual(self.call.telnyx_mailbox_id, self.personal)
        flow = self.env['connect.telnyx.callflow'].create({
            'name': 'Voice', 'voicemail_enabled': True, 'mailbox_id': self.personal.id})
        self.assertIn('<Record', str(self.signed(flow)._after_menu(self.payload, VoiceResponse())))
        self.assertIn('<Record', str(self.signed(flow)._on_call_action(
            flow.id, dict(self.payload, DialCallStatus='busy'))))
        self.call.answered_user = self.first.user
        self.assertNotIn('<Record', str(self.signed(self.personal)._render(self.payload)))

    def test_callback_delivery_once_and_notification_privacy(self):
        self.shared.notify_email = True
        self.assertIn('<Record', str(self.signed(self.ext)._render(self.payload)))
        self.assertEqual(self.call.telnyx_mailbox_id, self.shared)
        callback = self.signed(self.call)._on_telnyx_vm_recording_status
        for changes in ({'RecordingStatus': 'in-progress'}, {'RecordingSid': ''},
                        {'RecordingDuration': 'bad'}, {'RecordingDuration': '-1'},
                        {'RecordingSid': '../test'}, {'CallSid': 'missing'}):
            callback(dict(self.payload, **changes))
        self.assertFalse(self.call.telnyx_mailbox_received)
        self.call.with_user(self.webhook)._on_telnyx_vm_recording_status(self.payload)
        self.assertFalse(self.call.telnyx_mailbox_received)
        with self.assertRaises(AccessError):
            self.call.with_user(self.first.user)._on_telnyx_vm_recording_status(self.payload)
        callback(dict(self.payload, RecordingDuration='0'))
        callback(dict(self.payload, RecordingSid='replacement', RecordingDuration='18'))
        callback(self.payload)
        callback(dict(self.payload, RecordingDuration='0'))
        callback(dict(self.payload, RecordingSid='replacement'))
        self.assertTrue(self.call.telnyx_mailbox_received)
        self.call.status = 'completed'
        self.assertEqual(self.call.telnyx_result, 'voicemail')
        self.assertFalse(self.call.voicemail_url)
        self.assertFalse(self.call.telnyx_voicemail_recording_id)
        msg = self.messages.search([('call_id', '=', self.call.id)])
        self.assertEqual(msg.recording_id, 'test-voicemail')
        self.assertEqual(msg.duration, 6)
        self.assertEqual(msg.caller, self.call.caller)
        emails = self.env['mail.mail'].search([('subject', '=', 'New voicemail')])
        self.assertEqual(len(emails), 2)
        for mail in emails:
            self.assertEqual(len(mail.recipient_ids), 1)
            self.assertIn('/odoo/action-', mail.body_html)
            self.assertNotIn(self.call.caller, mail.body_html)
            self.assertNotIn(msg.recording_id, mail.body_html)
            self.assertNotIn(self.payload['RecordingUrl'], mail.body_html)
            self.assertFalse(mail.attachment_ids)
        with patch.object(type(self.env['connect.settings']), '_telnyx_get_recording_download_url',
                          return_value='https://example.test/fresh') as refresh:
            self.assertEqual(msg.with_user(self.first.user)._audio_url(), 'https://example.test/fresh')
            refresh.assert_called_once_with(msg.recording_id)
        with self.assertRaises(ValidationError):
            self.shared.write({'kind': 'personal', 'owner_id': self.other.user.id, 'member_ids': False})

    def test_unsigned_recording_disabled(self):
        self.assertNotIn('<Record', str(self.ext._render(self.payload)))
        self.env['connect.settings'].sudo().set_param('telnyx_verify_requests', False)
        self.assertNotIn('<Record', str(self.signed(self.ext)._render(self.payload)))
        self.assertFalse(self.call.telnyx_mailbox_id)

    def test_phone_pin_storage_and_lockout(self):
        from ..models.utils import REDACTED, redact_telnyx_debug_payload
        self.assertEqual(redact_telnyx_debug_payload({'Digits': '020304'})['Digits'], REDACTED)
        for pin in ('123', 'aaaaaa', '٠١٢٣٤٥'):
            with self.assertRaises(ValidationError), self.env.cr.savepoint():
                self.shared.write({'phone_pin': pin})
        with self.assertRaises(AccessError):
            self.shared.with_user(self.first.user).action_disable_phone()
        self.shared.write({'phone_pin': '020304'})
        self.assertTrue(self.shared.phone_enabled)
        self.assertFalse(self.shared.phone_pin)
        self.assertNotIn('020304', self.shared.sudo().pin_digest)
        with self.assertRaises(AccessError):
            self.shared.with_user(self.first.user).pin_digest
        other = self.boxes.create({'name': 'Staff', 'owner_id': self.other.user.id, 'phone_pin': '020304'})
        self.assertNotEqual(other.sudo().pin_digest, self.shared.sudo().pin_digest)
        for _ in range(3):
            self.assertFalse(self.shared.sudo()._verify_pin(self.first.user.id, '010203'))
        self.assertTrue(self.shared.sudo()._blocked(self.first.user.id))
        self.assertFalse(self.shared.sudo()._verify_pin(self.first.user.id, '020304'))
        self.assertTrue(self.shared.sudo()._verify_pin(self.second.user.id, '020304'))
        self.shared.write({'phone_pin': '030405'})
        self.assertFalse(self.shared.sudo()._blocked(self.first.user.id))
        self.shared.action_disable_phone()
        self.assertFalse(self.shared.phone_enabled)

    def test_long_mailbox_dial_code_requests_pin(self):
        self.shared.write({'phone_pin': '020304'})
        self.call.caller_pbx_user = self.first
        request = {'CallSid': self.channel.sid, 'Direction': 'inbound',
                   'From': 'sip:%s@sip.telnyx.com' % self.first.telnyx_client_username}
        model = self.signed(self.boxes)
        for size in (16, 18):
            self.ext.number = '8' * size
            self.call.telnyx_vm_session = False
            self.assertIn('Gather', model._mailbox_dial_code('*98*' + self.ext.number, self.domain.subdomain, request))

    def test_long_messages_do_not_end_the_phone_session(self):
        self.shared.write({'phone_pin': '020304'})
        self.call.caller_pbx_user = self.first
        self.env['connect.telnyx.voicemail'].create({
            'mailbox_id': self.shared.id, 'recording_id': 'long-message', 'duration': 600})
        request = {'CallSid': self.channel.sid, 'Direction': 'inbound',
                   'From': 'sip:%s@sip.telnyx.com' % self.first.telnyx_client_username}
        model = self.signed(self.boxes)
        with patch.object(type(self.env['connect.settings']), '_telnyx_get_recording_download_url',
                          return_value='https://example.test/long'):
            model._mailbox_dial_code('*98*8766', self.domain.subdomain, request)
            self.assertIn('<Play>', model._listen(1, dict(request, Digits='020304')))
            soon = int(time.time()) + 60
            self.call.telnyx_vm_session = dict(self.call.telnyx_vm_session, expires=soon)
            self.assertIn('<Play>', model._listen(2, dict(request, Digits='1')))
            self.assertGreater(self.call.telnyx_vm_session['expires'], soon + 600)

    def test_phone_checks_membership_and_session_expiry(self):
        self.shared.write({'phone_pin': '020304'})
        self.call.caller_pbx_user = self.first
        request = {'CallSid': self.channel.sid, 'Direction': 'inbound',
                   'From': 'sip:%s@sip.telnyx.com' % self.first.telnyx_client_username}
        model = self.signed(self.boxes)
        for params in (dict(request, Direction='outbound'), dict(request, ParentCallSid='parent'),
                       dict(request, From='sip:outside@sip.telnyx.com')):
            self.assertNotIn('Gather', model._mailbox_dial_code('*98*8766', self.domain.subdomain, params))
        self.assertNotIn('Gather', model._mailbox_dial_code('*98*8766', 'wrong', request))
        self.assertNotIn('Gather', self.boxes._mailbox_dial_code('*98*8766', self.domain.subdomain, request))
        self.assertIn('Gather', model._mailbox_dial_code('*98*8766', self.domain.subdomain, request))
        self.assertNotIn('Gather', model._mailbox_dial_code('*98*8766', self.domain.subdomain, request))
        self.call.telnyx_vm_session = dict(self.call.telnyx_vm_session, expires=1)
        self.assertNotIn('Gather', model._listen(1, dict(request, Digits='010203')))
        self.assertFalse(self.shared.sudo().pin_failures)
        self.call.telnyx_vm_session = False
        self.assertIn('Gather', model._mailbox_dial_code('*98*8766', self.domain.subdomain, request))
        self.shared.member_ids = self.second.user
        self.assertIn('unavailable', model._listen(1, dict(request, Digits='020304')))
        self.assertEqual(self.call.telnyx_vm_session, {'done': True})
