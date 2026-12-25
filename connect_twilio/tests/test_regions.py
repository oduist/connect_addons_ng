"""Regional SMS must never switch hosts or send a second time on another account."""

from odoo.addons.connect import compat
from unittest.mock import patch
from urllib.parse import urlsplit
from uuid import uuid4

from odoo.exceptions import UserError, ValidationError
from odoo.tests import tagged

from ..models.twilio_api import TwilioTransport, messaging_client
from .service_http import ACCOUNT, PHONE, SERVICE, ServiceSendHTTP
from .test_catalog import CatalogHTTP
from .test_messaging_service import ServiceCommon

KEY = 'SK' + 'a' * 32
IE_NUMBER = '+35315550123'
CUSTOMER = '+447700900126'
IE_API = 'api.dublin.ie1.twilio.com'
IE_SERVICES = 'messaging.dublin.ie1.twilio.com'


class RegionalHTTP(ServiceSendHTTP):
    def __init__(self):
        super().__init__()
        self.hosts = []
        self.credentials = []
        self.phone['phone_number'] = IE_NUMBER
        self.members['PhoneNumbers']['phone_number'] = IE_NUMBER

    def __call__(self, method, url, **kwargs):
        self.hosts.append(urlsplit(url).hostname)
        self.credentials.append(kwargs.get('auth') == (KEY, 'regional'))
        return super().__call__(method, url, **kwargs)


