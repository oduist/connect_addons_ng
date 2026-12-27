"""Live calls cross the actual Twilio SDK boundary, with the audio providers replaced."""

from odoo.addons.connect import compat
from datetime import timedelta
import json
from unittest.mock import patch
from urllib.parse import urlsplit
from uuid import uuid4

from odoo.addons.connect.system_parameters import set_system_param
from odoo import fields
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import new_test_user, tagged

from .common import TwilioTestCommon, fixture_number, response
from ..models.live_events import MAX_LINES, RESOURCE
from ..models.live_profile import PROFILE, SESSION
from ..models.twilio_api import TwilioTransport


def identifier(prefix):
    return prefix + uuid4().hex


def utterance(session, seq=1, phrase='Order 3912', track='inbound_track', final=True, **extra):
    return dict(dict(AccountSid=session.account_sid, CallSid=session.call_sid, TranscriptionSid=session.sid,
                     TranscriptionEvent='transcription-content', Track=track, SequenceId=str(seq),
                     Final='true' if final else 'false',
                     TranscriptionData=json.dumps({'transcript': phrase, 'confidence': .94})), **extra)


class LiveHTTP:
    def __init__(self, account, root):
        self.account, self.root = account, root
        self.sid = self.name = None
        self.posts = []
        self.timeout = False
        self.reject = None
        self.status = 'in-progress'
        self.parent = root
        self.drift = {}

    def __call__(self, method, url, **kw):
        base = '/2010-04-01/Accounts/%s/Calls/' % self.account
        parsed = urlsplit(url)
        assert parsed.path.startswith(base) and parsed.path.endswith('.json'), parsed.path
        parts = parsed.path[len(base):-5].split('/')
        if method == 'GET':
            assert len(parts) == 1
            return response(dict(account_sid=self.account, sid=parts[0], status=self.status,
                                 parent_call_sid=None if parts[0] == self.root else self.parent))
        assert method == 'POST' and parts[0] == self.root
        body = kw['data']
        self.posts.append((parts, body))
        if self.reject:
            return response({'code': self.reject[1], 'message': 'External content must not escape'}, self.reject[0])
        if len(parts) == 2:
            self.sid = identifier({'Transcriptions': 'GT', 'Streams': 'MZ', 'Siprec': 'SR'}[parts[1]])
            self.name = body['Name']
            if self.timeout:
                raise TimeoutError('External content must not escape')
            status = 'in-progress'
        else:
            assert parts[2] in (self.name, self.sid)
            assert body == {'Status': 'stopped'}
            status = 'stopped'
        return response(dict(dict(sid=self.sid, call_sid=self.root, account_sid=self.account,
                                  status=status, name=self.name), **self.drift))


