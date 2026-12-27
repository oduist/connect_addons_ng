# -*- coding: utf-8 -*-
from datetime import timedelta
from unittest.mock import Mock, patch

from odoo import api, fields, release
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import tagged

from odoo.addons.connect_telnyx.models.settings import Settings

from .common import TelnyxTestCommon


@tagged('post_install', '-at_install')
class TestTelnyxOriginate(TelnyxTestCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.settings = cls.env['connect.settings'].sudo()
        cls.settings.set_param('telnyx_auto_sync', False)
        cls.settings.set_param('telnyx_account_sid', 'account-test')
        cls.env['connect.telnyx.number'].get_number_app().with_context(
            skip_telnyx_sync=True).write({'sid': 'number-app-sid'})
        cls.env['connect.telnyx.outgoing_callerid'].create({
            'number': '+15550001234',
            'friendly_name': 'Default',
            'is_default': True,
        })
        cls.caller = cls._create_web_phone_user(
            'telnyx_originate', originate_provider='telnyx')

    def _originate(self, captured, number='+15559998888', **kwargs):
        """Run originate_call, capturing the TeXML calls request."""

        def api_response(_self, method, path, payload=None, **kw):
            if path == 'whoami':
                return {'data': {'organization_id': 'org-resolved'}}
            captured['method'] = method
            captured['path'] = path
            captured.update(payload or {})
            sid = 'call-sid-test'
            if _self.env['connect.channel'].sudo().search_count([('sid', '=', sid)]):
                sid += '-' + str(_self.env.cr.postcommit.data['connect_telnyx.accepted_calls']['position'])
            if captured.get('early'):
                self.env['connect.call']._on_telnyx_call_status({
                    'CallSid': sid, 'Direction': 'outbound-api', 'From': payload['From'],
                    'To': captured.get('early_to', payload['To']),
                    'CallStatus': captured.get('early_status', 'initiated')})
            return {'sid': sid, 'status': 'queued'}

        with patch.object(Settings, 'get_telnyx_client', autospec=True,
                          return_value=object()), patch.object(
                              Settings, '_telnyx_api_request', autospec=True,
                              side_effect=api_response):
            self.env['connect.settings'].originate_call(
                number, user=self.caller.user, **kwargs)

    def test_early_status_and_recording_share_the_origin_leg(self):
        self.settings.set_param('telnyx_fetch_call_prices', False)
        captured = {'early': True}
        self._originate(captured)
        leg = self.env['connect.channel'].search([('sid', '=', 'call-sid-test')]).ensure_one()
        self.assertEqual(leg.caller_pbx_user, self.caller)
        self.assertEqual(leg.call.caller_user, self.caller.user)
        self.assertEqual(leg.call.called, '+15559998888')
        self.env['connect.call']._on_telnyx_call_status({
            'CallSid': leg.sid, 'Direction': 'outbound-api', 'From': captured['From'],
            'To': captured['To'], 'CallStatus': 'completed', 'CallDuration': '10'})
        recordings = self.env['connect.recording']
        with patch.object(type(recordings), '_queue_telnyx_archive'):
            recordings._on_telnyx_recording_status({
                'CallSid': leg.sid, 'RecordingSid': 'early-record', 'RecordingStatus': 'completed',
                'RecordingDuration': '10'})
        self.assertEqual(recordings.search([('sid', '=', 'early-record')]).channel, leg)

    def _origin_document(self, number):
        # Any readable document with a chatter and no linked contact.
        return self.env['connect.call'].with_context(tracking_disable=True).create({
            'caller_user': self.caller.user.id, 'called': number, 'caller': '+15550001234',
            'direction': 'outgoing', 'status': 'completed'})

    def test_completed_before_response_registers_real_destination_once(self):
        self.settings.set_param('telnyx_fetch_call_prices', False)
        source = self._origin_document('+15559998888')
        captured = {'early': True, 'early_status': 'completed'}
        self._originate(captured, res_model=source._name, res_id=source.id)
        leg = self.env['connect.channel'].search([('sid', '=', 'call-sid-test')]).ensure_one()
        self.assertFalse(leg.call.answered_user or leg.call.answered_pbx_user)
        self.assertEqual(leg.call.origin_ref, source)
        self.assertEqual(leg.call.called, '+15559998888')
        self.env['connect.call']._on_telnyx_call_status({
            'CallSid': leg.sid, 'Direction': 'outbound-api', 'From': captured['From'],
            'To': captured['To'], 'CallStatus': 'completed'})
        self.assertEqual(len(source.message_ids.filtered(lambda m: 'outgoing call at' in (m.body or ''))), 1)

    def test_same_number_on_two_documents_is_bound_by_sid_in_both_orders(self):
        self.settings.set_param('telnyx_fetch_call_prices', False)
        settings = self.settings.with_user(self.caller.user)
        number = '+12025550111'
        for order in ((0, 1), (1, 0)):
            pending = []
            for selected in (False, True):
                source = self._origin_document(number)
                sid = f'document-{source.id}'
                with patch.object(Settings, 'get_telnyx_client', return_value=object()), patch.object(
                        Settings, '_telnyx_api_request', return_value={'sid': sid}) as api:
                    if selected:
                        settings.telnyx_originate_selected(number, source._name, source.id, telnyx_method='client')
                    else:
                        settings.originate_call(number, source._name, source.id)
                payload = api.call_args.kwargs['payload']
                pending.append((source, {'CallSid': sid, 'Direction': 'outbound-api', 'From': payload['From'],
                                         'To': payload['To'], 'CallStatus': 'completed'}))
            self.assertFalse(self.caller.sudo().originate_origin)
            for index in order:
                source, event = pending[index]
                calls = self.env['connect.call']
                call = calls.browse(calls._on_telnyx_call_status(event))
                self.assertEqual(call.origin_ref, source)
            for source, _ in pending:
                self.assertEqual(len(source.message_ids.filtered(lambda m: 'outgoing call at' in (m.body or ''))), 1)

    def test_early_status_rejects_another_phone(self):
        captured = {'early': True, 'early_to': 'other@sip.telnyx.com'}
        with self.assertRaisesRegex(UserError, 'Conflicting Telnyx call ID'), self.env.cr.savepoint():
            self._originate(captured)

    def test_concurrent_callback_wins_the_unique_sid_during_rpc(self):
        if release.version_info[0] < 19:
            self.skipTest('Requires the Odoo 19 retry signal')
        from odoo.http.retrying import retrying
        from odoo.tools.misc import mute_logger

        self.enterContext(self.registry_test_mode())
        with self.registry.cursor() as callback_cr:
            event = api.Environment(callback_cr, self.env.uid, {})
            event['connect.call']._on_telnyx_call_status({
                'CallSid': 'racing-leg', 'Direction': 'outbound-api', 'From': '+15550001234',
                'To': self.caller._telnyx_credential_uri(self.caller.telnyx_client_username).removeprefix('sip:'),
                'CallStatus': 'initiated'})
            callback_cr.commit()

        model = type(self.env['connect.channel'])
        search = model.search
        attempts = []

        def snapshot(channels, domain, *args, **kwargs):
            # Test cursors share a transaction. Simulate only the stale
            # initial read and exercise the real constraint and RPC retry.
            if domain == [('sid', '=', 'racing-leg')]:
                attempts.append(True)
                if len(attempts) == 1:
                    return channels.browse()
            return search(channels, domain, *args, **kwargs)

        with self.registry.cursor() as cr, patch.object(Settings, 'get_telnyx_client', return_value=object()), \
                patch.object(Settings, '_telnyx_api_request', return_value={'sid': 'racing-leg'}) as submit, \
                patch.object(model, 'search', snapshot), mute_logger('odoo.sql_db'):
            env = api.Environment(cr, self.env.uid, {})
            retrying(lambda: env['connect.settings'].originate_call(
                '+15559998888', user=self.caller.user.with_env(env)), env, close_on_commit=False)
            self.assertGreaterEqual(len(attempts), 2)
            submit.assert_called_once()
            leg = env['connect.channel'].search([('sid', '=', 'racing-leg')]).ensure_one()
            self.assertEqual(leg.call.caller_user, self.caller.user)
            self.assertEqual(leg.call.called, '+15559998888')

    def test_rpc_retry_preserves_accepted_call(self):
        if release.version_info[0] < 19:
            self.skipTest('Requires the Odoo 19 retry signal')
        from odoo.exceptions import ConcurrencyError
        from odoo.http.retrying import retrying

        self.enterContext(self.registry_test_mode())
        with self.registry.cursor() as cr, patch.object(Settings, 'get_telnyx_client', return_value=object()), \
                patch.object(Settings, '_telnyx_api_request', return_value={'sid': 'retry-leg'}) as submit:
            env = api.Environment(cr, self.env.uid, {})
            attempts = []

            def call():
                if len(attempts) == 1:
                    attempts.append(True)
                    raise ConcurrencyError('Intervening retry before submission')
                env['connect.settings'].originate_call('+15559998888', user=self.caller.user.with_env(env))
                attempts.append(True)
                if len(attempts) == 1:
                    raise ConcurrencyError('Retry after submission')

            retrying(call, env, close_on_commit=False)
            self.assertEqual(len(attempts), 3)
            submit.assert_called_once()
            # The next transaction on this cursor starts without the receipt.
            self.assertNotIn('connect_telnyx.accepted_calls', vars(cr))
            self.assertEqual(env['connect.channel'].search([('sid', '=', 'retry-leg')]).caller_user,
                             self.caller.user)

    def test_payment_local_number_uses_payment_country(self):
        if 'payment.transaction' not in self.env:
            self.skipTest('Payments are optional')
        partner = self.env['res.partner'].create({
            'name': 'London buyer', 'country_id': self.env.ref('base.uk').id, 'phone': '020 7946 0001'})
        provider = self.env['payment.provider'].create({'name': 'Test provider', 'code': 'none'})
        method = self.env['payment.method'].create({
            'name': 'Test method', 'code': 'telnyx_test', 'provider_id': provider.id})
        tx = self.env['payment.transaction'].create({
            'partner_id': partner.id, 'amount': 12, 'currency_id': self.env.company.currency_id.id,
            'provider_id': provider.id,
            'payment_method_id': method.id,
            'reference': 'telnyx-payment-test'})
        partner.country_id = self.env.ref('base.be')
        defaults = self.env['connect.telnyx.whatsapp_composer'].with_context(
            active_model=tx._name, active_id=tx.id, default_phone=tx.partner_phone).default_get(['phone'])
        self.assertEqual(defaults['phone'], '+442079460001')
        captured = {}
        self._originate(captured, number=tx.partner_phone, res_model=tx._name, res_id=tx.id)
        self.assertIn('+442079460001', str(captured))

    def test_unsaved_applicant_never_dials_unformatted_local_number(self):
        captured = {}
        with self.assertRaisesRegex(ValidationError, 'Save the source record'):
            self._originate(captured, number='0456998877', res_model='hr.applicant', res_id=False)
        self.assertFalse(captured)

    def test_selected_and_default_phones_register_once_on_source_document(self):
        self.env.company.country_id = self.env.ref('base.dk')
        self.settings.set_param('telnyx_fetch_call_prices', False)
        self.caller.with_context(no_telnyx_create=True).write({
            'telnyx_sip_enabled': True, 'telnyx_sip_username': 'origin-sip'})
        if 'hr.applicant' in self.env:
            self._grant_group(self.caller.user, 'hr_recruitment.group_hr_recruitment_user')
            source = self.env['hr.applicant'].create({'partner_name': 'DK applicant', 'partner_phone': '32123456'})
        elif 'crm.lead' in self.env:
            self._grant_group(self.caller.user, 'sales_team.group_sale_salesman_all_leads')
            source = self.env['crm.lead'].create({
                'name': 'DK lead', 'phone': '32123456', 'country_id': self.env.ref('base.dk').id,
                'user_id': self.caller.user.id})
        else:
            source = self.env['res.partner'].create({'name': 'DK contact', 'country_id': self.env.ref('base.dk').id})
        settings = self.settings.with_user(self.caller.user)
        for method, number in (('sip', '+4532123456'), ('client', '+4532123456'),
                               (None, '32123456'), (None, '+4532123456')):
            sid = f'origin-{method}-{number}'
            before = source.message_ids
            with patch.object(Settings, 'get_telnyx_client', return_value=object()), patch.object(
                    Settings, '_telnyx_api_request', return_value={'sid': sid}) as api:
                if method:
                    settings.telnyx_originate_selected(number, source._name, source.id, telnyx_method=method)
                else:
                    settings.originate_call(number, source._name, source.id)
            self.assertFalse(self.caller.sudo()._pop_originate_origin('+4532123457'))
            payload = api.call_args.kwargs['payload']
            self.env['connect.call']._on_telnyx_call_status({
                'CallSid': sid, 'Direction': 'outbound-api', 'From': payload['From'], 'To': payload['To'],
                'CallStatus': 'completed', 'CallDuration': '10'})
            call = self.env['connect.channel'].search([('sid', '=', sid)]).call
            self.assertEqual(call.called, '+4532123456')
            self.assertEqual(call.origin_ref, source)
            self.assertEqual(len((source.message_ids - before).filtered(lambda m: 'outgoing call at' in m.body)), 1)

    def test_national_number_on_other_documents_uses_native_country_fallback(self):
        self.env.company.country_id = self.env.ref('base.be')
        if 'hr.applicant' in self.env:
            source = self.env['hr.applicant'].create({'partner_name': 'Applicant', 'partner_phone': '0456998877'})
        else:
            source = self.env.user
        for number in ('0456998877', '+32456998877'):
            captured = {}
            self._originate(captured, number=number, res_model=source._name, res_id=source.id)
            self.assertIn('+32456998877', captured['Texml'])

    def test_contact_national_number_uses_contact_country(self):
        partner = self.env['res.partner'].create({'name': 'London', 'country_id': self.env.ref('base.uk').id})
        captured = {}
        self._originate(captured, number='020 7946 0001', res_model='res.partner', res_id=partner.id)
        self.assertIn('+442079460001', str(captured))

    def test_invalid_local_number_never_becomes_a_dial_target(self):
        partner = self.env['res.partner'].create({'name': 'US', 'country_id': self.env.ref('base.us').id})
        captured = {}
        with self.assertRaises(ValidationError):
            self._originate(captured, number='23456', res_model='res.partner', res_id=partner.id)
        self.assertFalse(captured)

    def test_lead_and_agenda_use_the_lead_country(self):
        if 'crm.lead' not in self.env:
            self.skipTest('CRM is optional')
        lead = self.env['crm.lead'].create({
            'name': 'UK', 'country_id': self.env.ref('base.uk').id, 'phone': '020 7946 0001'})
        captured = {}
        self._originate(captured, number='020 7946 0001', res_model='crm.lead', res_id=lead.id)
        self.assertIn('+442079460001', str(captured))
        self.assertEqual(self.caller._agenda_party(lead)[1], '+442079460001')

    def _check_document_number(self, record, local, expected):
        captured = {}
        self._originate(captured, number=local, res_model=record._name, res_id=record.id)
        self.assertIn(expected, str(captured))
        self.assertIn('X-From=%2B' + expected[1:], captured['To'])
        wizard = self.env['connect.telnyx.whatsapp_composer'].with_context(
            active_model=record._name, active_id=record.id, default_phone=local)
        self.assertEqual(wizard.default_get(['phone'])['phone'], expected)

    def test_lead_without_country_routed_by_its_company(self):
        if 'crm.lead' not in self.env:
            self.skipTest('CRM is optional')
        self.env.company.country_id = self.env.ref('base.fr')
        company = self.env['res.company'].create({'name': 'Belgian branch', 'country_id': self.env.ref('base.be').id})
        self.caller.user.write({'company_ids': [(4, company.id)]})
        lead = self.env['crm.lead'].create({'name': 'Imported', 'company_id': company.id,
                                            'country_id': False, 'phone': '0456998877', 'user_id': False})
        with patch.object(self, 'env', self.env(context=dict(self.env.context, allowed_company_ids=[
                self.env.company.id, company.id]))):
            self._check_document_number(lead, '0456998877', '+32456998877')
            self.assertEqual(self.caller._agenda_party(lead)[1], '+32456998877')

    def test_hr_private_phone_never_uses_nationality(self):
        if 'hr.employee' not in self.env:
            self.skipTest('HR is optional')
        employee = self.env['hr.employee'].create({
            'name': 'Staff', 'country_id': self.env.ref('base.be').id,
            'private_country_id': self.env.ref('base.fr').id, 'private_phone': '0456998877'})
        self._check_document_number(employee, '0456998877', '+33456998877')
        self._check_document_number(employee, '+32456998877', '+32456998877')

    def test_edited_employee_phone_uses_clicked_field(self):
        if 'hr.employee' not in self.env:
            self.skipTest('HR is optional')
        self.env.company.country_id = self.env.ref('base.be')
        employee = self.env['hr.employee'].create({
            'name': 'Staff', 'private_country_id': self.env.ref('base.fr').id,
            'private_phone': '0456998876'})
        for field, value, expected in [('private_phone', '0456998877', '+33456998877'),
                                       ('work_phone', '0456998876', '+32456998876'),
                                       ('private_phone', '+32456998877', '+32456998877')]:
            captured = {}
            self._originate(captured, number=value, res_model=employee._name, res_id=employee.id,
                            telnyx_phone_field=field)
            self.assertIn(expected, str(captured))

    def test_queue_requires_live_call_sid(self):
        queue = self.env['connect.telnyx.queue'].create({'name': 'Support', 'direct_agents': [(4, self.caller.id)]})
        self.env['connect.telnyx.exten'].create({'number': '8454', 'dst': f'connect.telnyx.queue,{queue.id}'})
        captured = {}
        with self.assertRaisesRegex(ValidationError, 'queue extension'):
            self._originate(captured, number='8454')
        self.assertFalse(captured)

    def test_callflow_ring_group_requires_a_live_parent_before_click_to_call(self):
        colleague = self._create_web_phone_user('telnyx_group_target')
        group = self.env['connect.telnyx.ring_group'].create({
            'name': 'Sales', 'strategy': 'ordered',
            'members': [(0, 0, {'employee': user.id}) for user in (colleague, self.caller)]})
        flow = self.env['connect.telnyx.callflow'].create({'name': 'Sales flow', 'ring_group': group.id})
        self.env['connect.telnyx.exten'].create({'number': '8455', 'dst': f'connect.telnyx.callflow,{flow.id}'})
        captured = {}
        with self.assertRaises(ValidationError):
            self._originate(captured, number='8455')
        self.assertFalse(captured)

    def test_inline_flow_needs_a_dialable_target_before_voicemail(self):
        self.env['connect.telnyx.exten'].create({'number': '8456', 'dst': f'connect.user,{self.caller.id}'})
        colleague = self._create_web_phone_user('telnyx_mailbox_target')
        self._grant_group(colleague.user, 'connect.group_user')
        box = self.env['connect.telnyx.mailbox'].create({'name': 'Office', 'owner_id': colleague.user.id})
        flow = self.env['connect.telnyx.callflow'].create({
            'name': 'Office', 'voicemail_enabled': True, 'mailbox_id': box.id})
        self.env['connect.telnyx.exten'].create({'number': '8457', 'dst': f'{flow._name},{flow.id}'})
        captured = {}
        with self.assertRaises(UserError):
            self._originate(captured, number='8457')
        self.assertFalse(captured)
        flow.ring_users = colleague
        colleague.telnyx_dnd_until = fields.Datetime.now() + timedelta(hours=1)
        with self.assertRaisesRegex(ValidationError, 'mailbox call flow'):
            self._originate(captured, number='8457')
        self.assertFalse(captured)
        colleague.telnyx_dnd_until = False
        self._originate(captured, number='8457')
        self.assertIn(colleague.telnyx_client_username, captured['Texml'])

    def test_sip_click_to_call_rejects_employee_routes_needing_a_live_parent(self):
        self.caller.with_context(no_telnyx_create=True).write({
            'telnyx_sip_enabled': True, 'telnyx_sip_username': 'test-internal'})
        target = self._create_web_phone_user('telnyx_personal_target')
        self._grant_group(target.user, 'connect.group_user')
        self.env['connect.telnyx.mailbox'].create({'name': 'Office', 'owner_id': target.user.id})
        for number, employee in [('8458', target), ('8459', self.caller)]:
            self.env['connect.telnyx.exten'].create({'number': number, 'dst': f'connect.user,{employee.id}'})
        target.write({
            'telnyx_busy_action': 'voicemail', 'telnyx_dnd_until': fields.Datetime.now() + timedelta(hours=1)})
        captured = {}
        with self.assertRaisesRegex(ValidationError, 'Dial this employee'):
            self._originate(captured, number='8458', telnyx_method='sip')
        self.assertFalse(captured)
        queue = self.env['connect.telnyx.queue'].create({
            'name': 'Overflow', 'direct_agents': [(4, self.caller.id)]})
        ext = self.env['connect.telnyx.exten'].create({'number': '8460', 'dst': f'{queue._name},{queue.id}'})
        for values in ({'telnyx_busy_action': 'backup', 'telnyx_backup_number': '+12025550130'},
                       {'telnyx_busy_action': 'extension', 'telnyx_busy_exten': ext.id}):
            target.write(values)
            with self.assertRaisesRegex(ValidationError, 'Dial this employee'):
                self._originate(captured, number='8458', telnyx_method='sip')
            self.assertFalse(captured)
        target.with_context(no_telnyx_create=True).write({
            'telnyx_dnd_until': False, 'telnyx_sip_enabled': True, 'telnyx_sip_username': 'second-device',
            'telnyx_ring_strategy': 'sequence'})
        with self.assertRaisesRegex(ValidationError, 'Dial this employee'):
            self._originate(captured, number='8458', telnyx_method='sip')
        self.assertFalse(captured)

    def test_internal_sip_call_requires_the_callers_extension(self):
        self.caller.with_context(no_telnyx_create=True).write({
            'telnyx_sip_enabled': True, 'telnyx_sip_username': 'test-internal'})
        target = self._create_web_phone_user('telnyx_internal_target')
        extensions = self.env['connect.telnyx.exten']
        extensions.create({'number': '8458', 'dst': f'connect.user,{target.id}'})
        captured = {}
        with self.assertRaises(UserError):
            self._originate(captured, number='8458', telnyx_method='sip')
        self.assertFalse(captured)
        extensions.create({'number': '8459', 'dst': f'connect.user,{self.caller.id}'})
        self._originate(captured, number='8458', telnyx_method='sip')
        self.assertEqual(captured['From'], '8459')

    def test_redaction_does_not_enable_recording(self):
        self.settings.set_param('telnyx_verify_requests', True)
        self.settings.set_param('telnyx_recording_redaction', 'pii')
        self.settings.set_param('telnyx_recording_policy', 'off')
        self.assertFalse(self.settings._telnyx_dial_recording(True))
        captured = {}
        self._originate(captured)
        self.assertNotIn('RecordingRedaction', captured)
        self.assertNotIn('Record', captured)

    def test_recorded_callback_requests_carrier_filtering(self):
        self.settings.set_param('telnyx_verify_requests', True)
        self.settings.set_param('telnyx_recording_redaction', 'pci,pii,phi')
        self.settings.set_param('telnyx_recording_policy', 'mandatory')
        captured = {}
        self._originate(captured)
        self.assertEqual(captured['RecordingRedaction'], 'pci,pii,phi')

    def test_external_call_needs_a_default_or_personal_caller_id(self):
        line = self.env['connect.telnyx.outgoing_callerid'].search([('is_default', '=', True)])
        line.is_default = False
        self.caller.telnyx_outgoing_callerid = False
        captured = {}
        with self.assertRaises(ValidationError):
            self._originate(captured)
        self.assertFalse(captured)
        self.caller.telnyx_outgoing_callerid = line
        self._originate(captured)
        self.assertEqual(captured['From'], line.number)
        self.assertIn(f'callerId="{line.number}"', captured['Texml'])

    def test_personal_number_used_for_both_callback_and_external_dial(self):
        caller = self.env['connect.telnyx.outgoing_callerid'].create({
            'number': '+15550001235', 'friendly_name': 'Personal', 'sid': 'personal-did'})
        self.caller.telnyx_outgoing_callerid = caller
        captured = {}
        self._originate(captured)
        self.assertEqual(captured['From'], caller.number)
        self.assertIn(f'callerId="{caller.number}"', captured['Texml'])

    def test_originate_sends_the_application_sid(self):
        captured = {}
        self._originate(captured)
        self.assertEqual(captured['method'], 'POST')
        self.assertEqual(captured['path'], 'texml/Accounts/account-test/Calls')
        self.assertEqual(captured['ApplicationSid'], 'number-app-sid')
        self.assertEqual(captured['From'], '+15550001234')
        self.assertIn('client-telnyx_originate', captured['To'])
        channel = self.env['connect.channel'].search(
            [('sid', '=', 'call-sid-test')])
        self.assertEqual(len(channel), 1)
        self.assertEqual(channel.called, '+15559998888')

        for prefix in ('sip:', ''):
            uri = prefix + 'client-telnyx_originate@sip.telnyx.com'
            values = channel._map_telnyx_params({'CallSid': channel.sid, 'To': uri, 'Direction': 'outbound-api'})
            self.assertEqual(values['called'], '+15559998888')
            self.assertEqual(values['to'], uri)

    def _recover_number_app(self, *, missing=False):
        self._grant_group(self.caller.user, 'connect.group_user')
        self.settings.set_param('telnyx_outbound_voice_profile_id', 'qa-voice-profile')
        model = self.env['connect.telnyx.number']
        app = model.get_number_app()
        if missing:
            app.unlink()
            with self.assertRaises(AccessError):
                model.with_user(self.caller.user).get_number_app()
        else:
            app.with_context(skip_telnyx_sync=True).write({'sid': False})
        settings = self.settings.with_user(self.caller.user).with_context(
            default_sid='untrusted', default_texpy='untrusted', default_voice_url='untrusted')
        client = Mock()
        client.texml_applications.create.return_value.data.id = 'created-app'
        with patch.object(Settings, 'get_telnyx_client', return_value=client), patch.object(
                Settings, '_telnyx_api_request', return_value={'sid': 'call-recovered'}) as post:
            settings.originate_call('+15559997777')
        client.texml_applications.create.assert_called_once()
        self.assertEqual(post.call_args.kwargs['payload']['ApplicationSid'], 'created-app')
        restored = model.get_number_app()
        self.assertEqual(restored.sid, 'created-app')
        self.assertFalse(restored.texpy)
        self.assertEqual(restored.method, 'route_call')
        self.assertEqual(restored.model, 'connect.telnyx.number')
        self.assertFalse(restored.with_user(self.caller.user).has_access('write'))
        self.assertFalse(restored.with_user(self.caller.user).has_access('create'))

    def test_employee_can_recover_number_application_sid(self):
        self._recover_number_app()

    def test_employee_can_recover_missing_number_application(self):
        self._recover_number_app(missing=True)

    def test_unauthorized_caller_cannot_bootstrap_telephony(self):
        app = self.env['connect.telnyx.number'].get_number_app()
        app.with_context(skip_telnyx_sync=True).write({'sid': False})
        other = self._create_web_phone_user('other_number_app_user', originate_provider='telnyx')
        self._grant_group(other.user, 'connect.group_user')
        with patch.object(Settings, 'get_telnyx_client') as client, self.assertRaises(AccessError):
            self.settings.with_user(other.user).originate_call('+15559997777', user=self.caller.user)
        client.assert_not_called()
        self.assertFalse(app.sid)

    def test_originate_omits_empty_custom_headers(self):
        """Telnyx rejects an X- header with an empty value."""
        captured = {}
        self._originate(captured)
        self.assertNotIn('=&', captured['To'])
        self.assertFalse(captured['To'].endswith('='))
        self.assertIn('X-autoAnswer=yes', captured['To'])
        self.assertNotIn('X-Partner', captured['To'])

    def test_originate_keeps_custom_headers_that_have_a_value(self):
        captured = {}
        partner = self.env['res.partner'].create({'name': 'Callee'})
        self._originate(
            captured, res_model='res.partner', res_id=partner.id)
        self.assertIn('X-Partner={}'.format(partner.id), captured['To'])
        self.assertIn('X-CallerName=Callee', captured['To'])
        self.assertNotIn('=&', captured['To'])

    def test_originate_resolves_a_missing_account_sid(self):
        self.settings.set_param('telnyx_account_sid', False)
        captured = {}
        self._originate(captured)
        self.assertEqual(captured['path'], 'texml/Accounts/org-resolved/Calls')
