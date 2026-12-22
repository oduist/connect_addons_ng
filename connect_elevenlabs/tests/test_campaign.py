from datetime import datetime
from unittest.mock import Mock, patch

from odoo import Command, fields
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import TransactionCase, new_test_user, tagged

from ..api.client import ProviderError, prepare


@tagged('post_install', '-at_install')
class TestOutbound(TransactionCase):
    def setUp(self):
        super().setUp()
        settings = self.env['connect.settings'].sudo()
        settings.set_param('elevenlabs_enabled', True)
        settings.set_param('elevenlabs_api_key', 'mock-only')
        self.agent = self.env['connect.elevenlabs_agent'].sudo().create({
            'name': 'Outreach', 'agent_uid': 'agent_outbound'})
        self.partner = self.env['res.partner'].create({
            'name': 'Consent fixture', 'phone': '+12125550112', 'tz': 'UTC',
            'elevenlabs_consent': 'phone', 'elevenlabs_consent_evidence': 'test approval',
        })
        self.campaign = self.env['connect.elevenlabs_campaign'].sudo().create({
            'name': 'Test campaign', 'agent': self.agent.id, 'partner_ids': [Command.link(self.partner.id)],
            'start_hour': 0, 'end_hour': 24, 'weekdays': '0,1,2,3,4,5,6', 'sender_id': 'sender', 'tz': 'UTC',
        })
        self.client = Mock()
        factory = patch.object(type(settings), '_elevenlabs_api', return_value=self.client)
        factory.start()
        self.addCleanup(factory.stop)

    def test_preview_required_and_revocation_before_dispatch(self):
        with self.assertRaises(ValidationError):
            self.campaign.action_queue()
        self.campaign.action_preview()
        self.client.request.assert_not_called()
        self.campaign.action_queue()
        self.partner.elevenlabs_consent = 'blocked'
        self.campaign._cron_dispatch()
        self.assertEqual(self.campaign.state, 'failed')
        self.client.request.assert_not_called()

    def test_ambiguous_submission_reuses_provider_key(self):
        self.client.request.side_effect = [
            ProviderError('submit_campaign'),
            {'created': False, 'campaign': {'campaign_id': 'campaign1', 'status': 'active'}},
        ]
        self.campaign.action_preview()
        self.campaign.action_queue()
        self.campaign._cron_dispatch()
        self.assertEqual(self.campaign.state, 'unknown')
        self.campaign._cron_dispatch()
        self.assertEqual(self.client.request.call_count, 1)
        self.campaign.action_reconcile()
        self.campaign._cron_dispatch()
        self.assertEqual(self.campaign.remote_uid, 'campaign1')
        first, second = self.client.request.call_args_list
        self.assertEqual(first, second)
        self.assertTrue(first.kwargs['body']['idempotency_key'])
        prepare(*first.args, **first.kwargs)
        with self.assertRaises(ValidationError):
            self.campaign.action_reconcile()

    def test_schedule_and_consent(self):
        self.campaign.write({'weekdays': '0,1,2,3,4', 'start_hour': 9, 'end_hour': 17})
        when = datetime(2026, 12, 21, 12)
        for date in (datetime(2026, 12, 20, 12), datetime(2026, 12, 21, 8), datetime(2026, 12, 21, 17)):
            with self.assertRaises(ValidationError):
                self.campaign._submission(date)
        self.assertTrue(self.campaign._submission(when))
        self.partner.elevenlabs_consent_until = datetime(2026, 12, 21, 10)
        with self.assertRaises(ValidationError):
            self.campaign._submission(when)
        self.partner.elevenlabs_consent_until = False
        self.partner.tz = 'Europe/Chisinau'
        with self.assertRaises(ValidationError):
            self.campaign._submission(when)
        self.partner.tz = 'UTC'
        self.campaign.limit = 0
        with self.assertRaises(ValidationError):
            self.campaign._submission(when)

    def test_queued_cancel_and_reschedule(self):
        self.campaign.action_preview()
        self.campaign.action_queue()
        self.campaign.action_reschedule()
        self.assertFalse(self.campaign.reviewed)
        self.campaign.scheduled_at = fields.Datetime.now()
        self.campaign.action_preview()
        self.campaign.action_queue()
        self.campaign.action_stop()
        self.campaign._cron_dispatch()
        self.assertEqual(self.campaign.state, 'stopped')
        self.client.request.assert_not_called()

    def test_individual_timeout_never_retries(self):
        self.campaign.mode = 'single'
        self.campaign.action_preview()
        self.campaign.action_queue()
        self.client.request.side_effect = ProviderError('handle_sip_trunk_outbound_call')
        self.campaign._cron_dispatch()
        self.assertEqual(self.campaign.state, 'unknown')
        with self.assertRaises(ValidationError):
            self.campaign.action_reconcile()
        self.campaign._cron_dispatch()
        self.client.request.assert_called_once()

    def test_refresh_matches_recipients_by_returned_id(self):
        self.campaign.write({'state': 'active', 'remote_uid': 'c1'})
        self.client.request.return_value = {'agent_id': self.agent.agent_uid, 'status': 'completed'}
        self.client.pages.side_effect = [
            [{'lead_id': 'l1', 'recipient_id': str(self.partner.id)}],
            [{'lead_id': 'l1', 'conversation_id': 'conversation1'}],
        ]
        self.campaign.action_refresh()
        rec = self.env['connect.elevenlabs_conversation'].search([('uid', '=', 'conversation1')])
        self.assertEqual(rec.partner, self.partner)
        self.assertEqual(self.campaign.state, 'done')

    def test_channels_and_contact_permissions(self):
        reader = new_test_user(self.env, login='el_outbound_reader', groups='connect.group_user')
        with self.assertRaises(AccessError):
            self.campaign.with_user(reader).action_preview()
        with self.assertRaises(AccessError):
            self.partner.with_user(reader).read(['elevenlabs_consent'])
        self.campaign.write({'template_name': 'test', 'template_language': 'en_US'})
        for channel in ('phone', 'wa_voice', 'wa_message'):
            self.partner.elevenlabs_consent = channel
            for mode in ('single', 'campaign'):
                self.campaign.write({'mode': mode, 'channel': channel})
                op, data = self.campaign._submission()
                prepare(op, body=data)
        self.client.request.assert_not_called()

    def test_phone_number_cannot_be_taken_from_other_agent(self):
        self.agent.channel_number_id = 'pn1'
        self.client.request.return_value = {'assigned_agent': {'agent_id': 'someone_else'}}
        with self.assertRaises(ValidationError):
            self.agent.action_assign_channel()
        self.client.request.assert_called_once_with('get_phone_number_route', {'phone_number_id': 'pn1'})

    def test_voice_returns_only_signed_provider_link(self):
        url = 'wss://api.elevenlabs.io/v1/convai/conversation?token=short'
        self.client.request.return_value = {'signed_url': url, 'private': 'server-only'}
        self.assertEqual(self.agent.session_voice(), {'url': url, 'input': 'ulaw_8000', 'output': 'ulaw_8000'})
        self.client.request.return_value = {'signed_url': url.replace('api.elevenlabs.io', 'invalid.example')}
        with self.assertRaises(ValidationError):
            self.agent.session_voice()
