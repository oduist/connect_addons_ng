from datetime import timedelta
from unittest.mock import patch

from odoo import fields
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import tagged

from .common import TelnyxTestCommon


@tagged('post_install', '-at_install')
class TestTelnyxAgenda(TelnyxTestCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.employee = cls._create_web_phone_user('agenda_operator', originate_provider='telnyx')
        cls.peer = cls._create_web_phone_user('agenda_peer', originate_provider='telnyx')
        cls.user = cls.employee.user
        cls.agenda = cls.env['connect.user'].with_user(cls.user)
        cls.number = '+48221811004'
        cls.contact = cls.env['res.partner'].create({'name': 'Agenda Sample', 'phone': cls.number})
        cls.today = fields.Date.context_today(cls.agenda)
        cls.tomorrow = cls.today + timedelta(days=1)
        cls.row = cls.contact.activity_schedule(
            'mail.mail_activity_data_call', date_deadline=cls.today - timedelta(days=1),
            summary='Discuss terms', user_id=cls.user.id)
        cls.contact.activity_schedule('mail.mail_activity_data_call', date_deadline=cls.today,
                                      summary='Other agent', user_id=cls.peer.user.id)
        cls.contact.activity_schedule('mail.mail_activity_data_todo', date_deadline=cls.today,
                                      summary='Do not show', user_id=cls.user.id)

    def plan(self):
        return self.agenda.telnyx_agenda()['rows'][0]

    def test_unselected_provider_allows_reschedule_but_not_call(self):
        settings = type(self.env['connect.settings'])
        with patch.object(settings, '_get_originate_provider', side_effect=UserError('Choose provider')):
            self.assertEqual(self.agenda.telnyx_agenda()['methods'], [])
            self.agenda.telnyx_agenda_reschedule(self.row.id, self.plan()['revision'], str(self.tomorrow))
            self.assertEqual(self.plan()['period'], 'later')
            with self.assertRaises(UserError):
                self.agenda.telnyx_agenda_call(self.row.id, self.plan()['revision'], 'client')

    def test_device_selection_cannot_fall_through_to_another_provider(self):
        settings = self.env['connect.settings'].with_user(self.user)
        with patch.object(type(settings), '_get_originate_provider', return_value='infobip') as provider, \
                patch.object(type(settings), '_originate_telnyx') as send:
            with self.assertRaises(ValidationError):
                settings.telnyx_originate_selected(self.number, telnyx_method='sip')
            send.assert_not_called()
            provider.return_value = 'telnyx'
            settings.telnyx_originate_selected(self.number, telnyx_method='sip')
            self.assertEqual(send.call_args.args[-1], {'telnyx_method': 'sip'})
            settings.telnyx_originate_selected(
                self.number, 'hr.employee', 1, telnyx_method='sip', telnyx_phone_field='private_phone')
            self.assertEqual(send.call_args.args[-1], {'telnyx_method': 'sip', 'telnyx_phone_field': 'private_phone'})

    def test_only_own_phone_activities_and_search(self):
        agenda = self.agenda.telnyx_agenda()
        self.assertEqual(agenda['counts'], {'all': 1, 'overdue': 1, 'today': 0, 'later': 0})
        self.assertEqual(self.plan()['title'], 'Discuss terms')
        self.assertEqual(self.plan()['number'], self.number)
        for query in ('terms', 'Sample', '22181'):
            self.assertEqual(self.agenda.telnyx_agenda(query, 'overdue')['counts']['all'], 1)
        self.assertFalse(self.agenda.telnyx_agenda('Other agent')['rows'])
        self.assertFalse(self.agenda.telnyx_agenda('', 'later')['rows'])
        with self.assertRaises(AccessError):
            self.agenda.with_user(self.peer.user).telnyx_agenda_finish(
                self.row.id, self.plan()['revision'], 'Wrong employee')

    def test_unreadable_source_omits_title_number_and_count(self):
        plan = self.plan()
        self.env['ir.access'].create({'operation': 'crud',
            'name': 'No agenda contact',
            'model_id': self.env['ir.model']._get_id('res.partner'),
            'domain': str([('id', '!=', self.contact.id)]),
        })
        result = self.agenda.telnyx_agenda()
        self.assertEqual(result['counts']['all'], 0)
        self.assertFalse(result['rows'])
        with self.assertRaises(AccessError):
            self.agenda.telnyx_agenda_call(self.row.id, plan['revision'], 'client')
        with self.assertRaises(AccessError):
            self.agenda.telnyx_agenda_reschedule(self.row.id, plan['revision'], str(self.tomorrow))

    def test_reschedule_conflict_and_reassignment(self):
        old = self.plan()['revision']
        self.agenda.telnyx_agenda_reschedule(self.row.id, old, str(self.tomorrow))
        self.assertEqual(self.plan()['period'], 'later')
        with self.assertRaises(UserError):
            self.agenda.telnyx_agenda_finish(self.row.id, old, 'From an outdated tab')
        current = self.plan()['revision']
        self.row.user_id = self.peer.user
        with self.assertRaises(AccessError):
            self.agenda.telnyx_agenda_finish(self.row.id, current, 'After reassignment')

    def test_manual_call_feedback_and_followup(self):
        self._grant_group(self.user, 'base.group_partner_manager')
        plan = self.plan()
        self.assertTrue(plan['can_follow'])
        key, revision = plan['id'], plan['revision']
        with self.assertRaises(ValidationError):
            self.agenda.telnyx_log_call(self.number, 'incoming', 'busy', 6, 'Wait')
        result = self.agenda.telnyx_log_call(
            self.number, 'outgoing', 'completed', 34, 'Discussed <delivery>',
            activity_id=key, revision=revision)
        call = self.env['connect.call'].browse(result)
        self.assertTrue(call.telnyx_manual)
        self.assertFalse(call.channels or call.telnyx_call_sid)
        self.assertEqual(call.origin_ref, self.contact)
        self.assertEqual(call.caller_user, self.user)
        self.assertEqual(self.plan()['call']['id'], result)
        self.assertIn('Discussed', self.plan()['call']['summary'])
        with self.assertRaises(UserError):
            self.agenda.telnyx_log_call(
                self.number, 'outgoing', 'completed', 34, 'Repeated', activity_id=key, revision=revision)
        self.agenda.telnyx_agenda_finish(key, revision, 'Agreed on delivery', 'Send quote', str(self.tomorrow))
        self.assertFalse(self.agenda.telnyx_agenda()['rows'])
        self.assertEqual(len(self.contact.activity_ids.filtered(lambda act: act.summary == 'Send quote')), 1)
        with self.assertRaises(AccessError):
            self.agenda.telnyx_agenda_finish(key, revision, 'Duplicate', 'Send quote', str(self.tomorrow))
        self.assertTrue(self.contact.message_ids.filtered(lambda msg: 'Agreed on delivery' in (msg.body or '')))

    def test_activity_history_and_manual_logs_follow_the_recipient(self):
        def log(number, direction):
            return self.agenda.telnyx_log_call(
                number, direction, 'completed', 4, 'Notes', activity_id=self.row.id,
                revision=self.plan()['revision'])

        original = log(self.number, 'incoming')
        other = self.env['res.partner'].create({'name': 'New recipient', 'phone': self.number})
        self.row.res_id = other.id
        self.assertFalse(self.plan()['call'])
        replacement = log(self.number, 'outgoing')
        self.assertEqual(self.plan()['call']['id'], replacement)
        self.row.res_id = self.contact.id
        self.assertEqual(self.plan()['call']['id'], original)
        self.contact.phone = '+48221811005'
        self.assertFalse(self.plan()['call'])
        changed = log(self.contact.phone, 'outgoing')
        self.assertEqual(self.plan()['call']['id'], changed)

    def test_unanswered_incoming_log_stays_linked_after_rescheduling(self):
        for result in ('busy', 'no-answer'):
            with self.subTest(result=result):
                row = self.contact.activity_schedule(
                    'mail.mail_activity_data_call', date_deadline=self.today,
                    summary=result, user_id=self.user.id)

                def current():
                    return next(item for item in self.agenda.telnyx_agenda()['rows'] if item['id'] == row.id)

                call_id = self.agenda.telnyx_log_call(
                    self.number, 'incoming', result, 0, 'Try again', activity_id=row.id,
                    revision=current()['revision'])
                self.agenda.telnyx_agenda_reschedule(row.id, current()['revision'], str(self.tomorrow))
                plan = current()
                self.assertEqual(plan['call']['id'], call_id)
                self.assertEqual(plan['call']['status'], result)
                self.assertFalse(plan['can_create_task'])
                with self.assertRaises(UserError):
                    self.agenda.telnyx_log_call(
                        self.number, 'incoming', result, 0, 'Duplicate', activity_id=row.id,
                        revision=plan['revision'])

    def test_incoming_log_is_visible_to_its_author(self):
        key = self.agenda.telnyx_log_call(self.number, 'incoming', 'completed', 12, 'Checked the order')
        call = self.env['connect.call'].with_user(self.user).search([('id', '=', key)])
        self.assertEqual(call.answered_user, self.user)
        self.assertEqual(call.partner, self.contact)
        self.assertFalse(call.with_user(self.peer.user).search([('id', '=', key)]))

    def test_task_requires_the_current_operators_completed_call_and_project_rights(self):
        self.assertFalse(self.plan()['can_create_task'])
        revision = self.plan()['revision']
        call_id = self.agenda.telnyx_log_call(
            self.number, 'outgoing', 'completed', 13, 'Private conversation',
            activity_id=self.row.id, revision=revision)
        args = (self.row.id, revision, call_id)
        call = self.env['connect.call'].browse(call_id)
        with patch.object(type(self.contact), '_connect_document_types', return_value={}):
            self.assertFalse(self.plan()['can_create_task'])
            with self.assertRaises(AccessError):
                self.agenda.telnyx_agenda_task(*args)
        if 'tasks' not in self.contact._connect_document_types():
            return
        self._grant_group(self.user, 'project.group_project_user')
        self.assertTrue(self.plan()['can_create_task'])
        self.assertEqual(self.agenda.telnyx_agenda_task(*args), {
            'model': 'project.task', 'context': {'default_partner_id': self.contact.id},
        })
        with self.assertRaises(AccessError):
            self.agenda.with_user(self.peer.user).telnyx_agenda_task(*args)
        with self.assertRaises(AccessError):
            self.agenda.telnyx_agenda_task(self.row.id, revision, call_id + 1)
        call.write({'status': 'busy'})
        self.assertFalse(self.plan()['can_create_task'])
        with self.assertRaises(AccessError):
            self.agenda.telnyx_agenda_task(*args)
        call.write({'status': 'completed', 'partner': self.peer.user.partner_id.id})
        self.assertFalse(self.plan()['can_create_task'])
        with self.assertRaises(AccessError):
            self.agenda.telnyx_agenda_task(*args)

    def test_task_rechecks_customer_even_when_the_number_is_unchanged(self):
        revision = self.plan()['revision']
        other = self.env['res.partner'].create({'name': 'Different contact', 'phone': self.number})
        with patch.object(type(self.agenda), '_agenda_party', return_value=(other, self.number)):
            with self.assertRaises(UserError):
                self.agenda.telnyx_agenda_task(self.row.id, revision, 1)

    def _callback_settings(self):
        settings = self.env['connect.settings'].sudo()
        settings.set_param('telnyx_account_sid', 'account')
        self.env['connect.telnyx.number'].get_number_app().with_context(
            skip_telnyx_sync=True).write({'sid': 'app'})
        self.env['connect.telnyx.outgoing_callerid'].create({
            'number': '+15550001356', 'friendly_name': 'Agenda', 'is_default': True})
        return settings

    def test_unconfirmed_callback_neither_creates_a_channel_nor_retries(self):
        settings = self._callback_settings()
        self.employee.with_context(no_telnyx_create=True).write({
            'telnyx_sip_enabled': True, 'telnyx_sip_username': 'agenda-sip'})
        plan = self.plan()
        channels = self.env['connect.channel']
        for method in ('client', 'sip'):
            for response in ({}, {'errors': ['unknown']}, {'sid': 'conflict', 'errors': ['unknown']}):
                with self.subTest(method=method, response=response), patch.object(
                        type(settings), '_telnyx_api_request', return_value=response) as api:
                    with self.assertRaises(UserError):
                        self.agenda.telnyx_agenda_call(self.row.id, plan['revision'], method)
                    api.assert_called_once()
                    self.assertFalse(channels.search([('caller_user', '=', self.user.id)]))

    def test_number_only_lead_keeps_call_until_customer_changes(self):
        if 'crm.lead' not in self.env:
            self.skipTest('CRM is optional')
        self._grant_group(self.user, 'sales_team.group_sale_salesman_all_leads')
        settings = self._callback_settings()
        self.employee.with_context(no_telnyx_create=True).write({
            'telnyx_sip_enabled': True, 'telnyx_sip_username': 'agenda-sip'})
        lead = self.env['crm.lead'].create({
            'name': 'Number only', 'phone': self.number, 'user_id': self.user.id,
            'company_id': self.env.company.id})
        activity = lead.activity_schedule('mail.mail_activity_data_call', date_deadline=self.today,
                                          summary='Lead callback', user_id=self.user.id)

        def plan():
            return next(item for item in self.agenda.telnyx_agenda()['rows'] if item['id'] == activity.id)

        revision = plan()['revision']
        with patch.object(type(settings), '_telnyx_api_request', return_value={'sid': 'lead-agenda'}) as api:
            self.agenda.telnyx_agenda_call(activity.id, revision, 'sip')
        payload = api.call_args.kwargs['payload']
        self.env['connect.call']._on_telnyx_call_status({
            'CallSid': 'lead-agenda', 'Direction': 'outbound-api', 'From': payload['From'],
            'To': payload['To'], 'CallStatus': 'initiated'})
        call = self.env['connect.channel'].search([('sid', '=', 'lead-agenda')]).call
        self.assertEqual(call.partner, self.contact)
        self.assertEqual(plan()['call']['id'], call.id)
        with self.assertRaisesRegex(UserError, 'already linked'):
            self.agenda.telnyx_log_call(self.number, 'outgoing', 'completed', 4, 'duplicate',
                                        activity_id=activity.id, revision=revision)
        lead.partner_id = self.contact
        self.assertFalse(plan()['call'])

    def test_callback_request_keeps_call_when_provider_matches_contact(self):
        settings = self._callback_settings()
        self.employee.with_context(no_telnyx_create=True).write({
            'telnyx_sip_enabled': True, 'telnyx_sip_username': 'agenda-sip'})
        source = self.env['connect.call'].create({
            'direction': 'incoming', 'caller': self.number, 'called': '+12025550195',
            'status': 'completed', 'routing_company_id': self.env.company.id, 'telnyx_logged': True})
        request, _ = self.env['connect.telnyx.callback']._assign_callback(
            source, self.employee, 'Queue callback', 'Please call back', False)
        activity = request._phone_activities()

        def plan():
            return next(item for item in self.agenda.telnyx_agenda()['rows'] if item['id'] == activity.id)

        revision = plan()['revision']
        with patch.object(type(settings), '_telnyx_api_request', return_value={'sid': 'queue-agenda'}):
            self.agenda.telnyx_agenda_call(activity.id, revision, 'sip')
        channel = self.env['connect.channel'].search([('sid', '=', 'queue-agenda')])
        call = self.env['connect.call'].create({
            'direction': 'outgoing', 'caller_user': self.user.id, 'called': self.number,
            'status': 'completed', 'partner': self.contact.id})
        channel.call = call
        call._assign_originate_origin()
        self.assertEqual(plan()['call']['id'], call.id)
        with self.assertRaisesRegex(UserError, 'already linked'):
            self.agenda.telnyx_log_call(self.number, 'outgoing', 'completed', 4, 'duplicate',
                                        activity_id=activity.id, revision=revision)

    def test_callback_pins_origin_and_activity_on_channel(self):
        settings = self._callback_settings()
        plan = self.plan()
        with patch.object(type(settings), '_telnyx_api_request', return_value={'sid': 'agenda-test'}) as api:
            self.agenda.telnyx_agenda_call(self.row.id, plan['revision'], 'client')
            self.assertIn(self.number, api.call_args.kwargs['payload']['Texml'])
        channel = self.env['connect.channel'].search([('sid', '=', 'agenda-test')])
        self.assertEqual(channel.telnyx_agenda_source['activity'], self.row.id)
        call = self.env['connect.call'].create({'direction': 'outgoing', 'caller_user': self.user.id,
                                                'called': self.number, 'status': 'in-progress'})
        channel.call = call
        call._assign_originate_origin()
        self.assertEqual(call.origin_ref, self.contact)
        self.assertEqual(self.plan()['call']['id'], call.id)
        self.assertEqual(call.telnyx_agenda_ref, self.row.id)
