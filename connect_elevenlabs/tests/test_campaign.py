from datetime import datetime
from unittest.mock import Mock, patch

from odoo import Command, fields
from odoo.addons.connect import compat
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
        self.sender = {'phone_number_id': 'sender', 'provider': 'sip_trunk',
                       'outbound_trunk': {'has_outbound_trunk': True}}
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
            self.sender,
            ProviderError('submit_campaign'),
            self.sender,
            {'created': False, 'campaign': {'campaign_id': 'campaign1', 'agent_id': self.agent.agent_uid,
                                            'status': 'active'}},
        ]
        self.campaign.action_preview()
        self.campaign.action_queue()
        self.campaign._cron_dispatch()
        self.assertEqual(self.campaign.state, 'unknown')
        self.campaign._cron_dispatch()
        self.assertEqual(self.client.request.call_count, 2)
        self.campaign.action_reconcile()
        self.campaign._cron_dispatch()
        self.assertEqual(self.campaign.remote_uid, 'campaign1')
        first, second = self.client.request.call_args_list[1::2]
        self.assertEqual(first, second)
        self.assertTrue(first.kwargs['body']['idempotency_key'])
        prepare(*first.args, **first.kwargs)
        with self.assertRaises(ValidationError):
            self.campaign.action_reconcile()

    def test_failed_reconciliation_stays_unknown(self):
        self.campaign.action_preview()
        self.campaign.action_queue()
        self.client.request.side_effect = [self.sender, ProviderError('submit_campaign')]
        self.campaign._cron_dispatch()
        # Neither a failed sender check nor a rate limit settles the first submission.
        for failure in ([ProviderError('get_phone_number_route', 401)],
                        [dict(self.sender, assigned_agent={'agent_id': 'other'})],
                        [self.sender, ProviderError('submit_campaign', 429)]):
            self.campaign.action_reconcile()
            self.client.request.side_effect = failure
            self.campaign._cron_dispatch()
            self.assertEqual(self.campaign.state, 'unknown')

    def test_scheduled_submission_is_claimed_before_the_provider_is_called(self):
        self.campaign.action_preview()
        self.campaign.action_queue()
        committed = []
        self.client.request.side_effect = [self.sender, ProviderError('submit_campaign')]

        def commit(_cr):
            committed.append((self.campaign.state, self.client.request.call_count))

        # Odoo 15 starts a job with ``lastcall`` in the context and without ``cron_id``.
        with patch.object(type(self.env.cr), 'commit', autospec=True, side_effect=commit):
            self.campaign.with_context(lastcall=None)._cron_dispatch()
        self.assertEqual(committed, [('sending', 0), ('unknown', 2)])

    def test_invalid_request_is_rejected_in_preview(self):
        self.partner.elevenlabs_consent = 'wa_message'
        self.campaign.write({'mode': 'single', 'channel': 'wa_message', 'template_name': 'test',
                             'template_params': '{"components": {}}'})
        with self.assertRaises(ValidationError):
            self.campaign.action_preview()
        self.campaign.template_params = '{"components": []}'
        self.campaign.action_preview()
        self.assertEqual(self.campaign.state, 'review')

    def test_outbound_requests_fill_prompt_variables(self):
        for mode in ('single', 'campaign'):
            self.campaign.mode = mode
            operation, body = self.campaign._submission()
            body = self.campaign._request_body(operation, body)
            row = body['recipients'][0] if mode == 'campaign' else body
            variables = row['conversation_initiation_client_data']['dynamic_variables']
            self.assertGreaterEqual(variables.keys(), self.agent._session_variables().keys())
            self.assertEqual(variables['partner_name'], self.partner.name)
            self.assertEqual(variables['existing_partner'], 'Yes')
            self.assertEqual(variables['previous_topics'], '')

    def test_import_batches_from_list_button(self):
        self.client.pages.return_value = [
            {'id': 'legacy', 'name': 'Legacy', 'agent_id': self.agent.agent_uid, 'status': 'completed'}]
        self.assertNotEqual(getattr(type(self.campaign).action_import_batches, '_api', None), 'model')
        self.campaign.browse().action_import_batches()
        batch = self.campaign.search([('remote_uid', '=', 'legacy')])
        self.assertEqual((batch.mode, batch.state), ('batch', 'done'))

    def test_suppress_archived_recipient_without_contact_rights(self):
        manager = new_test_user(self.env, login='el_suppress_admin',
                                groups='base.group_user,connect.group_admin')
        self.campaign.write({'state': 'active', 'remote_uid': 'c2'})
        self.env['connect.settings'].sudo()._elevenlabs_owned('campaign', 'c2', add=True)
        self.partner.active = False
        campaign = self.campaign.with_user(manager)
        compat.invalidate_recordset(campaign)
        self.assertEqual(campaign.partner_ids, self.partner)
        campaign.suppress_partner = self.partner
        self.client.request.side_effect = [
            {'campaign_id': 'c2', 'agent_id': self.agent.agent_uid, 'status': 'active'},
            {'has_calls_in_flight': False},
        ]
        self.client.pages.return_value = [{'lead_id': 'lead', 'recipient_id': str(self.partner.id)}]
        campaign.action_suppress()
        self.assertEqual(self.partner.elevenlabs_consent, 'blocked')
        self.assertEqual(self.client.request.call_args.args,
                         ('suppress_lead', {'campaign_id': 'c2', 'lead_id': 'lead'}))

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
        self.client.request.side_effect = [self.sender, ProviderError('handle_sip_trunk_outbound_call')]
        self.campaign._cron_dispatch()
        self.assertEqual(self.campaign.state, 'unknown')
        with self.assertRaises(ValidationError):
            self.campaign.action_reconcile()
        self.campaign._cron_dispatch()
        self.assertEqual(self.client.request.call_count, 2)

    def test_refresh_matches_recipients_by_returned_id(self):
        self.campaign.write({'state': 'active', 'remote_uid': 'c1'})
        self.env['connect.settings'].sudo()._elevenlabs_owned('campaign', 'c1', add=True)
        self.client.request.return_value = {'campaign_id': 'c1', 'agent_id': self.agent.agent_uid,
                                            'status': 'completed'}
        self.client.pages.side_effect = [
            [{'lead_id': 'l1', 'recipient_id': str(self.partner.id)}],
            [{'lead_id': 'l1', 'conversation_id': 'conversation1'}],
        ]
        self.campaign.action_refresh()
        rec = self.env['connect.elevenlabs_conversation'].search([('uid', '=', 'conversation1')])
        self.assertEqual(rec.partner, self.partner)
        self.assertEqual(self.campaign.state, 'done')

    def test_attention_campaign_stays_active_and_can_resume(self):
        self.campaign.action_preview()
        self.campaign.write({'state': 'active', 'remote_uid': 'c3'})
        self.env['connect.settings'].sudo()._elevenlabs_owned('campaign', 'c3', add=True)
        held = {'campaign_id': 'c3', 'agent_id': self.agent.agent_uid, 'status': 'attention'}
        self.client.request.return_value = held
        self.client.pages.return_value = []
        # Unaffected calls go ahead, so the campaign must not look paused.
        self.campaign.action_refresh()
        self.assertEqual((self.campaign.state, self.campaign.remote_status), ('active', 'attention'))
        self.client.request.side_effect = [held, self.sender, dict(held, status='active')]
        self.campaign.action_resume()
        self.assertEqual((self.campaign.state, self.campaign.remote_status), ('active', 'active'))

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
        self.client.request.return_value = {'phone_number_id': 'pn1', 'assigned_agent': {'agent_id': 'someone_else'}}
        with self.assertRaises(ValidationError):
            self.agent.action_assign_channel()
        self.client.request.assert_called_once_with('get_phone_number_route', {'phone_number_id': 'pn1'})

    def test_campaign_state_cannot_be_forged_in_defaults(self):
        manager = new_test_user(self.env, login='el_outbound_admin', groups='connect.group_admin')
        model = self.env['connect.elevenlabs_campaign'].with_user(manager)
        values = {'name': 'New', 'agent': self.agent.id, 'sender_id': 'sender'}
        for key in ('state', 'remote_uid', 'idempotency_key', 'reviewed', 'mode'):
            with self.assertRaises(ValidationError):
                model.with_context(**{'default_' + key: 'batch'}).create(values)
        draft = model.create(values)
        self.assertEqual(draft.state, 'draft')
        self.assertNotEqual(draft.copy().idempotency_key, draft.idempotency_key)
        with self.assertRaises(ValidationError):
            draft.write({'mode': 'batch'})
        with self.assertRaises(ValidationError):
            draft.write({'state': 'active'})

    def test_number_verified_before_submission(self):
        self.campaign.action_preview()
        self.campaign.action_queue()
        self.client.request.return_value = dict(self.sender, assigned_agent={'agent_id': 'foreign'})
        self.campaign._cron_dispatch()
        self.assertEqual(self.campaign.state, 'failed')
        self.client.request.assert_called_once_with('get_phone_number_route', {'phone_number_id': 'sender'})
        self.client.request.return_value = dict(self.sender, outbound_trunk=None)
        with self.assertRaises(ValidationError):
            self.campaign._check_sender(self.client)
        self.campaign.channel = 'wa_message'
        self.client.request.return_value = {'phone_number_id': 'sender', 'is_token_expired': True}
        with self.assertRaises(ValidationError):
            self.campaign._check_sender(self.client)

    def test_cannot_resume_after_recipient_change_or_control_foreign_campaign(self):
        self.campaign.action_preview()
        self.campaign.write({'remote_uid': 'paused', 'state': 'paused'})
        with self.assertRaises(ValidationError):
            self.campaign.action_stop()
        self.client.request.assert_not_called()
        self.env['connect.settings'].sudo()._elevenlabs_owned('campaign', 'paused', add=True)
        self.client.request.return_value = {'campaign_id': 'paused', 'agent_id': self.agent.agent_uid,
                                            'status': 'paused'}
        self.partner.phone = '+12125550113'
        with self.assertRaises(ValidationError):
            self.campaign.action_resume()
        self.client.request.assert_called_once_with('get_campaign', {'campaign_id': 'paused'})

    def test_legacy_retries_are_reviewed_drafts(self):
        self.campaign.write({'mode': 'batch', 'state': 'done', 'remote_uid': 'batch'})
        self.client.request.return_value = {
            'id': 'batch', 'agent_id': self.agent.agent_uid, 'status': 'completed',
            'phone_number_id': 'sender', 'timezone': 'UTC',
            'recipients': [{'phone_number': self.partner.phone, 'status': 'failed'},
                           {'phone_number': '+12125550113', 'status': 'failed'},
                           {'phone_number': '+12125550114', 'status': 'completed'}],
        }
        action = self.campaign.action_batch_retry_draft()
        draft = self.campaign.browse(action['res_id'])
        self.assertEqual((draft.mode, draft.state, draft.partner_ids), ('campaign', 'draft', self.partner))
        self.assertNotEqual(draft.idempotency_key, self.campaign.idempotency_key)
        self.client.request.assert_called_once_with('get_batch_call', {'batch_id': 'batch'})
        self.partner.elevenlabs_consent = 'blocked'
        with self.assertRaises(ValidationError):
            self.campaign.action_batch_retry_draft()

    def test_sip_registration_checks_identity_and_preserves_filters(self):
        self.agent.el_inbound_allowed_ips = ''
        with self.assertRaises(ValidationError):
            self.agent.action_register_sip()
        self.client.request.assert_not_called()
        self.agent.write({'el_inbound_allowed_ips': '192.0.2.0/24', 'el_virtual_number_uid': 'sender'})
        number = dict(self.sender, phone_number=self.agent.agent_uid, assigned_agent={'agent_id': 'other'})
        self.client.request.return_value = number
        with self.assertRaises(ValidationError):
            self.agent.action_register_sip()
        self.client.request.assert_called_once()
        number.update(assigned_agent={'agent_id': self.agent.agent_uid},
                      inbound_trunk={'allowed_numbers': ['+12125550112'], 'media_encryption': 'required'})
        self.agent.action_register_sip()
        self.assertEqual(self.client.request.call_args.kwargs['body'], {'inbound_trunk_config': {
            'allowed_addresses': ['192.0.2.0/24'], **number['inbound_trunk']}})
        number['inbound_trunk']['has_auth_credentials'] = True
        with self.assertRaises(ValidationError):
            self.agent.action_register_sip()

    def test_voice_returns_only_signed_provider_link(self):
        url = 'wss://api.elevenlabs.io/v1/convai/conversation?token=short'
        self.client.request.return_value = {'signed_url': url, 'private': 'server-only'}
        connection = self.agent.session_voice()
        variables = connection.pop('variables')
        self.assertEqual(connection, {'url': url, 'input': 'ulaw_8000', 'output': 'ulaw_8000'})
        self.assertFalse(variables['partner_id'])
        self.assertFalse(variables['sip_connect_channel_sid'])
        self.assertFalse(variables['sip_connect_call_ref'])
        for invalid in (url.replace('api.elevenlabs.io', 'invalid.example'), url.split('?')[0],
                        url + '&agent_id=another', url + '&token=two', url.replace('wss://', 'wss://user@')):
            self.client.request.return_value = {'signed_url': invalid}
            with self.assertRaises(ValidationError):
                self.agent.session_voice()
