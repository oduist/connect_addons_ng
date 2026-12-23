from unittest.mock import patch
from uuid import uuid4

from odoo.addons.connect.system_parameters import set_system_param
from odoo.tests import new_test_user

from ..models.twilio_api import TwilioTransport
from .common import TwilioTestCommon, fixture_number, response


class AudioCommon(TwilioTestCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.settings = cls.env['connect.settings'].search([], limit=1)
        cls.account = 'AC' + uuid4().hex
        cls.settings.write({
            'account_sid': cls.account, 'auth_token': uuid4().hex, 'twilio_verify_requests': True,
            'twilio_require_redaction': False, 'twilio_delete_recordings': False,
            'twilio_delete_audio_results': False, 'transcript_calls': False,
        })
        set_system_param(cls.env, 'connect.api_url', 'https://calls.example.org/')
        cls.settings.invalidate_model(['api_url'])
        cls.owner = new_test_user(cls.env, login='audio_owner', groups='base.group_user,connect.group_user')
        cls.other = new_test_user(cls.env, login='audio_other', groups='base.group_user,connect.group_user')
        cls.records = cls.env['connect.recording']
        cls.webhook = cls.records.with_user(cls.env.ref('connect.user_connect_webhook'))

    def setUp(self):
        super().setUp()
        self.http = self.startPatcher(patch.object(TwilioTransport, 'request', side_effect=[]))
        self.leg_sid = 'CA' + uuid4().hex
        self.sid = 'RE' + uuid4().hex
        self.call = self.env['connect.call'].create({
            'status': 'in-progress', 'direction': 'outgoing', 'caller_user': self.owner.id,
            'caller': fixture_number(91), 'called': fixture_number(92)})
        self.leg = self.env['connect.channel'].create({
            'call': self.call.id, 'twilio_account_sid': self.account, 'sid': self.leg_sid,
            'caller_user': self.owner.id, 'status': 'in-progress', 'technical_direction': 'outbound-api'})
        self.form = dict(AccountSid=self.account, CallSid=self.leg_sid, RecordingSid=self.sid,
                         RecordingStatus='completed', RecordingTrack='both')
        self.url = 'https://api.twilio.com/2010-04-01/Accounts/%s/Recordings/%s' % (self.account, self.sid)
        self.audio = dict(account_sid=self.account, sid=self.sid, call_sid=self.leg_sid, source='DialVerb',
                          status='completed', duration='22', channels=2, media_url=self.url, price='-0.01',
                          price_unit='USD', start_time='Wed, 23 Dec 2026 10:30:00 +0000')

    def _record(self, voicemail=False, **values):
        self.http.side_effect = [response(dict(self.audio, **values))]
        self.assertTrue(self.webhook._twilio_completion(self.form, voicemail=voicemail))
        return self.records.search([('sid', '=', self.sid)])
