import base64
from datetime import timedelta
import time
from unittest.mock import patch
from urllib.parse import urlencode
from uuid import uuid4
from xml.etree import ElementTree

from odoo import fields
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import HttpCase, tagged

from ..models.utils import format_telnyx_debug_payload
from ..models.voice_check import pilot_report, voice_result
from .common import TelnyxTestCommon


@tagged('post_install', '-at_install')
class TestTelnyxVoiceCheck(TelnyxTestCommon, HttpCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        from nacl.signing import SigningKey
        cls.signing_key = SigningKey.generate()
        cls.settings = cls.env['connect.settings'].sudo().search([], limit=1)
        cls.settings.write({'telnyx_verify_requests': True, 'telnyx_public_key': base64.b64encode(
            bytes(cls.signing_key.verify_key)).decode()})
        cls.source = '+12025550144'
        cls.dest = '+12025550186'
        cid = cls.env['connect.telnyx.outgoing_callerid'].create({
            'number': cls.source, 'friendly_name': 'Test outgoing number'})
        cls.actor = cls._create_web_phone_user(
            'voice-check-user', telnyx_outgoing_callerid=cid.id,
            telnyx_voice_mode='pilot', telnyx_voice_number=cls.dest, telnyx_voice_language='ro',
            telnyx_voice_expected='human')
        cls.peer = cls._create_web_phone_user('voice-check-peer')
        for person in (cls.actor, cls.peer):
            cls._grant_group(person.user, 'connect.group_user')
        cls.service = cls.env['connect.user'].with_user(cls.actor.user)
        cls.legs = cls.env['connect.channel'].sudo()
        cls.web = cls.legs.with_user(cls.actor.user)
        cls.path = '/telnyx/webhook/voice-check'

    def setUp(self):
        super().setUp()
        self.api = self.startPatcher(patch.object(type(self.settings), '_telnyx_api_request',
                                                  side_effect=AssertionError('unexpected API')))
        self.key = {'provider': 'telnyx', 'rtc_id': str(uuid4())}
        self.parent = 'v3:voice-check-user'
        self.child = 'v3:voice-check-destination'
        self.result = {'CallSid': self.child, 'ParentCallSid': self.parent, 'To': self.dest,
                       'DeepfakeResult': 'fake', 'DeepfakeScore': '0.97', 'DeepfakeConsistency': '89.5'}

    def _post(self, path, data, signed=True):
        body = urlencode(data).encode()
        headers = {'Content-Type': 'application/x-www-form-urlencoded'}
        if signed:
            when = str(int(time.time()))
            signature = self.signing_key.sign(when.encode() + b'|' + body).signature
            headers.update({'telnyx-timestamp': when,
                            'telnyx-signature-ed25519': base64.b64encode(signature).decode()})
        res = self.url_open(path, data=body, headers=headers)
        self.assertEqual(res.status_code, 200)
        self.env.cache.invalidate()
        return res.text

    def _dial(self, ticket=None, **kw):
        params = {
            'CallSid': self.parent, 'CallStatus': 'in-progress', 'Direction': 'inbound',
            'Caller': self.actor._telnyx_credential_uri(self.actor.telnyx_client_username),
            'To': 'sip:%s@%s' % (self.dest, self.domain.domain_name),
            'SipHeader_X-RTC-CALLID': self.key['rtc_id'],
        }
        if ticket:
            params['SipHeader_X-Connect-Voice'] = ticket
        params.update(kw)
        xml = self._post('/telnyx/webhook/domain', params)
        self.assertNotIn(ticket or 'SipHeader_X-Connect-Voice', xml)
        noun = ElementTree.fromstring(xml).find('./Dial/Number')
        self.assertIsNotNone(noun, xml)
        self.assertEqual(noun.get('statusCallbackEvent'), 'initiated answered completed')
        return noun

    def _connect(self):
        ticket = self.service.telnyx_request_voice_check(self.dest, True)
        noun = self._dial(ticket)
        self.assertEqual(noun.get('deepfakeDetection'), 'Enable')
        self.assertEqual(noun.get('deepfakeDetectionCallbackUrl'), 'https://odoo.example.test' + self.path)
        self._post('/telnyx/webhook/callstatus', {'CallSid': self.child, 'CallStatus': 'in-progress',
                   'Direction': 'outbound-dial', 'ParentCallSid': self.parent, 'To': self.dest, 'From': self.source})
        self.assertEqual(self.web.get_softphone_recording_state(self.key).get('voice'), 'pending')
        return self.legs.search([('sid', '=', self.parent)]), ticket

    def test_signed_result_only_live_browser_and_one_count(self):
        root, token = self._connect()
        self.assertNotIn(token, str(root.telnyx_voice_session))
        self.assertFalse(self._dial(token).get('deepfakeDetection'))
        self._post(self.path, self.result)
        self._post(self.path, dict(self.result, DeepfakeResult='real', DeepfakeScore='0.1'))
        self.assertEqual(root.status, 'in-progress')
        self.assertEqual(self.web.get_softphone_recording_state(self.key)['voice'], 'fake')
        self.assertNotIn('voice', self.legs.with_user(self.peer.user).get_softphone_recording_state(self.key))
        self.assertNotIn('voice', self.web.get_softphone_recording_state(dict(self.key, rtc_id=str(uuid4()))))
        self.assertIn('ro · human · 1/1 classified · false alerts: 1/1', self.actor.telnyx_voice_report)
        with self.assertRaises(AccessError):
            root.with_user(self.actor.user).read(['telnyx_voice_session'])
        with self.assertRaises(AccessError):
            self.actor.with_user(self.actor.user).read(['telnyx_voice_report'])
        with self.assertRaises(AccessError):
            root.with_context(voice_write=True).write({'telnyx_voice_session': {'state': 'fake'}})
        self.assertNotIn('0.97', str(root.telnyx_voice_session))
        root.status = 'completed'
        self.assertFalse(root.telnyx_voice_session)
        self._post(self.path, self.result)
        self.assertNotIn('voice', self.web.get_softphone_recording_state(self.key))
        self.api.assert_not_called()

    def test_quiet_default_and_explicit_consent(self):
        self.assertNotIn('voiceCheck', self.service.with_user(self.peer.user).telnyx_phone_context())
        self.assertTrue(self.service.telnyx_phone_context()['voiceCheck'])
        for number, consent in [(self.dest, False), (self.dest, 1), ('+12025550190', True), ('*97*12', True)]:
            with self.assertRaises(UserError):
                self.service.telnyx_request_voice_check(number, consent)
        with self.assertRaises(UserError):
            self.service.with_user(self.peer.user).telnyx_request_voice_check(self.dest, True)
        self.assertFalse(self._dial().get('deepfakeDetection'))
        self.settings.telnyx_verify_requests = False
        with self.assertRaises(UserError):
            self.service.telnyx_request_voice_check(self.dest, True)

    def test_wrong_ticket_destination_identity_or_expiry(self):
        token = self.service.telnyx_request_voice_check(self.dest, True)
        self.assertFalse(self._dial(token + 'f').get('deepfakeDetection'))
        self.assertFalse(self._dial(token, To='sip:+12025550176@' + self.domain.domain_name).get('deepfakeDetection'))
        self.assertFalse(self._dial(token, **{'SipHeader_X-RTC-CALLID': 'wrong'}).get('deepfakeDetection'))
        self.actor.telnyx_voice_language = 'pl'
        self.assertFalse(self._dial(token).get('deepfakeDetection'))
        with patch('odoo.addons.connect_telnyx.models.voice_check.time.time', return_value=time.time() - 61):
            expired = self.service.telnyx_request_voice_check(self.dest, True)
        self.assertFalse(self._dial(expired).get('deepfakeDetection'))

    def test_signed_body_wrong_child_parent_duplicate_unsigned_and_expiry(self):
        root, _ = self._connect()
        self._post(self.path, self.result, signed=False)
        self._post(self.path, dict(self.result, ParentCallSid='v3:other'))
        self._post(self.path, dict(self.result, CallSid=self.parent))
        self._post(self.path, dict(self.result, To='+12025550123'))
        self._post(self.path, [*self.result.items(), ('DeepfakeResult', 'real')])
        self.assertEqual(root.telnyx_voice_session['state'], 'pending')
        self.legs._receive_voice_check(self.result)
        self.assertEqual(root.telnyx_voice_session['state'], 'pending')
        with patch.object(fields.Datetime, 'now', return_value=fields.Datetime.now() + timedelta(minutes=3)):
            self.legs._expire_voice_checks()
            self.assertFalse(root.telnyx_voice_receipt or root.telnyx_voice_session)
        self.assertIn('no result 1', self.actor.telnyx_voice_report)
        self._post(self.path, self.result)
        self.assertFalse(root.telnyx_voice_session)

    def test_ordinary_opt_in_keeps_no_pilot_statistics(self):
        self.actor.telnyx_voice_mode = 'request'
        before = self.settings.telnyx_voice_counts
        root, _ = self._connect()
        self._post(self.path, dict(self.result, DeepfakeError='opaque provider problem'))
        self.assertEqual(self.web.get_softphone_recording_state(self.key)['voice'], 'error')
        self.assertNotIn('opaque', str(root.telnyx_voice_session))
        self.assertEqual(self.settings.telnyx_voice_counts, before)
        self.assertEqual(root.status, 'in-progress')

    def test_live_international_destination_keeps_its_domain_in_the_sip_address(self):
        address = '%s@%s' % (self.dest, self.domain.domain_name)
        for sip, enabled in ((address.replace('@', '@other-'), False), (address, True)):
            self.parent = 'v3:voice-check-%s' % enabled
            self.key['rtc_id'] = str(uuid4())
            ticket = self.service.telnyx_request_voice_check(self.dest, True)
            noun = self._dial(ticket, To=self.dest, ToSipUri=sip)
            self.assertEqual(noun.get('deepfakeDetection') == 'Enable', enabled)

    def test_early_result_requires_own_verified_answer(self):
        self._dial(self.service.telnyx_request_voice_check(self.dest, True))
        self._post(self.path, self.result)
        self.assertEqual(self.web.get_softphone_recording_state(self.key)['voice'], 'pending')
        answer = {'CallSid': self.child, 'CallStatus': 'in-progress', 'Direction': 'outbound-dial',
                  'ParentCallSid': self.parent, 'To': self.dest, 'From': self.source}
        self._post('/telnyx/webhook/callstatus', dict(answer, CallSid='v3:unrelated', To='+12025550144'))
        self.assertEqual(self.web.get_softphone_recording_state(self.key)['voice'], 'pending')
        self._post('/telnyx/webhook/callstatus', answer)
        self.assertEqual(self.web.get_softphone_recording_state(self.key)['voice'], 'fake')
        self._post(self.path, self.result)
        self.assertIn('ro · human · 1/1 classified · false alerts: 1/1', self.actor.telnyx_voice_report)

    def test_reset_and_sensitive_debug_output(self):
        root, ticket = self._connect()
        payload = dict(self.result, **{'SipHeader_X-Connect-Voice': ticket, 'DeepfakeError': 'do not keep'})
        text = format_telnyx_debug_payload(payload)
        for part in (ticket, '0.97', '89.5', 'do not keep'):
            self.assertNotIn(part, text)
        self.settings._reset_voice_checks()
        self.assertFalse(root.telnyx_voice_session or self.actor.telnyx_voice_number)
        self.assertEqual(self.actor.telnyx_voice_mode, 'off')
        self.assertNotIn('voiceCheck', self.service.telnyx_phone_context())
        self.assertFalse(self._dial(ticket).get('deepfakeDetection'))

    def test_unreliable_results_and_multilingual_aggregation(self):
        self.assertEqual(voice_result({'DeepfakeResult': 'silence_timeout'}), 'silence_timeout')
        self.assertEqual(voice_result(dict(self.result, DeepfakeResult='real')), 'real')
        for override in [{'DeepfakeResult': 'unknown'}, {'DeepfakeScore': 'NaN'}, {'DeepfakeConsistency': '101'},
                         {'DeepfakeScore': '-1'}, {'DeepfakeScore': False}, {'DeepfakeError': 'timeout'}]:
            self.assertEqual(voice_result(dict(self.result, **override)), 'error')
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            self.actor.telnyx_voice_language = 'numbers123'
        counts = {'en': {'synthetic': {'fake': 2, 'real': 1, 'silence_timeout': 3}},
                  'pl': {'human': {'fake': 1, 'real': 3}}, 'ru': {'human': {'error': 2}},
                  'ro': {'synthetic': {'missing': 5}}}
        report = pilot_report(counts)
        self.assertIn('en · synthetic · 3/6 classified · missed alerts: 1/3 (33.3%)', report)
        self.assertIn('pl · human · 4/4 classified · false alerts: 1/4 (25.0%)', report)
        self.assertIn('ru · human · 0/2 classified · false alerts: no classified speech', report)
        self.assertIn('ro · synthetic · 0/5 classified', report)
