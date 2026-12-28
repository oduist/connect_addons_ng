# -*- coding: utf-8 -*-
"""Calls, recordings, messages and settings driven by VoiceML."""
from types import SimpleNamespace
from unittest.mock import patch

from odoo.exceptions import AccessError, ValidationError
from odoo.tests import new_test_user, tagged
from odoo.tools import mute_logger

from odoo.addons.connect.system_parameters import set_system_param
from voiceml.exceptions import from_response

from .common import VoiceTelTestCommon

ACCOUNT = 'AC' + '4' * 32
OURS = '+15550001111'
THEIRS = '+15550009876'


@tagged('at_install', '-post_install')
class TestLedgerEvents(VoiceTelTestCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.settings = cls.env['connect.settings'].sudo()
        cls.settings.set_param('voicetel_account_sid', ACCOUNT)
        cls.webhook = cls.env.ref('connect.user_connect_webhook')
        cls.messages = cls.env['connect.message']
        cls.pbx_user = cls._create_connect_user('vtledger', message_provider='voicetel')
        cls.user = cls.pbx_user.user

    def _client(self):
        return patch.object(
            type(self.settings), 'get_voicetel_client', autospec=True)

    def _channel(self, sid='CAledger', **vals):
        call = self.env['connect.call'].create({'status': 'in-progress'})
        return self.env['connect.channel'].create(dict({
            'sid': sid, 'status': 'in-progress', 'call': call.id,
            'caller_user': self.user.id, 'caller_pbx_user': self.pbx_user.id,
        }, **vals))

    def _receive(self, sid, **params):
        self.messages.with_user(self.webhook).voicetel_receive(dict({
            'AccountSid': ACCOUNT, 'SmsStatus': 'received', 'MessageSid': sid,
            'From': THEIRS, 'To': OURS, 'Body': 'hello', 'NumMedia': '0',
        }, **params))
        return self.messages.search([('message_sid', '=', sid)])

    def _sent(self, **vals):
        return self.messages.create(dict({
            'message_sid': 'SMsent', 'from_number': OURS, 'to_number': THEIRS,
            'status': 'sent', 'sender_user': self.user.id, 'body': 'Hi',
        }, **vals))

    # RPC

    def test_webhook_handlers_are_not_callable_over_rpc(self):
        for model, name in (
                ('connect.call', 'on_voicetel_call_status'),
                ('connect.call', 'on_voicetel_vm_recording_status'),
                ('connect.channel', 'on_voicetel_call_status'),
                ('connect.recording', 'on_voicetel_recording_status'),
                ('connect.recording', 'voicetel_download'),
                ('connect.message', 'voicetel_receive'),
                ('connect.message', 'voicetel_client_send'),
                ('connect.voicetel.outgoing_callerid', 'update_status')):
            method = getattr(self.env[model].with_user(self.user), name)
            with self._client() as client, self.assertRaises(AccessError, msg=name):
                method()
            client.assert_not_called()

    # Settings

    def test_api_key_is_masked_kept_and_removed(self):
        record = self.settings.search([], limit=1) or self.settings.create({})
        record.write({'display_voicetel_api_key': 'secret'})
        self.assertEqual(record.voicetel_api_key, 'secret')
        self.assertEqual(record.display_voicetel_api_key, '******')
        record.write({'display_voicetel_api_key': '******'})
        self.assertEqual(record.voicetel_api_key, 'secret')
        record.write({'display_voicetel_api_key': False})
        self.assertFalse(record.voicetel_api_key)

    def test_api_key_is_not_sent_over_plain_http(self):
        self.settings.set_param('voicetel_api_key', 'secret')
        self.settings.set_param('voicetel_api_host', 'voiceml.voicetel.com')
        self.assertIsNone(self.settings.get_media_auth('http://voiceml.voicetel.com/RE1'))
        self.assertTrue(self.settings.get_media_auth('https://voiceml.voicetel.com/RE1'))

    def test_dialed_number_cannot_add_markup(self):
        markup = self.settings.voicetel_external_call_route(
            '1</Number><Number>2&3', OURS, 'https://odoo.test/a?b=1&c=2')
        self.assertEqual(markup.count('<Number'), 1)
        self.assertIn('b=1&amp;c=2', markup)

    # Calls

    def test_recording_starts_through_the_sdk(self):
        channel = self._channel()
        with self._client() as client:
            client.return_value.calls.start_recording.return_value.sid = 'REmanual'
            channel.with_user(self.user)._softphone_recording_start_voicetel({'channel_sid': channel.sid})
        sid, body = client.return_value.calls.start_recording.call_args.args
        self.assertEqual(sid, channel.sid)
        self.assertEqual(body.recording_channels, 'dual')
        self.assertEqual(channel.recording_state, 'on')
        self.assertEqual(channel.recording_control_ref, 'REmanual')

    def test_second_start_does_not_record_twice(self):
        channel = self._channel(recording_state='on', recording_control_ref='REfirst')
        with self._client() as client:
            result = channel.with_user(self.user)._softphone_recording_start_voicetel(
                {'channel_sid': channel.sid})
        client.return_value.calls.start_recording.assert_not_called()
        self.assertEqual((result['state'], result['recording_ref']), ('on', 'REfirst'))

    def test_bare_username_is_matched_only_for_voicetel_events(self):
        agent = self._softphone_user()
        self.assertNotEqual(self.env['connect.user'].get_user_by_uri('vtsoftphone'), agent)
        self.env['connect.call'].on_voicetel_call_status({
            'CallSid': 'CAbare', 'Caller': 'vtsoftphone', 'Called': THEIRS, 'To': THEIRS,
            'Direction': 'inbound', 'CallStatus': 'ringing'})
        channel = self.env['connect.channel'].search([('sid', '=', 'CAbare')])
        self.assertEqual(channel.caller_pbx_user, agent)
        self.assertEqual(channel.call.direction, 'outgoing')
        self.assertEqual(channel.call.caller, 'vtsoftphone')

    def test_dialed_extension_is_not_a_username(self):
        agent = self._softphone_user()
        agent.with_context(skip_voicetel_sync=True).voicetel_username = '7189'
        users = self.env['connect.user']
        self.env['connect.call'].on_voicetel_call_status({
            'CallSid': 'CAdialed', 'Caller': THEIRS, 'Called': '7189', 'To': '7189',
            'Direction': 'inbound', 'CallStatus': 'ringing'})
        channel = self.env['connect.channel'].search([('sid', '=', 'CAdialed')])
        self.assertFalse(channel.called_pbx_user)
        self.assertEqual(channel.called, '7189')
        self.assertEqual(users._voicetel_request_user({'Caller': '7189'}), agent)
        self.assertFalse(users._voicetel_request_user(
            {'Caller': '7189', 'Direction': 'outbound-api'}))

    def test_ring_group_recording_belongs_to_the_colleague_who_answered(self):
        root = self._channel('CAgroup', caller_user=False, caller_pbx_user=False)
        silent = new_test_user(self.env, login='vtsilent')
        for sid, user, status in (
                ('CAanswered', self.user, 'completed'), ('CAsilent', silent, 'no-answer')):
            self._channel(sid, call=root.call.id, parent_channel=root.id, status=status,
                          called_user=user.id, caller_user=False, caller_pbx_user=False)
        recordings = self.env['connect.recording']
        with patch.object(type(recordings), 'voicetel_download', autospec=True):
            recordings.on_voicetel_recording_status({
                'CallSid': root.sid, 'RecordingSid': 'REgroup', 'RecordingDuration': '5',
                'RecordingStatus': 'completed', 'RecordingUrl': 'https://x.test/REgroup'})
        self.assertEqual(
            recordings.search([('sid', '=', 'REgroup')]).called_user, self.user)

    def test_call_flow_presents_the_caller_id_of_a_device(self):
        agent = self._softphone_user()
        self.env['connect.voicetel.outgoing_callerid'].search([]).is_default = False
        self.env['connect.voicetel.outgoing_callerid'].create({
            'friendly_name': 'Default', 'number': OURS,
            'callerid_type': 'number', 'is_default': True})
        flow = self.env['connect.voicetel.callflow'].create({
            'name': 'Ring', 'ring_users': agent.ids})
        self.assertIn('callerId="%s"' % OURS, str(flow.render(
            {'Caller': 'vtsoftphone', 'Direction': 'inbound'})))

    def test_price_error_does_not_stop_the_batch(self):
        self.settings.set_param('voicetel_fetch_call_prices', True)
        self.env['connect.call'].search([]).voicetel_is_price_fetched = True
        calls = self.env['connect.call'].create([
            {'status': 'completed', 'voicetel_call_sid': sid} for sid in ('CAprice1', 'CAprice2')])

        def fetch(call_model, call, sid):
            if sid == 'CAprice1':
                self.env.cr.execute('SELECT 1 FROM no_such_voicetel_table')
            call.voicetel_price = 0.5
            return True

        with mute_logger('odoo.sql_db', 'odoo.addons.connect_voicetel.models.call'), patch.object(
                type(self.env['connect.call']), '_voicetel_fetch_call_price', autospec=True,
                side_effect=fetch), patch.object(self.env.cr, 'commit') as commit:
            self.env['connect.call'].voicetel_fetch_call_prices_batch()
        self.assertEqual(commit.call_count, 2)
        self.assertEqual(calls.mapped('voicetel_is_price_fetched'), [False, True])

    def test_second_stop_does_not_use_the_marker_as_a_sid(self):
        channel = self._channel(recording_control_ref='manual-off')
        with self._client() as client:
            client.return_value.calls.list_recordings.return_value.recordings = []
            channel.with_user(self.user)._softphone_recording_stop_voicetel({'channel_sid': channel.sid})
            client.return_value.calls.update_recording.assert_not_called()

    def _softphone_user(self):
        set_system_param(self.env, 'connect.api_url', 'https://odoo.test/')
        with self._client():
            app = self.env['connect.voicetel.voiceml'].with_context(
                no_voicetel_create=True).create({'name': 'Ledger app'})
            domain = self.env['connect.voicetel.domain'].with_context(
                no_voicetel_create=True).create({
                    'friendly_name': 'Ledger', 'subdomain': 'ledgertest',
                    'application': app.id})
        return self._create_connect_user(
            'vtsoftphone', voicetel_username='vtsoftphone', voicetel_sip_enabled=True,
            voicetel_domain=domain.id, originate_provider='voicetel')

    def test_forward_forgets_the_devices_already_tried(self):
        agent = self._softphone_user()
        channel = self._channel(caller_user=agent.user.id, caller_pbx_user=agent.id)
        self._channel('CAother', call=channel.call.id)
        flow = self.env['connect.voicetel.user_callflow'].search(
            [('user', '=', agent.id)], limit=1)
        walk = self.env['connect.voicetel.user_callflow_call'].create({
            'call': channel.call.id, 'callflow': flow.id})
        with self._client() as client:
            channel.with_user(agent.user)._softphone_forward_voicetel({
                'channel_sid': channel.sid, 'number': '101'})
        self.assertEqual(client.return_value.calls.update.call_args.args[0], 'CAother')
        self.assertFalse(walk.exists())

    def test_click_to_call_reaches_a_call_flow_extension(self):
        agent = self._softphone_user()
        flow = self.env['connect.voicetel.callflow'].create({
            'name': 'Sales', 'prompt_message': 'Welcome'})
        extens = self.env['connect.voicetel.exten']
        taken = set(extens.search([]).mapped('number'))
        number = next(str(n) for n in range(7100, 8000) if str(n) not in taken)
        extens.create({'number': number, 'model': flow._name, 'res_id': flow.id})
        with self._client() as client:
            create = client.return_value.calls.create
            create.return_value.sid = 'CAflow'
            with patch.object(type(self.settings), '_voicetel_hold_webhooks', autospec=True) as hold:
                self.settings.originate_call(number, user=agent.user)
        self.assertEqual(hold.call_args.args[1], 'CAflow')
        self.assertIn('Welcome', create.call_args.args[0].twiml)

    def test_refused_click_to_call_shows_the_reason(self):
        agent = self._softphone_user()
        self.env['connect.voicetel.outgoing_callerid'].search([]).is_default = False
        self.env['connect.voicetel.outgoing_callerid'].create({
            'friendly_name': 'Default', 'number': OURS,
            'callerid_type': 'number', 'is_default': True})
        with self._client() as client:
            client.return_value.calls.create.side_effect = from_response(
                400, 21210, None, 'Caller ID is not verified')
            with self.assertRaisesRegex(ValidationError, 'Caller ID is not verified'):
                self.settings.originate_call(THEIRS, user=agent.user)

    def test_click_to_call_cleans_a_formatted_number(self):
        agent = self._softphone_user()
        self.env['connect.voicetel.outgoing_callerid'].search([]).is_default = False
        self.env['connect.voicetel.outgoing_callerid'].create({
            'friendly_name': 'Default', 'number': OURS,
            'callerid_type': 'number', 'is_default': True})
        for index, (number, dialed) in enumerate((
                ('+44 (0)20 7946 0958', '+442079460958'),
                ('+39 (0)6 1234 5678', '+390612345678'),
                ('+49 89/123 456', '+4989123456'))):
            with self._client() as client:
                create = client.return_value.calls.create
                create.return_value.sid = 'CAformat%s' % index
                self.settings.originate_call(number, user=agent.user)
            self.assertIn('>%s</Number>' % dialed, create.call_args.args[0].twiml)

    def test_click_to_call_keeps_the_dialed_extension(self):
        agent = self._softphone_user()
        app = self.env['connect.voicetel.voiceml'].with_context(no_voicetel_create=True)
        for number in ('0719', '71900'):
            target = app.create({
                'name': number, 'voiceml': '<Response><Say>To %s</Say></Response>' % number})
            self.env['connect.voicetel.exten'].create({
                'number': number, 'model': target._name, 'res_id': target.id})
            with self._client() as client:
                create = client.return_value.calls.create
                create.return_value.sid = 'CA' + number
                self.settings.originate_call(number, user=agent.user)
            self.assertIn('To ' + number, create.call_args.args[0].twiml)

    def test_voicemail_without_a_phone_is_visible_to_its_owner(self):
        owner = self._create_connect_user('vtmailbox', voicemail_enabled=True)
        flow = self.env['connect.voicetel.user_callflow'].search([('user', '=', owner.id)])
        self.assertEqual(flow.callflow_type, 'voicemail')
        users = self.env['connect.user'].with_user(self.webhook)
        steps = {
            'CAmailbox': lambda request: users.browse(owner.id).voicetel_render(request),
            # Click-to-call rendered the voicemail before the call existed.
            'CAinline': lambda request: users.voicetel_on_call_action(
                owner.id, dict(request, done_callflows=str(flow.id))),
        }
        for sid, step in steps.items():
            call = self._channel(sid, caller_user=False, caller_pbx_user=False).call
            calls = self.env['connect.call'].with_user(owner.user)
            self.assertFalse(calls.search([('id', '=', call.id)]))
            step({'CallSid': sid, 'Caller': THEIRS, 'CallStatus': 'in-progress'})
            self.assertEqual(calls.search([('id', '=', call.id)]), call)
            self.assertEqual(call.called_pbx_users, owner)

    def test_absent_voicemail_is_ignored(self):
        channel = self._channel()
        self.env['connect.call'].on_voicetel_vm_recording_status({
            'CallSid': channel.sid, 'RecordingStatus': 'absent', 'RecordingUrl': 'https://x.test/RE1'})
        self.assertFalse(channel.call.voicemail_url)

    # Messages

    def test_inbound_text_is_escaped_and_linked_to_the_new_contact(self):
        message = self._receive('SMescape', Body='1 < 2 <b>bold</b>')
        self.assertEqual(message.res_model, 'res.partner')
        self.assertEqual(message.partner.id, message.res_id)
        note = self.env['mail.message'].search([('connect_message', '=', message.id)])
        self.assertIn('&lt;b&gt;', str(note.body))
        self.assertEqual(note.author_id, message.partner)

    def test_reply_goes_to_the_contact_that_was_written_to(self):
        self.env['connect.voicetel.outgoing_callerid'].create({
            'friendly_name': 'Default', 'number': OURS,
            'callerid_type': 'number', 'is_default': True})
        contacts = self.env['res.partner'].create([
            {'name': name, 'phone': THEIRS} for name in ('First', 'Second')])
        for contact in contacts:
            self._send(contact)
            self.assertEqual(self._receive('SMfrom%s' % contact.id).partner, contact)
            self.messages.search([('message_sid', '=', 'SMnew')]).unlink()

    def test_text_from_a_document_belongs_to_its_contact(self):
        self.env['connect.voicetel.outgoing_callerid'].create({
            'friendly_name': 'Default', 'number': OURS,
            'callerid_type': 'number', 'is_default': True})
        contacts = self.env['res.partner'].create([
            {'name': name, 'phone': THEIRS} for name in ('First', 'Second')])
        for contact in contacts:
            # Any readable record with a contact will do.
            document = new_test_user(self.env, login='vtdoc%s' % contact.id)
            document.partner_id = contact
            self._send(document)
            message = self.messages.search([('message_sid', '=', 'SMnew')])
            self.assertEqual(message.partner, contact)
            message.unlink()

    def test_note_keeps_links_and_media_intact(self):
        message = self._receive(
            'SMlinks', Body='See https://x.test/?a=1', MediaUrl0='https://media.test/1.png',
            MediaContentType0='image/png', NumMedia='1')
        note = str(self.env['mail.message'].search([('connect_message', '=', message.id)]).body)
        self.assertIn('src="https://media.test/1.png"', note)
        self.assertNotIn('#58;', note)
        self.assertIn('href="https://x.test/?a=1"', note)

    def test_repeated_inbound_delivery_is_stored_once(self):
        self._receive('SMtwice')
        self.assertEqual(len(self._receive('SMtwice')), 1)

    def test_reply_to_an_unlinked_message_is_still_routed(self):
        self._sent()
        self.assertTrue(self._receive('SMreply').res_id)

    def test_bad_default_values_keep_the_message(self):
        number = self.env['connect.voicetel.number'].with_context(
            skip_voicetel_sync=True).create({'phone_number': OURS})
        self.env['connect.voicetel.message_configuration'].create({
            'number': number.id, 'default_values': "{'no_such_field': 1}"})
        message = self._receive('SMbaddefault')
        self.assertTrue(message)
        self.assertFalse(message.res_id)

    def test_receipt_without_a_sid_changes_nothing(self):
        message = self._sent(message_sid=False)
        self.messages.voicetel_receive({'AccountSid': ACCOUNT, 'MessageStatus': 'failed'})
        self.assertEqual(message.status, 'sent')

    def test_late_receipt_does_not_undo_a_failure(self):
        message = self._sent()
        for status in ('failed', 'sent'):
            self.messages.voicetel_receive({
                'AccountSid': ACCOUNT, 'MessageSid': 'SMsent', 'MessageStatus': status})
        self.assertEqual(message.status, 'failed')
        self.assertTrue(message.has_error)

    def _send(self, record, body='1 < 2'):
        with self._client() as client:
            create = client.return_value.messages.create
            create.return_value = SimpleNamespace(
                sid='SMnew', account_sid=ACCOUNT, num_media='0',
                error_code=None, error_message=None)
            self.messages.with_user(self.user).send(
                THEIRS, body, res_id=record.id, res_model=record._name)
        return create

    def test_send_uses_the_default_caller_id_and_escapes_the_note(self):
        self.env['connect.voicetel.outgoing_callerid'].create({
            'friendly_name': 'Default', 'number': OURS,
            'callerid_type': 'number', 'is_default': True})
        partner = self.env['res.partner'].create({'name': 'Customer'})
        create = self._send(partner)
        self.assertEqual(create.call_args.kwargs['from_'], OURS)
        self.assertIn('1 &lt; 2', str(partner.message_ids[0].body))

    def test_send_refuses_a_record_the_user_cannot_open(self):
        self.env['connect.voicetel.outgoing_callerid'].create({
            'friendly_name': 'Default', 'number': OURS,
            'callerid_type': 'number', 'is_default': True})
        partner = self.env['res.partner'].create({'name': 'Private'})
        self.env['ir.rule'].create({
            'name': 'Hide the contact', 'model_id': self.env.ref('base.model_res_partner').id,
            'domain_force': "[('id', '!=', %d)]" % partner.id})
        with self._client() as client, self.assertRaises(AccessError):
            self.messages.with_user(self.user).send(
                THEIRS, 'Hi', res_id=partner.id, res_model='res.partner', outgoing_callerid=OURS)
        client.return_value.messages.create.assert_not_called()

    def test_only_connect_users_can_send(self):
        self.env['connect.voicetel.outgoing_callerid'].create({
            'friendly_name': 'Default', 'number': OURS,
            'callerid_type': 'number', 'is_default': True})
        for login, group in (('vtportal', 'base.group_portal'), ('vtstaff', 'base.group_user')):
            user = new_test_user(self.env, login=login, groups=group)
            with self._client() as client, patch.object(
                    type(self.settings), '_get_message_provider', autospec=True,
                    return_value='voicetel'), self.assertRaises(AccessError):
                self.messages.with_user(user).send(THEIRS, 'Hi')
            client.return_value.messages.create.assert_not_called()

    def test_chatter_error_keeps_the_receipt(self):
        partner = self.env['res.partner'].create({'name': 'Customer'})
        with self._client() as client, patch.object(
                type(partner), 'message_post', autospec=True,
                side_effect=ValidationError('No discussion')):
            client.return_value.messages.create.return_value = SimpleNamespace(
                sid='SMkept', account_sid=ACCOUNT, num_media='0',
                error_code=None, error_message=None)
            self.messages.with_user(self.user).send(
                THEIRS, 'Hi', res_id=partner.id, res_model='res.partner', outgoing_callerid=OURS)
        self.assertTrue(self.messages.search([('message_sid', '=', 'SMkept')]))

    def test_refusal_reason_reaches_the_user(self):
        with self._client() as client:
            client.return_value.messages.create.return_value = SimpleNamespace(
                sid='SMno', account_sid=ACCOUNT, num_media='0',
                error_code=21610, error_message='Recipient opted out')
            with self.assertRaisesRegex(ValidationError, 'Recipient opted out'):
                self.messages.with_user(self.user).send(
                    THEIRS, 'Hi', outgoing_callerid=OURS)

    def test_removed_number_removes_its_message_configuration(self):
        number = self.env['connect.voicetel.number'].create({'phone_number': OURS})
        config = self.env['connect.voicetel.message_configuration'].create({'number': number.id})
        number.unlink()
        self.assertFalse(config.exists())

    # Caller IDs

    def test_verified_caller_id_is_protected(self):
        caller = self.env['connect.voicetel.outgoing_callerid'].create({
            'friendly_name': 'Mobile', 'number': THEIRS})
        self.assertEqual(caller.status, 'not validated')
        params = {'Called': THEIRS, 'VerificationStatus': 'success', 'OutgoingCallerIdSid': 'PN1'}
        caller.update_status(params)
        caller.update_status(dict(params, VerificationStatus='failed'))
        self.assertEqual((caller.status, caller.sid), ('validated', 'PN1'))
        with self.assertRaises(ValidationError):
            caller.number = '+15550007777'

    def test_ordinary_user_cannot_start_a_verification_call(self):
        caller = self.env['connect.voicetel.outgoing_callerid'].create({
            'friendly_name': 'Mobile', 'number': THEIRS})
        user = new_test_user(self.env, login='vtplain', groups='base.group_user,connect.group_user')
        with self._client() as client, self.assertRaises(AccessError):
            caller.with_user(user).validate()
        client.return_value.outgoing_caller_ids.create.assert_not_called()

    def test_sync_does_not_send_names_back(self):
        caller = self.env['connect.voicetel.outgoing_callerid'].with_context(
            skip_validation=True, skip_voicetel_sync=True).create({
                'friendly_name': 'Old', 'number': THEIRS, 'sid': 'PN1', 'status': 'validated'})
        with self._client() as client:
            remote = client.return_value.outgoing_caller_ids
            remote.iter.return_value = [SimpleNamespace(
                sid='PN1', phone_number=THEIRS, friendly_name=None)]
            caller.sync_outgoing_callerid('outgoing_callerid')
            remote.update.assert_not_called()
        self.assertEqual(caller.friendly_name, THEIRS)

    def test_already_verified_number_keeps_its_users(self):
        caller = self.env['connect.voicetel.outgoing_callerid'].create({
            'friendly_name': 'Mobile', 'number': THEIRS})
        self.pbx_user.voicetel_outgoing_callerid = caller
        with self._client() as client:
            remote = client.return_value
            remote.outgoing_caller_ids.create.side_effect = from_response(
                400, 21450, None, 'Phone number is already verified')
            remote.outgoing_caller_ids.iter.return_value = [SimpleNamespace(
                sid='PN1', phone_number=THEIRS, friendly_name='Mobile')]
            remote.incoming_phone_numbers.iter.return_value = []
            caller.validate()
        self.assertEqual((caller.sid, caller.status), ('PN1', 'validated'))
        self.assertEqual(self.pbx_user.voicetel_outgoing_callerid, caller)
