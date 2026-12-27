from unittest.mock import patch

from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import tagged

from ..models.queue_agent import SIGNED_DOMAIN
from ..models.texml_response import VoiceResponse
from .test_ai_assistant import TelnyxAssistantCommon


@tagged('post_install', '-at_install')
class TestTelnyxRedaction(TelnyxAssistantCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.settings = cls.env['connect.settings'].sudo().search([], limit=1)
        cls.settings.write({
            'telnyx_verify_requests': True, 'telnyx_recording_redaction': 'off',
            'transcript_calls': True, 'telnyx_analysis_mode': 'legacy',
            'register_summary': True, 'telnyx_private_analysis': False,
        })
        cls.call = cls.env['connect.call'].create({
            'status': 'completed', 'direction': 'incoming', 'routing_company_id': cls.env.company.id,
            'telnyx_logged': True,
        })
        cls.channel = cls.env['connect.channel'].create({
            'call': cls.call.id, 'sid': 'v3:redacted', 'status': 'completed', 'technical_direction': 'inbound',
        })
        cls.receipts = cls.env['connect.recording']
        cls.signed = cls.receipts.with_user(cls.env.ref('connect.user_connect_webhook')).with_context(
            telnyx_signed_domain=SIGNED_DOMAIN)
        cls.options = {
            'recording_redaction': 'pii', 'record_calls': True,
            'dialogue_policy': 'clear', 'delegation_policy': 'disabled',
            'language_mode': 'fixed', 'transcription_language': 'en',
            'default_lang': cls.env['res.lang'].search([('code', '=', 'en_US')], limit=1).id,
        }

    def test_record_verb_and_conference_do_not_change_permission(self):
        self.settings.write({'telnyx_recording_redaction': 'pci,pii', 'telnyx_recording_policy': 'legacy'})
        self.assertEqual(self.settings._telnyx_dial_recording(False), {})
        self.settings.set_param('telnyx_recording_policy', 'mandatory')
        for mode in ('record-from-answer-dual', 'record-from-start'):
            attrs = self.settings._telnyx_dial_recording(False, mode)
            self.assertEqual(attrs['recordingRedaction'], 'pci,pii')
            self.assertEqual(attrs['record'], mode)
        response = VoiceResponse()
        actor = self._create_web_phone_user('redaction-voice')
        actor._telnyx_render_voicemail(response, {'CallSid': self.channel.sid}, {})
        self.assertEqual(response.element.find('.//Record').get('redaction'), 'pci,pii')
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            self.settings.set_param('telnyx_verify_requests', False)

    def test_only_signed_receipt_and_durable_exclusions(self):
        self.settings.set_param('telnyx_recording_redaction', 'pci,phi')
        self.channel._telnyx_capture_leg({})
        self.settings.set_param('telnyx_recording_redaction', 'off')
        self.assertEqual(self.call._redaction_scope(), 'pci,phi')
        with self.assertRaises(AccessError):
            self.channel.telnyx_redaction_scope = False
        event = {'CallSid': self.channel.sid, 'RecordingSid': 'protected-receipt',
                 'RecordingStatus': 'completed', 'RecordingDuration': '81'}
        domain = [('telnyx_recording_id', '=', event['RecordingSid'])]
        self.receipts._on_telnyx_recording_status(event)
        self.assertFalse(self.receipts.search(domain))
        self.signed._on_telnyx_recording_status(event)
        self.signed._on_telnyx_recording_status(event)
        rec = self.receipts.search(domain)
        self.assertEqual(len(rec), 1)
        self.assertEqual(rec.telnyx_redaction_scope, 'pci,phi')
        self.assertEqual(rec.media_url, '/connect/recording/%d' % rec.id)
        self.assertTrue(rec.telnyx_analysis_restricted)
        self.assertFalse(rec.transcription_pending or rec._archive_eligible() or rec._auto_transcribe())
        self.assertFalse(rec.get_transcript(fail_silently=True))
        self.assertEqual(rec.telnyx_analysis_state, 'off')
        with self.assertRaises(UserError):
            rec.action_telnyx_request_analysis()
        for vals in ({'summary': 'example'}, {'telnyx_redaction_scope': False},
                     {'transcription_pending': True}, {'recording_attachment': 'YQ=='}):
            with self.assertRaises(AccessError):
                rec.sudo().write(vals)
        self.assertFalse(self.call.summary or self.call.transcript)

    def test_recording_without_redaction_stays_unmarked_after_a_policy_change(self):
        self.settings.set_param('telnyx_recording_policy', 'mandatory')
        self.channel._telnyx_capture_leg({})
        self.assertNotIn('recordingRedaction', self.settings._telnyx_dial_recording(False, parent=self.channel))
        self.settings.set_param('telnyx_recording_redaction', 'pci')
        for rid in ('before-late-event', 'after-late-event'):
            self.signed._on_telnyx_recording_status({
                'CallSid': self.channel.sid, 'RecordingSid': rid,
                'RecordingStatus': 'completed', 'RecordingDuration': '81'})
            recording = self.receipts.search([('telnyx_recording_id', '=', rid)]).ensure_one()
            self.assertFalse(recording.telnyx_redaction_scope)
            self.channel._telnyx_capture_leg({'CallStatus': 'completed'})
            self.assertFalse(self.channel.telnyx_redaction_scope)

    def test_no_content_during_creation(self):
        self.settings.set_param('telnyx_recording_redaction', 'pci')
        rec = self.receipts.create({
            'call': self.call.id, 'channel': self.channel.id, 'telnyx_recording_id': 'redact-early',
            'recording_attachment': 'YQ==', 'summary': 'private note', 'transcript': 'private words',
            'transcription_pending': True, 'media_url': 'https://example.test/temporary-file',
        })
        self.assertFalse(rec.transcript or rec.summary or rec.transcription_pending or rec.recording_attachment)
        self.assertFalse(rec.media_url or self.call.summary or self.call.transcript)

    def test_protected_assistant_payload_and_unsupported_combinations(self):
        for changes in ({'language_mode': 'contact'}, {'record_calls': False}, {'live_briefing': True},
                        {'memory_enabled': True}, {'dialogue_policy': 'keep'}, {'delegation_policy': 'keep'},
                        {'transcription_language': 'fr'}, {'structured_intake': True}):
            with self.assertRaises(ValidationError), self.env.cr.savepoint():
                self.assistant.write(dict(self.options, **changes))
        self.assistant.write(self.options)
        payload = self.assistant._remote_payload()
        self.assertEqual(payload['telephony_settings']['recording_settings']['redaction'], ['pii'])
        self.assertFalse(payload['telephony_settings']['send_message_history_updates'])
        self.assertNotIn('webhook', [item.get('type') for item in payload['tools']])
        self.assertNotIn('insight_settings', payload)
        self.assertNotIn('recording_redaction', self.assistant._remote_values({'id': 'stub'}))
        self.assertEqual(self.assistant._remote_values(payload)['recording_redaction'], 'pii')
        with self.assertRaises(ValidationError):
            self.assistant._remote_values({'telephony_settings': {'recording_settings': {'redaction': ['unknown']}}})

    def test_late_ai_summary_and_intake_are_ignored(self):
        self.assistant.write(self.options)
        self.call.telnyx_ai_assistant = self.assistant
        with self.assertRaises(AccessError):
            self.call.telnyx_ai_redaction = False
        self.assistant.write({'recording_redaction': 'off'})
        conversation = {'id': 'redaction-ai-12', 'metadata': {
            'assistant_id': self.assistant.sid, 'call_control_id': self.channel.sid}}
        with patch.object(type(self.settings), '_telnyx_api_request') as api:
            rec = self.call._telnyx_sync_ai_conversation(conversation, summary='raw', intake={'topic': 'raw'})
            self.assertEqual(self.call._telnyx_sync_ai_conversation(conversation), rec)
            rec._telnyx_attach_ai_audio(self.channel.sid)
            api.assert_not_called()
        self.assertEqual(self.call.telnyx_ai_conversation_id, conversation['id'])
        self.assertEqual(rec.telnyx_redaction_scope, 'pii')
        self.assertFalse(rec.transcript or rec.summary or rec.telnyx_intake or rec.recording_attachment)
        self.assertFalse(self.call.summary or self.call.transcript)