@tagged('at_install', '-post_install')
class TestLiveVoice(TwilioTestCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.settings = cls.env['connect.settings'].search([], limit=1)
        cls.account = identifier('AC')
        cls.settings.write(dict(account_sid=cls.account, auth_token=uuid4().hex,
                                twilio_region='us1', twilio_verify_requests=True, twilio_signature_mode='token'))
        cls.settings.twilio_live_enabled = True
        set_system_param(cls.env, 'connect.api_url', 'https://calls.example.org/')
        cls.settings.invalidate_cache(['api_url'])
        cls.actor = new_test_user(cls.env, login='live-speaker', groups='base.group_user,connect.group_user')
        cls.other = new_test_user(cls.env, login='live-reader', groups='base.group_user,connect.group_user')

    def setUp(self):
        super().setUp()
        self.api = LiveHTTP(self.account, identifier('CA'))
        self.startPatcher(patch.object(TwilioTransport, 'request', side_effect=self.api))
        self.leg = self.env['connect.channel'].create(dict(
            sid=self.api.root, caller=fixture_number(91), called=fixture_number(92),
            caller_user=self.actor.id, twilio_account_sid=self.account, status='in-progress'))
        self.env['connect.call'].process_call_event(self.leg)
        self.call = self.leg.call.with_user(self.actor)
        self.sessions = self.env[SESSION]
        self.profile = self.env[PROFILE].create(dict(
            name='Support', operator_ids=[(6, 0, [self.actor.id, self.other.id])], enabled=True,
            approval='QA-123', speech_model='telephony', engine='google', hints='Product Alpha'))

    def _plan(self, kind, **settings):
        self.profile.enabled = False
        self.profile.write(dict(settings, kind=kind, enabled=True))

    def _reserve(self):
        token = self.call.twilio_live_snapshot()['start']
        self.call.action_twilio_start_live(token)
        return self.sessions.search([('call_id', '=', self.call.id)], limit=1)

    def _active(self):
        session = self._reserve()
        self.assertEqual(session.state, 'queued')
        self.assertTrue(session._claim())
        session._start()
        self.assertEqual(session.state, 'active')
        self.assertEqual(session.sid, self.api.sid)
        return session

    def _stop(self):
        token = self.call.twilio_live_snapshot()['stop']
        self.call.action_twilio_stop_live(token)
        return token

    def test_operator_and_webhook_have_no_model_access_or_cross_call_control(self):
        for user in (self.actor, self.env.ref('connect.user_connect_webhook')):
            for name in (PROFILE, SESSION):
                for mode in ('read', 'create', 'write', 'unlink'):
                    self.assertFalse(compat.has_access(self.env[name].with_user(user), mode), (user.id, name, mode))
        self.assertTrue(self.call.twilio_live_tools)
        other = self.call.with_user(self.other)
        if compat.has_access(other, 'read'):
            self.assertFalse(other.twilio_live_snapshot())
        with self.assertRaises(AccessError):
            other.action_twilio_start_live('ignored')
        session = self._active()
        with self.assertRaises(AccessError):
            other.action_twilio_stop_live(self.call.twilio_live_snapshot()['stop'])
        with self.assertRaises(UserError):
            session.unlink()
        with self.assertRaises(AccessError):
            session.write({'sid': identifier('GT')})
        with self.assertRaises(AccessError):
            self.sessions.create({'name': 'bogus'})
        with self.assertRaises(UserError):
            self.profile.write({'language': 'fr-FR'})

    def test_caption_start_stop_and_one_dispatch(self):
        token = self.call.twilio_live_snapshot()['start']
        session = self._active()
        self.assertEqual(self.api.posts[0][0][1], 'Transcriptions')
        body = self.api.posts[0][1]
        self.assertEqual(body['StatusCallbackUrl'], 'https://calls.example.org/twilio/webhook/live/%d' % session.id)
        self.assertEqual(body['StatusCallbackMethod'], 'POST')
        self.assertEqual(body['EnableProviderData'], 'false')
        self.assertEqual(body['Track'], 'both_tracks')
        self.assertEqual(body['Hints'], 'Product Alpha')
        self.assertFalse(session._claim())
        with self.assertRaises(UserError):
            self.call.action_twilio_start_live(token)
        self.assertEqual(len(self.api.posts), 1)
        self._stop()
        self.assertEqual(session.state, 'stopped')
        self.assertFalse(session.reservation)
        self.assertEqual(len(self.api.posts), 2)
        session._receive(utterance(session))
        self.assertFalse(session.lines)

    def test_approval_owner_and_twilio_leg_checked_again(self):
        token = self.call.twilio_live_snapshot()['start']
        self._plan('caption', language='es-MX')
        with self.assertRaises(UserError):
            self.call.action_twilio_start_live(token)
        session = self._reserve()
        self.assertTrue(session._claim())
        self._plan('caption', language='en-US')
        session._start()
        self.assertEqual(session.state, 'failed')
        session = self._reserve()
        self.api.status = 'completed'
        session._claim()
        session._start()
        self.assertEqual(session.state, 'failed')
        self.assertFalse(self.api.posts)
        self.settings.twilio_verify_requests = False
        self.assertNotIn('start', self.call.twilio_live_snapshot())
        self.settings.twilio_verify_requests = True
        self.settings.account_sid = identifier('AC')
        self.assertFalse(self.settings.twilio_live_enabled)
        self.assertFalse(self.call.twilio_live_snapshot())

    def test_peer_must_still_belong_to_inbound_call(self):
        self.leg.caller_user = False
        self.env['connect.channel'].create(dict(
            sid=identifier('CA'), twilio_account_sid=self.account, status='in-progress',
            call=self.call.id, parent_channel=self.leg.id, parent_sid=self.leg.sid, called_user=self.actor.id))
        self.api.parent = identifier('CA')
        session = self._reserve()
        session._claim()
        session._start()
        self.assertEqual(session.state, 'failed')
        self.assertFalse(self.api.posts)
        self.api.parent = self.leg.sid
        session = self._active()
        session._receive(utterance(session))
        self.assertTrue(self.call.twilio_live_snapshot()['lines'])
        session.agent_id.write({'status': 'completed'})
        self.assertFalse(session.lines)
        self.assertFalse(self.call.twilio_live_snapshot())

    def test_partial_final_reordering_bounded_expiry_and_end(self):
        session = self._active()
        session._receive(utterance(session, 1, 'Order', final=False))
        session._receive(utterance(session, 4))
        session._receive(utterance(session, 2, 'Late partial', final=False))
        session._receive(utterance(session, 4, 'Duplicate'))
        session._receive(utterance(session, 3, 'Can you repeat?', track='outbound_track'))
        lines = self.call.twilio_live_snapshot()['lines']
        self.assertEqual([row['text'] for row in lines], ['Can you repeat?', 'Order 3912'])
        self.assertNotIn('lines', self.call.twilio_live_snapshot(include_text=False))
        self.assertFalse(session.call_id.transcript)
        for i in range(5, 23):
            session._receive(utterance(session, i))
        self.assertEqual(len(session.lines), MAX_LINES)
        old = fields.Datetime.now() - timedelta(minutes=3)
        session._save(dict(caption_at=old, lines=[dict(row, at=fields.Datetime.to_string(old))
                                                 for row in session.lines]))
        self.assertFalse(self.call.twilio_live_snapshot()['lines'])
        self.sessions._cron_live_sessions()
        self.assertFalse(session.lines)
        session._receive(utterance(session, 2))
        self.assertFalse(session.lines)
        session._receive(utterance(session, 24))
        self.leg.status = 'completed'
        self.assertEqual(session.state, 'ended')
        self.assertFalse(session.lines or session.reservation)
        self.assertFalse(self.call.twilio_live_snapshot())

    def test_disabled_gate_allows_stop_and_hides_subtitles(self):
        session = self._active()
        session._receive(utterance(session))
        self.settings.twilio_live_enabled = False
        self.assertNotIn('lines', self.call.twilio_live_snapshot())
        self._stop()
        self.assertFalse(session.lines or self.call.twilio_live_snapshot().get('start'))

    def test_withdrawn_captions_do_not_return_on_retry(self):
        session = self._active()
        session._receive(utterance(session, 3))
        self.settings.twilio_live_enabled = False
        session._receive(utterance(session, 4))
        self.assertFalse(session.lines)
        self.settings.twilio_live_enabled = True
        session._receive(utterance(session, 2))
        self.assertFalse(session.lines)
        session._receive(utterance(session, 5))
        self.assertEqual([row['seq'] for row in session.lines], [5])

    def test_untrusted_event_and_provider_details_are_rejected(self):
        session = self._active()
        for key in ('AccountSid', 'CallSid', 'TranscriptionSid', 'Name'):
            with self.assertRaises(AccessError):
                session._receive(utterance(session, **{key: 'wrong'}))
        for bad in (dict(SequenceId='-1'), dict(Track='other'), dict(Final='maybe'),
                    dict(TranscriptionData='[]'), dict(TranscriptionData='{"transcript": "x", "transcript": "y"}')):
            with self.assertRaises(ValidationError):
                session._receive(utterance(session, **bad))
        session._receive(utterance(session, TranscriptionData='{"transcript":"OK","token":"secret"}'))
        self.assertNotIn('secret', str(session.lines))
        session._receive(utterance(session, TranscriptionEvent='transcription-error', TranscriptionError='secret'))
        self.assertEqual(session.state, 'failed')
        self.assertFalse(session.lines or session.reservation)

    def test_timeout_keeps_reservation_and_allows_stop_by_unique_name(self):
        session = self._reserve()
        self.api.timeout = True
        session._claim()
        session._start()
        self.assertEqual(session.state, 'unknown')
        self.assertFalse(session._claim())
        self.assertNotIn('start', self.call.twilio_live_snapshot())
        self._stop()
        self.assertEqual(self.api.posts[-1][0][2], session.name)
        self.assertEqual(session.state, 'stopped')

    def test_rejected_start_frees_the_call(self):
        self.api.reject = (400, 21601)
        session = self._reserve()
        session._claim()
        session._start()
        self.assertEqual(session.state, 'failed')
        self.assertFalse(session.reservation)
        self.assertIn('start', self.call.twilio_live_snapshot())
        self.api.reject = (503, 20503)
        session = self._reserve()
        session._claim()
        session._start()
        self.assertEqual(session.state, 'unknown')
        self.assertTrue(session.reservation)

    def test_unconfirmed_start_that_never_reached_twilio_can_be_stopped(self):
        session = self._reserve()
        self.api.timeout = True
        session._claim()
        session._start()
        self.api.reject = (500, 20500)
        with self.assertRaises(UserError):
            session.action_stop()
        self.assertTrue(session.reservation)
        self.api.reject = (404, 20404)
        with self.assertRaisesRegex(UserError, 'two minutes'):
            session.action_stop()
        self.assertTrue(session.reservation)
        self.env['base'].flush()
        self.env.cr.execute("UPDATE connect_twilio_voice_session SET create_date = create_date - INTERVAL '3 minutes'"
                            " WHERE id = %s", (session.id,))
        compat.invalidate_recordset(session)
        session.action_stop()
        self.assertEqual(session.state, 'stopped')
        self.assertFalse(session.reservation or session.sid)

    def test_interrupted_start_is_not_freed_at_once(self):
        session = self._reserve()
        session._claim()
        self.api.reject = (404, 20404)
        with self.assertRaisesRegex(UserError, 'two minutes'):
            session.action_stop()
        self.assertEqual(session.state, 'starting')
        self.assertTrue(session.reservation)

    def test_invalid_receipt_or_unconfirmed_stop_retains_reservation(self):
        session = self._reserve()
        self.api.drift = {'account_sid': identifier('AC')}
        session._claim()
        session._start()
        self.assertEqual(session.state, 'unknown')
        self.assertTrue(session.reservation)
        self.api.drift = {}
        session._receive(utterance(session, TranscriptionSid=self.api.sid))
        self.assertEqual(session.state, 'active')
        self.api.drift = {'sid': identifier('GT')}
        with self.assertRaises(UserError):
            self._stop()
        self.assertTrue(session.reservation)
        self.api.drift = {}
        session.action_stop()
        self.assertFalse(session.reservation)

    def test_stream_and_siprec_custom_parameters_all_slots(self):
        for kind, field, target in [('stream', 'receiver', 'wss://receiver.example.org/audio'),
                                    ('siprec', 'connector', 'Recorder_1')]:
            params = {'tag%d' % i: 'sample-%d' % i for i in range(1, 100)}
            self._plan(kind, **{field: target, 'parameters_json': json.dumps(params)})
            session = self._active()
            body = self.api.posts[-1][1]
            self.assertEqual(body['Url' if kind == 'stream' else 'ConnectorName'], target)
            self.assertEqual(body['Parameter99.Name'], 'tag99')
            self.assertEqual(body['Parameter99.Value'], 'sample-99')
            self.assertTrue(body['StatusCallback'].endswith('/live/%d' % session.id))
            prefix, _resource = RESOURCE[kind]
            session._receive(dict(AccountSid=self.account, CallSid=self.leg.sid,
                                  **{prefix + 'Sid': self.api.sid, prefix + 'Name': session.name,
                                     prefix + 'Event': kind + '-started'}))
            self._stop()
            self.assertEqual(session.state, 'stopped')

    def test_no_insecure_destinations_or_unbounded_parameters(self):
        for target in ['ws://voice.example.org', 'wss://127.0.0.1/call', 'https://voice.example.org',
                       'wss://voice.example.org/?token=test', 'wss://user@voice.example.org/',
                       'wss://voice.example.org:8810/media']:
            with self.assertRaises(ValidationError), self.env.cr.savepoint():
                self._plan('stream', receiver=target)
        for params in ['[]', '{"x":42}', '{"x":"a","x":"b"}', json.dumps({'tag': 'a' * 497}),
                       json.dumps({'f%d' % i: 'v' for i in range(100)})]:
            with self.assertRaises(ValidationError), self.env.cr.savepoint():
                self._plan('siprec', connector='test', parameters_json=params)
