"""Business-scoped message identity and separate voice consent."""

import json
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from xml.etree import ElementTree

from odoo.addons.connect.system_parameters import set_system_param
from odoo import fields, release
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import Form, tagged

from .common import TwilioTestCommon, fixture_number


@tagged('at_install', '-post_install')
class TestWhatsAppIdentity(TwilioTestCommon):
    account = 'AC' + '1' * 32
    customer = fixture_number(83)
    external = 'US.Example001'
    parent = 'US.ENT.Customer012'

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.settings = cls.env['connect.settings'].sudo()
        for key, value in {'account_sid': cls.account, 'auth_token': 'local_auth', 'twilio_verify_requests': True,
                           'twilio_browser_whatsapp': True, 'twilio_auto_sync': False}.items():
            cls.settings.set_param(key, value)
        set_system_param(cls.env, 'connect.api_url', 'https://messages.example.org/')
        cls.settings.invalidate_cache(['api_url'])
        cls.domain = cls.env['connect.twilio.domain'].with_context(no_twilio_create=True).create({
            'friendly_name': 'Business calls', 'subdomain': 'businesscalls'})
        cls.sender, cls.alternate = cls.env['connect.whatsapp_sender'].create([
            {'number': '+12025550181', 'status': 'ONLINE'}, {'number': '+12025550182', 'status': 'ONLINE'}])
        cls.operator = cls._create_connect_user('waemployee', username='waemployee', client_enabled=True,
            domain=cls.domain.id, whatsapp_sender_id=cls.alternate.id, originate_provider='twilio')
        cls.user = cls.operator.user
        cls.user.write({'group_ids' if release.version_info[0] >= 19 else 'groups_id': [
            (4, cls.env.ref('connect.group_user').id)]})
        cls.messages = cls.env['connect.message']
        cls.permissions = cls.env['connect.twilio.whatsapp.permission']
        cls.contact = cls.env.ref('connect_twilio.request_contact_info')
        cls.voice = cls.env.ref('connect_twilio.voice_call_request')
        cls.webhook = cls.env.ref('connect.user_connect_webhook')
        cls.partner = cls.env['res.partner'].create({'name': 'Alice Test', 'phone': cls.customer})

    def setUp(self):
        super().setUp()
        self.client = MagicMock()
        self.client.messages.create.side_effect = [
            SimpleNamespace(sid='SM%032x' % i, account_sid=self.account, status='queued') for i in range(6)]
        self.client.calls.create.return_value.sid = 'CA' + '3' * 32
        self.client.calls.create.return_value.account_sid = self.account
        self.startPatcher(patch.object(type(self.settings), 'get_client', return_value=self.client))

    def receive(self, sid, source=None, sender=None, trusted=True, **extra):
        data = {'AccountSid': self.account, 'MessageSid': sid, 'MessageStatus': 'received',
                'From': 'whatsapp:' + (source or self.customer), 'To': 'whatsapp:' + (sender or self.sender).number,
                'Body': 'Hello', **extra}
        self.messages.with_user(self.webhook)._receive_twilio(data, verified=trusted)
        return self.messages.search([('message_sid', '=', sid)])

    def outgoing(self, target, partner):
        return self.messages.sudo().create({
            'message_type': 'WhatsApp', 'message_sid': 'SMout' + str(partner.id), 'account_sid': self.account,
            'from_number': self.sender.number, 'to_number': target, 'direction': 'outgoing', 'status': 'sent',
            'partner': partner.id, 'res_model': partner._name, 'res_id': partner.id,
            'twilio_company_id': self.env.company.id})

    def test_address_change_retains_document_but_never_dials_the_hidden_number(self):
        previous = self.outgoing(self.customer, self.partner)
        visible = self.receive('SMfirst', ExternalUserId='whatsapp:' + self.external,
                               ParentExternalUserId='whatsapp:' + self.parent,
                               Body='VOICE_CALL_REQUEST', ButtonPayload='ACCEPTED')
        self.assertTrue(visible.twilio_identity_verified)
        self.assertEqual(visible.twilio_call_permission, 'accepted')
        hidden = self.receive('SMhidden', self.parent, ExternalUserId=self.external,
                              ParentExternalUserId=self.parent, OriginalRepliedMessageSid=previous.message_sid)
        self.assertEqual(hidden.parent_message, previous)
        self.assertEqual(hidden.res_id, self.partner.id)
        self.assertTrue(hidden.twilio_wa_hidden)
        self.assertFalse(hidden.twilio_call_permission)
        self.assertEqual(hidden.action_twilio_reply()['context']['default_phone'], self.parent)
        next_message = self.receive('SMnext', self.external, ExternalUserId='whatsapp:' + self.external)
        self.assertEqual(next_message.res_id, self.partner.id)
        self.assertFalse(next_message.twilio_unmatched)
        with self.assertRaises(ValidationError):
            hidden.with_user(self.user).action_twilio_whatsapp_call()
        self.client.calls.create.assert_not_called()

    def test_signed_inbound_links_without_prior_outbound_and_chatter_keeps_sender(self):
        visible = self.receive('SMvisible', ExternalUserId=self.external)
        self.assertEqual(visible.res_id, self.partner.id)
        hidden = self.receive('SMhidden', self.external, ExternalUserId=self.external)
        self.assertEqual(hidden.res_id, self.partner.id)
        mail = self.env['mail.message'].search([('connect_message', '=', hidden.id)], limit=1)
        ctx = self.messages.with_user(self.user).action_twilio_chatter_reply(mail.id)['context']
        self.assertEqual(ctx['default_whatsapp_sender_id'], self.sender.id)
        self.assertEqual(ctx['default_phone'], self.external)
        self.assertEqual(ctx['default_res_id'], self.partner.id)

    def test_first_message_from_a_new_contact_is_linked_to_that_contact(self):
        msg = self.receive('SMnewcontact', fixture_number(84))
        self.assertEqual(msg.res_model, 'res.partner')
        self.assertEqual(msg.partner.id, msg.res_id)
        mail = self.env['mail.message'].search([('connect_message', '=', msg.id)], limit=1)
        self.assertEqual(mail.author_id, msg.partner)

    def test_request_prefers_the_template_of_the_original_sender(self):
        self.contact.sid = False
        generic, own = self.contact.copy(), self.contact.copy({'sender_id': self.sender.id})
        for template, digit in ((generic, '7'), (own, '8')):
            template.with_context(skip_check=True).write({
                'sid': 'HX' + digit * 32, 'twilio_account_sid': self.account})
        hidden = self.receive('SMhidden', self.external, ExternalUserId=self.external)
        ctx = hidden.with_user(self.user).action_twilio_request_contact()['context']
        self.assertEqual(ctx['default_content_template_id'], own.id)

    def test_unsigned_and_other_business_never_supply_aliases(self):
        self.outgoing(self.customer, self.partner)
        self.receive('SMunverified', ExternalUserId=self.external, trusted=False)
        hidden = self.receive('SMhidden', self.external, ExternalUserId=self.external)
        self.assertFalse(hidden.partner)
        self.receive('SMsigned', ExternalUserId=self.external)
        other = self.receive('SMother', self.external, sender=self.alternate, ExternalUserId=self.external)
        self.assertFalse(other.res_id)
        self.assertFalse(other.partner)
        self.assertFalse(self.receive('SMunsigned', self.external, trusted=False).res_id)

    def test_conflicting_addresses_do_not_mix_threads(self):
        self.outgoing(self.customer, self.partner)
        self.receive('SMfirst', ExternalUserId=self.external)
        mismatch = self.receive('SMmismatch', 'BR.Unknown', ExternalUserId=self.external)
        second = self.receive('SMsecond', '+12025550187', ExternalUserId=self.external)
        self.outgoing(self.external, self.env['res.partner'].create({'name': 'Unrelated'}))
        ambiguous = self.receive('SMambiguous', self.external, ExternalUserId=self.external)
        for msg in (mismatch, second, ambiguous):
            self.assertTrue(msg.twilio_unmatched)
            self.assertFalse(msg.res_id)
            self.assertFalse(self.env['mail.message'].search_count([('connect_message', '=', msg.id)]))
            with self.assertRaises(AccessError):
                msg.with_user(self.user).action_twilio_reply()

    def test_contact_request_is_reviewed_and_cannot_grant_voice(self):
        domain = [('account_sid', '=', self.account)]
        existing = self.permissions.search(domain)
        msg = self.receive('SMopaque', self.external, Body='VOICE_CALL_REQUEST', ButtonPayload='ACCEPTED')
        self.assertEqual(self.permissions.search(domain), existing)
        ctx = msg.with_user(self.user).action_twilio_request_contact()['context']
        self.assertIn('phone number', ctx['default_body'])
        self.assertNotIn('default_content_template_id', ctx)
        form = Form(self.env['connect.whatsapp_composer'].with_user(self.user).with_context(**ctx))
        self.assertEqual(form.body, ctx['default_body'])
        self.assertEqual(form.phone, self.external)
        self.contact.sid = 'HXcontact'
        ctx = msg.with_user(self.user).action_twilio_request_contact()['context']
        self.assertEqual(ctx['default_content_template_id'], self.contact.id)
        self.client.messages.create.assert_not_called()
        wizard = self.env['connect.whatsapp_composer'].with_user(self.user).with_context(**ctx).create({})
        self.assertFalse(wizard.twilio_can_schedule)
        wizard.action_send_whatsapp()
        payload = self.client.messages.create.call_args.kwargs
        self.assertEqual(payload['content_sid'], self.contact.sid)
        self.assertEqual(payload['to'], 'whatsapp:' + self.external)
        self.assertEqual(payload['from_'], 'whatsapp:' + self.sender.number)
        self.assertNotIn('body', payload)
        with self.assertRaises(ValidationError):
            msg.action_twilio_request_permission()
        self.assertFalse(msg.twilio_call_permission)

    def test_composer_sends_and_records_named_variables(self):
        template = self.env['connect.message_content_template'].with_context(skip_twilio_create=True).create({
            'friendly_name': 'pickup', 'language': self.voice.language.id, 'content_type': 'twilio/text',
            'body': 'Hello {{name}}, order {{1}}', 'sid': 'HXpickup', 'status': 'approved'})
        composer = self.env['connect.whatsapp_composer'].with_user(self.user)
        form = Form(composer)
        form.phone = self.customer
        form.content_template_id = template
        self.assertEqual(json.loads(form.content_variables), {'name': '', '1': ''})
        form.content_variables = '[]'
        self.assertEqual(form.body, template.body)
        form.content_variables = '{"name": "Max", "1": "A7"}'
        self.assertEqual(form.body, 'Hello Max, order A7')
        form.save().action_send_whatsapp()
        # Cleared values fall back to the template defaults on both sides.
        template.with_context(skip_check=True).variables = '{"name": "Guest", "1": "B2"}'
        composer.create({'phone': self.customer, 'whatsapp_sender_id': self.alternate.id,
                         'content_template_id': template.id, 'content_variables': False}).action_send_whatsapp()
        sent = [json.loads(call.kwargs['content_variables']) for call in self.client.messages.create.call_args_list]
        self.assertEqual(sent, [{'name': 'Max', '1': 'A7'}, {'name': 'Guest', '1': 'B2'}])
        messages = self.messages.search([('twilio_content_sid', '=', template.sid)], order='id')
        self.assertEqual(messages.mapped('body'), ['Hello Max, order A7', 'Hello Guest, order B2'])

    def test_contact_window_and_template_guards(self):
        self.contact.sid = 'HXcontact'
        self.voice.sid = 'HXvoice'
        msg = self.receive('SMhidden', self.parent, ParentExternalUserId=self.parent)
        self.receive('SMvisible')
        otp = self.env['connect.message_content_template'].with_context(skip_twilio_create=True).create({
            'friendly_name': 'one_time', 'language': self.voice.language.id,
            'content_type': 'whatsapp/authentication', 'sid': 'HXotp', 'status': 'approved'})
        for recipient, template in [(self.parent, self.voice), (self.customer, self.contact), (self.parent, otp),
                                    ('US.A-123', self.contact), ('+0123456789', self.voice)]:
            with self.assertRaises(ValidationError):
                self.sender.send_whatsapp(recipient, 'Preview', content_sid=template.sid)
        with self.assertRaises(ValidationError):
            self.sender.send_whatsapp(self.parent, 'Preview', content_sid=self.contact.sid,
                                      send_at=fields.Datetime.now() + timedelta(days=1))
        msg.twilio_received_at = fields.Datetime.now() - timedelta(hours=24)
        with self.assertRaises(ValidationError):
            self.sender.send_whatsapp(self.parent, 'Preview', content_sid=self.contact.sid)
        self.client.messages.create.assert_not_called()

    def test_single_cta_and_no_automatic_submission(self):
        templates = self.env['connect.message_content_template']
        for actions in ('[{"type":"VOICE_CALL_REQUEST"}]',
                        '[{"type":"REQUEST_CONTACT_INFO"}, {"type":"URL"}]'):
            with self.assertRaises(ValidationError), self.env.cr.savepoint():
                templates.create({'friendly_name': 'invalid', 'language': self.voice.language.id,
                    'content_type': 'twilio/call-to-action', 'body': 'Request', 'actions': actions})
        with patch.object(type(templates), 'create_in_twilio') as create, \
                patch.object(type(templates), '_twilio_submit_for_approval') as approve:
            draft = templates.create({'friendly_name': 'standalone', 'language': self.voice.language.id,
                'content_type': 'twilio/call-to-action', 'body': 'Request', 'actions': self.contact.actions})
            create.assert_not_called()
            draft.action_approve()
            create.assert_called_once()
            approve.assert_not_called()

    def test_old_and_deleted_cards_do_not_offer_sending_or_voice(self):
        msg = self.receive('SMold', Body='VOICE_CALL_REQUEST', ButtonPayload='ACCEPTED')
        card = msg.with_user(self.user)
        self.assertTrue(card.twilio_current_account and card.twilio_can_reply)
        msg.twilio_deleted = True
        self.assertFalse(card.twilio_can_reply)
        with self.assertRaises(ValidationError):
            card.action_twilio_reply()
        msg.twilio_deleted = False
        self.settings.set_param('account_sid', 'AC' + '2' * 32)
        self.assertFalse(card.twilio_can_reply or card.twilio_current_account)
        with self.assertRaises(ValidationError):
            card.action_twilio_whatsapp_call()
        self.client.calls.create.assert_not_called()

    def test_voice_card_uses_original_business_and_rechecks_consent(self):
        self.voice.sid = 'HXvoice'
        card = self.receive('SMready').with_user(self.user)
        ctx = card.action_twilio_request_permission()['context']
        self.assertEqual(ctx['default_content_template_id'], self.voice.id)
        self.assertEqual(ctx['default_whatsapp_sender_id'], self.sender.id)
        with self.assertRaises(ValidationError):
            card.action_twilio_whatsapp_call()
        self.client.calls.create.assert_not_called()
        self.receive('SMaccepted', Body='VOICE_CALL_REQUEST', ButtonPayload='ACCEPTED')
        card.action_twilio_whatsapp_call()
        payload = self.client.calls.create.call_args.kwargs
        dial = ElementTree.fromstring(payload['twiml']).find('Dial')
        self.assertEqual(dial.attrib['callerId'], 'whatsapp:' + self.sender.number)
        self.assertEqual(dial.find('WhatsApp').text, self.customer)
        self.assertFalse(str(payload['from_']).startswith('whatsapp:'))
        self.receive('SMdeny', Body='VOICE_CALL_REQUEST', ButtonPayload='REJECTED')
        with self.assertRaises(ValidationError):
            card.action_twilio_whatsapp_call()
        self.client.calls.create.assert_called_once()
        with patch.object(type(self.settings), '_get_originate_provider', return_value='other'), \
                patch.object(type(self.settings), 'originate_call') as call, self.assertRaises(ValidationError):
            card.action_twilio_whatsapp_call()
        call.assert_not_called()

    def test_browser_preflight_and_domain_check_the_same_sender(self):
        browser = self.domain.with_user(self.user)
        with self.assertRaises(ValidationError):
            browser.prepare_whatsapp_call(self.customer)
        self.receive('SMgrant', sender=self.alternate, Body='VOICE_CALL_REQUEST', ButtonPayload='ACCEPTED')
        params = browser.prepare_whatsapp_call(self.customer)
        caller = 'client:' + self.operator.get_client_identity()
        request = dict(params, Caller=caller, From=caller, AccountSid=self.account)
        self.assertEqual(params['To'], 'whatsapp:' + self.customer)
        domain = self.domain.with_user(self.webhook)
        with patch.object(type(self.env['connect.call']), 'on_call_status'):
            response = domain.route_call(request)
            dial = ElementTree.fromstring(response).find('Dial')
            self.assertEqual(dial.attrib['callerId'], 'whatsapp:' + self.alternate.number)
            self.assertEqual(dial.find('WhatsApp').text, self.customer)
            for updates in ({'AccountSid': 'ACother'}, {'Caller': '+12025550179'}, {'From': 'client:other'},
                            {'Caller': caller + '.other', 'From': caller + '.other'},
                            {'From': 'sip:' + self.operator.uri, 'Caller': 'sip:' + self.operator.uri},
                            {'ConnectWaSender': self.sender.number}, {'To': 'whatsapp:' + self.external},
                            {'forward_to': '+12025550188'}):
                self.assertNotIn('<Dial', domain.route_call(dict(request, **updates)))
            self.settings.set_param('twilio_browser_whatsapp', False)
            self.assertNotIn('<Dial', domain.route_call(request))
            with self.assertRaises(ValidationError):
                browser.prepare_whatsapp_call(self.customer)
            self.settings.set_param('twilio_browser_whatsapp', True)
            self.receive('SMreject', sender=self.alternate, Body='VOICE_CALL_REQUEST', ButtonPayload='REJECTED')
            self.assertNotIn('<Dial', domain.route_call(request))

    def test_incoming_does_not_enter_pstn_conference(self):
        self.settings.set_param('twilio_conferences', True)
        number = self.env['connect.twilio.number'].create({
            'phone_number': self.sender.number, 'destination': 'user', 'user': self.operator.id,
            'twilio_conference': True})
        with patch.object(type(self.operator), 'render', return_value='direct') as direct, \
                patch.object(type(self.env['connect.twilio.conference']), '_incoming') as conference:
            self.assertEqual(number.render({'Caller': 'whatsapp:' + self.customer}), 'direct')
            conference.assert_not_called()
            direct.assert_called_once()
