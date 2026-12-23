"""Location details stay on the protected WhatsApp receipt, including on failure."""

from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

from odoo.addons.connect.system_parameters import set_system_param
from odoo import fields
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import new_test_user, tagged

from ..models.twilio_api import TwilioTransport
from .common import TwilioTestCommon, fixture_number, response


POINT = {'latitude': '37.787890', 'longitude': '-122.391664', 'label': 'East entrance'}


def key():
    return 'SM' + uuid4().hex


@tagged('at_install', '-post_install')
class TestWhatsAppLocation(TwilioTestCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.settings = cls.env['connect.settings'].sudo()
        cls.account = 'AC' + uuid4().hex
        for field, value in {'account_sid': cls.account, 'auth_token': 'fixture', 'twilio_verify_requests': True,
                             'twilio_wa_locations': True}.items():
            cls.settings.set_param(field, value)
        set_system_param(cls.env, 'connect.api_url', 'https://messages.example.org/')
        cls.settings.invalidate_model(['api_url'])
        cls.messages = cls.env['connect.message']
        cls.user = new_test_user(cls.env, login='wa_point', groups='base.group_user,connect.group_user')
        cls.sender = cls.env['connect.whatsapp_sender'].create({'number': fixture_number(75), 'status': 'ONLINE'})
        cls.customer = fixture_number(76)
        cls.partner = cls.env['res.partner'].create({'name': 'Customer', 'phone': cls.customer})
        cls.source = 'whatsapp:' + cls.customer
        cls.target = 'whatsapp:' + cls.sender.number

    def setUp(self):
        super().setUp()
        self.api = self.startPatcher(patch.object(TwilioTransport, 'request'))
        self.api.return_value = response(dict(sid=key(), account_sid=self.account, status='queued',
                                             to=self.source, **{'from': self.target}), 201)
        self.startPatcher(patch.object(type(self.settings), '_get_message_provider', return_value='twilio'))

    def _receive(self, trusted=True, sid=None, **extra):
        data = dict(AccountSid=self.account, MessageSid=sid or key(), MessageStatus='received',
                    From=self.source, To=self.target, Body='Private name',
                    Latitude=POINT['latitude'], Longitude=POINT['longitude'], Label='Meeting point',
                    Address=POINT['label'])
        data.update(extra)
        self.messages._receive_twilio(data, verified=trusted)
        return self.messages.search([('message_sid', '=', data['MessageSid'])])

    def _send(self, **kw):
        options = dict(whatsapp=True, twilio_location=POINT, outgoing_callerid=self.sender.number,
                       res_id=self.partner.id, res_model='res.partner')
        return self.messages.send(self.customer, 'Visitor entrance', **dict(options, **kw))

    def test_receive_and_suppress_duplicates_in_chatter(self):
        self.messages.create({
            'sender_user': self.env.uid, 'message_type': 'WhatsApp', 'account_sid': self.account,
            'message_sid': key(), 'status': 'sent', 'from_number': self.sender.number, 'to_number': self.customer,
            'res_model': self.partner._name, 'res_id': self.partner.id, 'partner': self.partner.id,
            'twilio_company_id': self.env.company.id})
        msg = self._receive()
        self.assertEqual(self._receive(sid=msg.message_sid, Label='Duplicate'), msg)
        self.assertEqual(msg.res_id, self.partner.id)
        self.assertEqual(msg.twilio_coordinates, '37.78789, -122.391664')
        self.assertEqual(msg.twilio_place_name, 'Meeting point')
        self.assertEqual(msg.twilio_place_label, 'East entrance')
        self.assertEqual(msg.body, 'WhatsApp location')
        posts = self.env['mail.message'].search([('connect_message', '=', msg.id)])
        self.assertEqual(len(posts), 1)
        for hidden in ['37.78789', '-122.391664', 'Private name', 'Meeting point', 'East entrance']:
            self.assertNotIn(hidden, posts.body)
        self.api.assert_not_called()

    def test_location_per_document_and_user(self):
        msg = self._receive()
        self.assertTrue(msg.with_user(self.user).twilio_coordinates)
        with self.assertRaises(AccessError):
            msg.with_user(self.user).read(['twilio_location_data'])
        protected = self.settings.search([], limit=1)
        msg.write({'res_model': protected._name, 'res_id': protected.id})
        self.assertFalse(msg.with_user(self.user).twilio_coordinates)
        self.assertFalse(msg.with_user(self.user).twilio_place_label)
        self.assertTrue(msg.twilio_coordinates)
        other = self.env['res.company'].create({'name': key()})
        self.assertFalse(self.settings.with_company(other).get_param('twilio_wa_locations'))
        with self.assertRaises(AccessError):
            msg.with_user(self.user).write({'twilio_has_location': False})

    def test_ignore_untrusted_disabled_ambiguous_malformed_or_wrong_channel(self):
        for msg in (self._receive(False), self._receive(Latitude='91'), self._receive(Longitude='-181'),
                    self._receive(OriginalRepliedMessageSid=key()), self._receive(Latitude=''),
                    self._receive(To='whatsapp:' + fixture_number(79)),
                    self._receive(MessagingServiceSid='MG' + uuid4().hex)):
            self.assertTrue(msg.twilio_has_location)
            self.assertFalse(msg.twilio_location_data)
            self.assertFalse(msg.twilio_coordinates)
            self.assertEqual(msg.body, 'WhatsApp location')
        sms = self._receive(From=self.customer, To=self.sender.number, Body='Hi')
        self.assertFalse(sms.twilio_has_location)
        self.settings.set_param('twilio_wa_locations', False)
        self.assertFalse(self._receive().twilio_location_data)
        with self.assertRaises(ValidationError):
            self._send()
        self.api.assert_not_called()

    def test_incoming_multiline_address_and_missing_labels(self):
        point = self._receive(Label='', Body='', Address='Entry 1\r\nThe Crossroads', Latitude='0', Longitude='180')
        self.assertEqual(point.twilio_place_label, 'Entry 1 The Crossroads')
        self.assertFalse(point.twilio_place_name)
        self.assertEqual(point.twilio_coordinates, '0, 180')

    def test_session_location_through_sdk(self):
        self._receive()
        msg = self._send()
        self.api.assert_called_once()
        self.assertEqual(self.api.call_args.args[0], 'POST')
        sent = self.api.call_args.kwargs['data']
        self.assertEqual(sent['Body'], 'Visitor entrance')
        self.assertEqual(sent['PersistentAction'], ['geo:37.78789,-122.391664|East entrance'])
        self.assertEqual((sent['To'], sent['From']), (self.source, self.target))
        self.assertFalse({'MediaUrl', 'ContentSid', 'ShortenUrls', 'SendAt'}.intersection(sent))
        self.assertTrue(msg.twilio_has_location)
        self.assertEqual(msg.twilio_place_name, 'Visitor entrance')
        self.assertEqual(msg.twilio_coordinates, '37.78789, -122.391664')
        self.assertEqual(msg.body, 'WhatsApp location')
        msg.status = 'failed'
        with self.assertRaises(ValidationError):
            msg.action_retry()
        self.api.assert_called_once()

    def test_explicit_composer_supports_zero_and_no_label(self):
        self._receive()
        wizard = self.env['connect.whatsapp_composer'].create({
            'whatsapp_sender_id': self.sender.id, 'phone': self.customer, 'twilio_send_location': True,
            'twilio_place_name': 'Centre', 'twilio_latitude': '0.00', 'twilio_longitude': '-0',
            'body': 'Unsent text draft', 'res_model': 'res.partner', 'res_id': self.partner.id})
        self.assertTrue(wizard.twilio_can_locate)
        wizard.action_send_whatsapp()
        self.api.assert_called_once()
        sent = self.api.call_args.kwargs['data']
        self.assertEqual(sent['Body'], 'Centre')
        self.assertEqual(sent['PersistentAction'], ['geo:0,0'])

    def test_no_send_without_active_verified_window(self):
        for setup in ('absent', 'unverified', 'expired', 'another company'):
            if setup == 'unverified':
                self._receive(False)
            if setup == 'expired':
                self._receive().twilio_received_at = fields.Datetime.now() - timedelta(hours=25)
            if setup == 'another company':
                self._receive().twilio_company_id = self.env['res.company'].create({'name': key()})
            with self.assertRaises(ValidationError, msg=setup):
                self._send()
        self.api.assert_not_called()

    def test_reject_incompatible_options_and_invalid_points(self):
        self._receive()
        for bad in [{'latitude': 'NaN'}, {'latitude': True}, {'longitude': '10|name'}, {'latitude': '-90.01'},
                    {'longitude': '180.1'}, {'latitude': '5e-2'}, {'label': 'line\nbreak'}, {'label': 'a|b'},
                    {'unknown': 'unexpected'}]:
            with self.assertRaises(ValidationError):
                self._send(twilio_location=dict(POINT, **bad))
        for bad in [{'twilio_location': {}}, {'twilio_location': False}, {'twilio_location': ['invalid']},
                    {'content_sid': 'HX' + uuid4().hex}, {'twilio_shorten_urls': True}, {'twilio_composer_id': 9},
                    {'twilio_send_at': fields.Datetime.now()}, {'whatsapp': False}, {'twilio_rcs': True}]:
            with self.assertRaises(ValidationError):
                self._send(**bad)
        self.api.assert_not_called()

    def test_lost_acknowledgement_cannot_be_matched_by_name_or_replayed(self):
        self._receive()
        self.api.side_effect = TimeoutError('no acknowledgement')
        msg = self._send()
        self.assertEqual(msg.status, 'unconfirmed')
        self.assertFalse(msg.twilio_can_match)
        with self.assertRaises(ValidationError):
            msg.action_twilio_match_send()
        self.api.assert_called_once()