@tagged('at_install', '-post_install')
class TestMessagingRegions(ServiceCommon):
    http = RegionalHTTP

    def setUp(self):
        super().setUp()
        self.startPatcher(patch.object(type(self.settings), '_get_message_provider', return_value='twilio'))
        self.settings.write({'twilio_region': 'ie1', 'twilio_edge': 'ashburn', 'twilio_api_key': KEY,
                             'twilio_api_secret': 'regional', 'twilio_catalog_scope': 'all'})
        self.settings.twilio_service_lookup = SERVICE
        self.messages = self.env['connect.message'].with_user(self.operator)

    def send(self, sender=IE_NUMBER, recipient=CUSTOMER, **kw):
        return self.messages._twilio_send(recipient, sender, 'Ready for collection.', None, None, **kw)

    def test_pool_and_status_use_only_the_regional_hosts_and_key(self):
        self.settings.action_twilio_service_inventory()
        service = self.link(pool=True)
        self.assertEqual(service.region, 'ie1')
        self.assertEqual(set(service.sender_ids.mapped('kind')), {'phone', 'short', 'alpha'})
        self.settings.write({'twilio_sms_service_id': service.id, 'twilio_sms_policy': 'pool'})
        msg = self.send(sender=False)
        self.assertEqual((msg.twilio_message_region, msg.twilio_service_name), ('ie1', 'Customer care'))
        body = self.api.changes[0][2]
        self.assertNotIn('From', body)
        self.assertEqual(body['MessagingServiceSid'], SERVICE)
        self.api.sent[msg.message_sid].update({'from': IE_NUMBER, 'status': 'sent'})
        msg.action_twilio_refresh()
        self.assertEqual(msg.twilio_actual_sender, IE_NUMBER)
        self.assertEqual(set(self.api.hosts), {IE_API, IE_SERVICES})
        self.assertTrue(all(self.api.credentials))
        self.assertEqual(len(self.api.changes), 1)
        self.assertEqual(self.settings.get_client().username, ACCOUNT)

    def test_options_and_unsupported_members(self):
        service = self.link(pool=True)
        self.change('options', sticky_sender=False, smart_encoding=True, area_code_geomatch=False)
        self.assertEqual(set(self.api.changes[-1][2]), {'StickySender'})
        for kind in ('channel', 'destination'):
            service.pool_filter = kind
            with self.assertRaises(ValidationError):
                service.action_read_pool()
        service.operation = 'delete'
        with self.assertRaises(UserError):
            service.action_review_service()
        self.assertEqual(len(self.api.changes), 1)
        self.assertEqual(set(self.api.hosts), {IE_SERVICES})

    def test_unavailable_sender_pool_stops_before_send(self):
        self.api.members['PhoneNumbers']['phone_number'] = PHONE
        service = self.link(pool=True)
        self.settings.write({'twilio_sms_service_id': service.id, 'twilio_sms_policy': 'pool'})
        with self.assertRaisesRegex(ValidationError, 'IE1'):
            self.send()
        self.assertFalse(self.api.changes)

    def test_immediate_text_and_valid_senders(self):
        for sender in (IE_NUMBER, 'Connect', '44220'):
            msg = self.send(sender=sender)
            self.assertEqual(msg.twilio_message_region, 'ie1')
            self.assertEqual(self.api.changes[-1][2]['From'], sender)
        self.assertEqual(self.api.hosts, [IE_API] * 3)
        self.assertTrue(all(self.api.credentials))

    def test_unavailable_channels_never_reach_the_transport(self):
        for opts in ({'recipient': PHONE}, {'sender': PHONE}, {'sender': PHONE[1:]},
                     {'sender': 'whatsapp:' + IE_NUMBER}, {'recipient': '12025550144'},
                     {'whatsapp': True}, {'rcs': True}, {'composer_id': 1},
                     {'content_sid': 'HX' + 'a' * 32}, {'send_at': True}, {'shorten': True}):
            with self.subTest(options=tuple(opts)), self.assertRaisesRegex(ValidationError, 'IE1'):
                self.send(**opts)
        with self.assertRaises(ValidationError):
            messaging_client(self.settings)
        self.assertFalse(self.api.calls)

    def test_no_fallback_to_account_token_when_regional_key_is_missing(self):
        self.settings.twilio_api_secret = False
        for action in (self.send, self.link, self.settings.action_twilio_service_inventory):
            with self.assertRaisesRegex(ValidationError, 'IE1'):
                action()
        self.assertFalse(self.api.calls)

    def test_no_new_requests_after_switch_and_original_signed_status_still_matters(self):
        msg = self.send()
        self.settings.write({'twilio_region': 'us1', 'twilio_edge': 'ashburn'})
        self.env['connect.twilio.message.event'].sudo()._ingest(
            dict(AccountSid=ACCOUNT, MessageSid=msg.message_sid, MessageStatus='undelivered',
                 From=IE_NUMBER, To=CUSTOMER), verified=True)
        compat.invalidate_recordset(msg)
        self.assertEqual(msg.status, 'undelivered')
        self.assertFalse(msg.twilio_can_access)
        self.assertTrue(msg._twilio_can_read_files())
        with self.assertRaisesRegex(ValidationError, 'region'):
            msg.action_twilio_refresh()
        with self.assertRaisesRegex(ValidationError, 'region'):
            msg.action_retry()
        self.assertEqual(self.api.hosts, [IE_API])

    def test_legacy_record_only_adopts_region_after_checked_fetch(self):
        msg = self.send()
        msg.sudo().write({'twilio_message_region': False, 'status': 'failed'})
        with self.assertRaisesRegex(ValidationError, 'Refresh'):
            msg.action_retry()
        row = self.api.sent[msg.message_sid]
        row.update({'status': 'failed', 'to': IE_NUMBER})
        with self.assertRaisesRegex(UserError, 'addresses'):
            msg.action_twilio_refresh()
        self.assertFalse(msg.twilio_message_region)
        row['to'] = CUSTOMER
        msg.action_twilio_refresh()
        self.assertEqual(msg.twilio_message_region, 'ie1')
        self.assertEqual(len(self.api.changes), 1)

    def test_unsupported_inbound_is_admin_only_and_creates_no_permissions(self):
        data = dict(AccountSid=ACCOUNT, MessageSid='SM' + uuid4().hex, SmsStatus='received',
                    From='whatsapp:' + CUSTOMER, To='whatsapp:' + IE_NUMBER, Body='Yes',
                    CallPermission='accepted', ExternalUserId='GB.Regional')
        ledger = self.messages.sudo()
        for _ in range(2):
            ledger._receive_twilio(data, verified=True)
        domain = [('message_sid', '=', data['MessageSid'])]
        msg = ledger.search(domain)
        self.assertEqual(len(msg), 1)
        self.assertTrue(msg.twilio_unmatched)
        self.assertFalse(msg.twilio_message_region or msg.twilio_verified_arrival or msg.res_id)
        self.assertFalse(self.messages.search(domain))
        self.assertFalse(self.api.calls)

    def test_ie_does_not_inherit_the_us_conversation(self):
        self.settings.twilio_region = 'us1'
        old = self.send()
        self.settings.twilio_region = 'ie1'
        sid = 'SM' + uuid4().hex
        ledger = self.messages.sudo()
        ledger._receive_twilio(dict(AccountSid=ACCOUNT, MessageSid=sid, SmsStatus='received',
                                    From=CUSTOMER, To=IE_NUMBER, OriginalRepliedMessageSid=old.message_sid,
                                    Body='Thank you'), verified=True)
        msg = ledger.search([('message_sid', '=', sid)])
        self.assertEqual(msg.twilio_message_region, 'ie1')
        self.assertFalse(msg.parent_message)

    def test_preview_and_catalog_skip_unavailable_apis(self):
        for selected, count in (('ie1', 4), ('au1', 3)):
            self.settings.twilio_region = selected
            backend = CatalogHTTP()
            with patch.object(TwilioTransport, 'request', side_effect=backend):
                result = self.settings.action_twilio_preview()['params']
                self.assertEqual(result['type'], 'success', result['message'])
                self.assertEqual(len(backend.calls), count)
                self.assertIn('skipped in ' + selected.upper(), result['message'])
                self.settings.action_twilio_review_catalog()
                self.assertIn('Skipped in ' + selected.upper(), self.settings.twilio_catalog_preview)
                self.assertTrue(all(path.endswith('/IncomingPhoneNumbers.json')
                                    for _, path, _, _ in backend.calls[count:]))
                self.assertFalse(backend.changes)

    def test_au1_disables_messaging(self):
        self.settings.write({'twilio_region': 'au1', 'twilio_edge': 'sydney'})
        self.settings.twilio_search_to = CUSTOMER
        for action in (self.send, self.settings.action_twilio_search_messages,
                       self.settings.action_twilio_service_inventory):
            with self.assertRaisesRegex(ValidationError, 'AU1'):
                action()
        self.assertFalse(self.api.calls)

    def test_phone_shortcuts_are_scoped_to_each_provider_and_region(self):
        panel = self.settings.with_user(self.operator)
        base = type(self.settings)
        with patch.object(base, '_get_originate_provider', return_value='twilio'), \
                patch.object(base, 'originate_call') as originate:
            self.assertEqual(panel._twilio_shortcuts(), {'sms': True, 'sms_reply': True, 'rich_messages': False,
                                                        'whatsapp_call': False})
            with self.assertRaises(ValidationError):
                panel.originate_twilio_whatsapp(CUSTOMER)
            self.settings.twilio_region = 'us1'
            self.assertTrue(all(panel._twilio_shortcuts().values()))
            with patch.object(base, '_get_originate_provider', return_value='other'):
                with self.assertRaises(ValidationError):
                    panel.originate_twilio_whatsapp(CUSTOMER)
                self.assertFalse(panel._twilio_shortcuts()['whatsapp_call'])
            originate.assert_not_called()
            panel.originate_twilio_whatsapp(CUSTOMER)
            originate.assert_called_once_with(CUSTOMER, res_model=None, res_id=None, whatsapp_call=True)
            self.settings.twilio_region = 'au1'
            self.assertFalse(any(panel._twilio_shortcuts().values()))
            with patch.object(base, '_get_message_provider', return_value='other'):
                self.assertTrue(panel._twilio_shortcuts()['sms'])
        self.assertFalse(self.api.calls)

    def test_sms_draft_is_bound_to_the_initial_region_and_service(self):
        composer = self.env['sms.composer'].with_user(self.operator)
        draft = composer.create({'composition_mode': 'numbers', 'numbers': CUSTOMER, 'body': 'Checking'})
        self.assertTrue(draft.twilio_sms_expected)
        self.settings.twilio_region = 'us1'
        with self.assertRaisesRegex(ValidationError, 'SMS route changed'):
            draft._action_send_sms()
        self.assertFalse(self.api.calls)
        self.settings.twilio_region = 'ie1'
        self.settings.twilio_service_lookup = SERVICE
        service = self.link(pool=True)
        self.settings.write({'twilio_sms_service_id': service.id, 'twilio_sms_policy': 'pool'})
        with self.assertRaisesRegex(ValidationError, 'SMS route changed'):
            draft._action_send_sms()
        self.assertFalse(self.api.changes)

    def test_chatter_uses_the_customer_and_keeps_pool_selection_automatic(self):
        service = self.link(pool=True)
        self.settings.write({'twilio_sms_service_id': service.id, 'twilio_sms_policy': 'pool'})
        partner = self.env['res.partner'].create({'name': 'Regional SMS example', 'phone': CUSTOMER})
        ledger = self.env['connect.message']
        outgoing = ledger._twilio_send(CUSTOMER, False, 'Ready for collection.', partner._name, partner.id)
        self.api.sent[outgoing.message_sid].update({'from': IE_NUMBER, 'status': 'sent'})
        outgoing.action_twilio_refresh()
        sid = 'SM' + uuid4().hex
        ledger._receive_twilio(dict(AccountSid=ACCOUNT, MessageSid=sid, SmsStatus='received',
                                    MessagingServiceSid=SERVICE, From=CUSTOMER, To=IE_NUMBER, Body='Thanks'),
                               verified=True)
        incoming = ledger.search([('message_sid', '=', sid)])
        self.assertEqual(incoming.res_id, partner.id)
        mail = self.env['mail.message']
        for msg in (outgoing, incoming):
            note = mail.search([('connect_message', '=', msg.id)])
            self.assertEqual(len(note), 1)
            self.assertEqual(mail.get_message_numbers(note.id), {'from_number': CUSTOMER, 'to_number': False})
            action = ledger.action_twilio_chatter_reply(note.id)
            ctx = action['context']
            self.assertEqual(action['res_model'], 'sms.composer')
            self.assertEqual(ctx['default_res_id'], partner.id)
            self.assertEqual(ctx['default_recipient_single_number_itf'], CUSTOMER)
            self.assertFalse(ctx['default_outgoing_callerid'])
            self.assertTrue(ctx['default_twilio_sms_expected'])
        self.settings.twilio_region = 'us1'
        with self.assertRaisesRegex(ValidationError, 'region'):
            mail.get_message_numbers(note.id)
        self.assertEqual(len(self.api.changes), 1)
