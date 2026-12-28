# -*- coding: utf-8 -*-
"""Deep tier (ADR-035): participant-event adapter, agent webhooks,
agent-based originate and the journal merge."""
import json
import time
from datetime import datetime, timezone
from unittest.mock import patch, MagicMock

from odoo.exceptions import ValidationError
from odoo.tests import tagged, HttpCase, new_test_user

from .common import ThreeCXTestCommon, API_KEY, setup_threecx_settings

T0 = 1751900000.0


def participant_event(kind='upsert', dn='101', pid='5', status='Ringing',
                      party='+15551234567', callid=17, legid=2,
                      answered_at=None, ts=None, **state_extra):
    state = {
        'status': status,
        'party_caller_id': party,
        'callid': callid,
        'legid': legid,
    }
    state.update(state_extra)
    return {
        'event': kind,
        'entity': '/callcontrol/{}/participants/{}'.format(dn, pid),
        'dn': dn,
        'participant_id': pid,
        'ts': ts or T0,
        'answered_at': answered_at,
        'state': state,
    }


@tagged('post_install', '-at_install', 'connect_3cx')
class TestThreeCXParticipantAdapter(ThreeCXTestCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.Settings.set_param('threecx_agent_enabled', True)

    def test_connected_event_keeps_outbound_numbers(self):
        channel = self.Channel._on_threecx_participant_event(participant_event(status='Dialing'))
        self.Channel._on_threecx_participant_event(participant_event(status='Connected'))
        self.assertEqual(channel.caller_number, '101')
        self.assertEqual(channel.called_number, '+15551234567')
        self.assertEqual(channel.technical_direction, 'outbound-api')

    def test_inbound_lifecycle(self):
        """Ringing → Connected → remove: completed incoming call with
        the duration measured from the answer stamp."""
        self.Channel._on_threecx_participant_event(participant_event())
        channel = self.Channel.search([('sid', '=', '3cxcc-17-2')])
        self.assertTrue(channel)
        self.assertEqual(channel.status, 'ringing')
        self.assertEqual(channel.technical_direction, 'inbound')
        self.assertEqual(channel.caller_number, '+15551234567')
        self.assertEqual(channel.called_number, '101')
        self.assertEqual(channel.called_pbx_user, self.connect_user)
        self.assertEqual(channel.partner, self.partner)
        self.assertEqual(channel.threecx_callid, '17')
        call = channel.call
        self.assertEqual(call.direction, 'incoming')
        self.assertEqual(call.status, 'ringing')

        self.Channel._on_threecx_participant_event(participant_event(
            status='Connected', answered_at=T0 + 5))
        self.assertEqual(channel.status, 'in-progress')
        self.assertTrue(channel.threecx_answered)

        self.Channel._on_threecx_participant_event(participant_event(
            kind='remove', status='Connected',
            answered_at=T0 + 5, ts=T0 + 47))
        self.assertEqual(channel.status, 'completed')
        self.assertEqual(channel.duration, 42)
        self.assertEqual(call.status, 'completed')
        self.assertEqual(call.duration, 42)

    def test_inbound_missed(self):
        self.Channel._on_threecx_participant_event(participant_event(
            callid=18, legid=1))
        self.Channel._on_threecx_participant_event(participant_event(
            kind='remove', callid=18, legid=1, ts=T0 + 20))
        channel = self.Channel.search([('sid', '=', '3cxcc-18-1')])
        self.assertEqual(channel.status, 'no-answer')
        self.assertEqual(channel.duration, 0)
        self.assertEqual(channel.call.direction, 'incoming')

    def test_outbound_lifecycle(self):
        self.Channel._on_threecx_participant_event(participant_event(
            status='Dialing', party='+15557654321', callid=19, legid=1))
        channel = self.Channel.search([('sid', '=', '3cxcc-19-1')])
        self.assertEqual(channel.technical_direction, 'outbound-api')
        self.assertEqual(channel.caller_number, '101')
        self.assertEqual(channel.called_number, '+15557654321')
        self.assertEqual(channel.caller_pbx_user, self.connect_user)
        self.assertEqual(channel.call.direction, 'outgoing')
        self.Channel._on_threecx_participant_event(participant_event(
            kind='remove', party='+15557654321', callid=19, legid=1,
            answered_at=T0 + 3, ts=T0 + 33))
        self.assertEqual(channel.status, 'completed')
        self.assertEqual(channel.duration, 30)

    def test_originated_by_dn_is_outbound(self):
        self.Channel._on_threecx_participant_event(participant_event(
            status='Ringing', callid=20, legid=1, originated_by_dn='101'))
        channel = self.Channel.search([('sid', '=', '3cxcc-20-1')])
        self.assertEqual(channel.technical_direction, 'outbound-api')

    def test_replay_after_final_ignored(self):
        """A late upsert must not resurrect a finished channel."""
        self.Channel._on_threecx_participant_event(participant_event(
            callid=21, legid=1))
        self.Channel._on_threecx_participant_event(participant_event(
            kind='remove', callid=21, legid=1, ts=T0 + 10))
        channel = self.Channel.search([('sid', '=', '3cxcc-21-1')])
        self.assertEqual(channel.status, 'no-answer')
        self.Channel._on_threecx_participant_event(participant_event(
            callid=21, legid=1))
        self.assertEqual(channel.status, 'no-answer')
        self.assertEqual(
            len(self.Channel.search([('sid', '=', '3cxcc-21-1')])), 1)

    def test_direction_sticky_on_precreated_leg(self):
        """The first WS upsert of an originate-pre-created leg (Ringing
        heuristic says inbound) must not flip its direction."""
        self.Channel.process_channel_event({
            'sid': '3cxcc-22-1',
            'caller': '101',
            'called': '+15557654321',
            'technical_direction': 'outbound-api',
            'status': 'queued',
            'caller_pbx_user_id': self.connect_user.id,
        })
        self.Channel._on_threecx_participant_event(participant_event(
            status='Ringing', party='+15557654321', callid=22, legid=1))
        channel = self.Channel.search([('sid', '=', '3cxcc-22-1')])
        self.assertEqual(len(channel), 1)
        self.assertEqual(channel.technical_direction, 'outbound-api')

    def test_sid_fallback_without_ids(self):
        event = participant_event(callid=None, legid=None)
        event['state'].pop('callid')
        event['state'].pop('legid')
        channel = self.Channel._on_threecx_participant_event(event)
        self.assertTrue(channel.sid.startswith('3cxcc-'))
        self.assertFalse(channel.threecx_callid)

    def test_unknown_remove_creates_no_call(self):
        event = participant_event(kind='remove', callid=61)
        event['state'] = {}
        before = self.Channel.search_count([])
        self.assertFalse(self.Channel._on_threecx_participant_event(event))
        self.assertEqual(self.Channel.search_count([]), before)

    def test_delayed_event_keeps_call_time(self):
        channel = self.Channel._on_threecx_participant_event(
            participant_event(callid=62))
        self.assertEqual(
            channel.call.started_at, datetime(2025, 7, 7, 14, 53, 20))

    def test_party_learned_after_first_event(self):
        channel = self.Channel._on_threecx_participant_event(
            participant_event(callid=63, party=''))
        self.assertFalse(channel.partner)
        self.Channel._on_threecx_participant_event(
            participant_event(callid=63))
        self.assertEqual(channel.partner, self.partner)
        self.assertEqual(channel.call.partner, self.partner)
        self.assertEqual(channel.call.caller, '+15551234567')

    def test_answered_leg_does_not_ring_again(self):
        channel = self.Channel._on_threecx_participant_event(
            participant_event(callid=64, status='Connected'))
        self.Channel._on_threecx_participant_event(
            participant_event(callid=64, status='Transferring'))
        self.assertEqual(channel.status, 'in-progress')

    def test_duplicate_sid_reads_the_updated_row(self):
        first, second = [self.Channel.create({
            'sid': '3cxcc-67-2', 'caller': '101', 'called': '+15551234567',
            'technical_direction': 'outbound-api', 'status': status,
            'threecx_answered': answered,
        }) for status, answered in (
            ('in-progress', datetime(2025, 7, 7, 14, 53, 20)),
            ('queued', False))]
        self.Channel._on_threecx_participant_event(
            participant_event(callid=67, status='Transferring'))
        self.assertEqual(first.status, 'in-progress')
        self.assertEqual(second.status, 'queued')

    def test_extension_of_another_provider_is_ignored(self):
        with patch.object(
                self.env.registry['connect.user'], 'get_user_by_uri',
                autospec=True, return_value=self.connect_user):
            channel = self.Channel._on_threecx_participant_event(
                participant_event(callid=65, dn='999'))
        self.assertFalse(channel.caller_pbx_user)
        self.assertFalse(channel.called_pbx_user)

    def test_remove_as_first_event_keeps_call_time(self):
        channel = self.Channel._on_threecx_participant_event(
            participant_event(kind='remove', callid=66, answered_at=T0,
                              ts=T0 + 30))
        self.assertEqual(channel.duration, 30)
        self.assertEqual(
            channel.call.started_at, datetime(2025, 7, 7, 14, 53, 20))

    def test_bad_events_rejected(self):
        self.assertFalse(
            self.Channel._on_threecx_participant_event('garbage'))
        self.assertFalse(
            self.Channel._on_threecx_participant_event({'event': 'dtmf'}))


@tagged('post_install', '-at_install', 'connect_3cx')
class TestThreeCXAgentOriginate(ThreeCXTestCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.Settings.set_param('threecx_agent_enabled', True)

    def _mock_agent(self, payload=None, error=None):
        response = MagicMock()
        response.status_code = 200
        response.json.return_value = payload
        response.raise_for_status.return_value = None
        target = ('odoo.addons.connect_3cx.models.settings'
                  '.requests.request')
        if error is not None:
            return patch(target, side_effect=error)
        return patch(target, return_value=response)

    def test_originate_via_agent_precreates_leg(self):
        payload = {'response': {'result': {'callid': 7, 'legid': 3}}}
        with self._mock_agent(payload) as mock:
            result = self.Settings.with_user(
                self.odoo_user).originate_call('+1 555 765-4321')
        self.assertIs(result, True)
        self.assertEqual(mock.call_count, 1)
        self.assertEqual(
            mock.call_args.kwargs['json'],
            {'dn': '101', 'destination': '+15557654321', 'timeout': 30})
        # The agent waits up to 20 seconds for the PBX.
        self.assertGreater(mock.call_args.kwargs['timeout'][1], 20)
        channel = self.Channel.search([('sid', '=', '3cxcc-7-3')])
        self.assertTrue(channel)
        self.assertEqual(channel.status, 'queued')
        self.assertEqual(channel.technical_direction, 'outbound-api')
        self.assertEqual(channel.caller_pbx_user, self.connect_user)
        self.assertEqual(channel.threecx_callid, '7')
        self.assertEqual(channel.call.direction, 'outgoing')

    def test_originate_falls_back_to_dial_url(self):
        with self._mock_agent(error=Exception('agent down')):
            result = self.Settings.with_user(
                self.odoo_user).originate_call('+15557654321')
        self.assertEqual(result['type'], 'ir.actions.act_url')
        self.assertIn('/webclient/#/call?phone=', result['url'])


@tagged('post_install', '-at_install', 'connect_3cx')
class TestThreeCXAgentWebhooks(HttpCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        setup_threecx_settings(cls.env)
        cls.Settings = cls.env['connect.settings']
        cls.Settings.set_param('threecx_agent_enabled', True)
        cls.Channel = cls.env['connect.channel']
        cls.odoo_user = new_test_user(
            cls.env, login='tcx_deep_101', groups='base.group_user')
        cls.connect_user = cls.env['connect.user'].with_context(
            no_clear_cache=True).create({
                'user': cls.odoo_user.id,
                'threecx_exten': '101',
            })
        cls.partner = cls.env['res.partner'].with_context(
            no_clear_cache=True).create({
                'name': '3CX Deep Partner',
                'phone': '+15551234567',
            })

    def _post_json(self, path, payload, token=API_KEY):
        headers = {'Content-Type': 'application/json'}
        if token:
            headers['X-Connect-Api-Key'] = token
        return self.url_open(path, data=json.dumps(payload),
                             headers=headers)

    def test_config_endpoint(self):
        self.Settings.set_param('threecx_client_id', 'agent-dn')
        self.Settings.set_param('threecx_client_secret', 'agent-secret')
        response = self.url_open(
            '/3cx/api/config',
            headers={'Authorization': 'Bearer %s' % API_KEY})
        self.assertEqual(response.status_code, 200)
        config = response.json()
        self.assertEqual(config['pbx_url'], 'https://pbx.example.com')
        self.assertEqual(config['client_id'], 'agent-dn')
        self.assertEqual(config['client_secret'], 'agent-secret')
        self.assertTrue(config['recordings_enabled'])
        self.assertEqual(
            self.url_open('/3cx/api/config').status_code, 401)

    def test_events_route_dispatches_batch(self):
        events = [
            participant_event(callid=31, legid=1),
            participant_event(kind='remove', callid=31, legid=1,
                              ts=T0 + 15),
            'garbage',
        ]
        response = self._post_json('/3cx/webhook/events', events)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['processed'], 2)
        channel = self.Channel.search([('sid', '=', '3cxcc-31-1')])
        self.assertEqual(channel.status, 'no-answer')

    def test_events_route_requires_agent_toggle(self):
        self.Settings.set_param('threecx_agent_enabled', False)
        try:
            config = self.url_open('/3cx/api/config', headers={'Authorization': 'Bearer %s' % API_KEY})
            self.assertEqual(config.status_code, 401)
            response = self._post_json('/3cx/webhook/events', [])
            self.assertEqual(response.status_code, 401)
        finally:
            self.Settings.set_param('threecx_agent_enabled', True)

    def test_recording_upload_links_channel(self):
        self._post_json('/3cx/webhook/events', [
            participant_event(status='Connected', callid=41, legid=1,
                              answered_at=T0 + 2),
            participant_event(kind='remove', status='Connected',
                              callid=41, legid=1, answered_at=T0 + 2,
                              ts=T0 + 32),
        ])
        channel = self.Channel.search([('sid', '=', '3cxcc-41-1')])
        response = self.url_open(
            '/3cx/webhook/recording/55.wav?callid=41&caller=%2B15551234567',
            data=b'RIFF-fake-audio',
            headers={'X-Connect-Api-Key': API_KEY})
        self.assertEqual(response.status_code, 200)
        recording = self.env['connect.recording'].search(
            [('sid', '=', '55'), ('source', '=', '3cx')])
        self.assertEqual(len(recording), 1)
        self.assertEqual(recording.channel, channel)
        self.assertEqual(recording.call, channel.call)
        self.assertTrue(recording.recording_attachment)
        self.assertEqual(recording.duration, 30)
        # Replays are deduplicated.
        self.url_open(
            '/3cx/webhook/recording/55.wav?callid=41',
            data=b'RIFF-fake-audio',
            headers={'X-Connect-Api-Key': API_KEY})
        self.assertEqual(len(self.env['connect.recording'].search(
            [('sid', '=', '55'), ('source', '=', '3cx')])), 1)

    def test_recording_prefers_the_answered_leg(self):
        self._post_json('/3cx/webhook/events', [
            participant_event(status='Connected', callid=44, legid=1,
                              answered_at=T0 + 2),
            participant_event(callid=44, legid=2, dn='102'),
        ])
        response = self.url_open(
            '/3cx/webhook/recording/56.wav?callid=44'
            '&start_time=2025-07-07T14:53:30Z&end_time=2025-07-07T14:53:40Z',
            data=b'RIFF-fake-audio',
            headers={'X-Connect-Api-Key': API_KEY})
        self.assertEqual(response.status_code, 200)
        recording = self.env['connect.recording'].search(
            [('sid', '=', '56'), ('source', '=', '3cx')])
        self.assertEqual(recording.channel.sid, '3cxcc-44-1')
        # The call is still active, so only the recording has a duration.
        self.assertEqual(recording.duration, 10)

    def test_recording_of_a_live_call_is_linked(self):
        self._post_json('/3cx/webhook/events', [
            participant_event(status='Connected', callid=45, legid=1,
                              answered_at=T0 + 2)])
        self.url_open(
            '/3cx/webhook/recording/57.wav?to_dn=101&caller=15551234567'
            '&start_time=2025-07-07T14:58:20Z',
            data=b'RIFF-fake-audio',
            headers={'X-Connect-Api-Key': API_KEY})
        recording = self.env['connect.recording'].search(
            [('sid', '=', '57'), ('source', '=', '3cx')])
        self.assertEqual(recording.channel.sid, '3cxcc-45-1')

    def test_recording_without_call_id_links_channel(self):
        """The published XAPI recording has numbers and times only."""
        for callid, start in ((42, T0), (43, T0 + 600)):
            self._post_json('/3cx/webhook/events', [
                participant_event(status='Connected', callid=callid, legid=1,
                                  ts=start, answered_at=start + 2),
                participant_event(kind='remove', status='Connected',
                                  callid=callid, legid=1,
                                  answered_at=start + 2, ts=start + 32),
            ])

        def upload(rec_id, seconds, caller='15551234567'):
            stamp = datetime.fromtimestamp(
                T0 + seconds, tz=timezone.utc).strftime('%Y-%m-%dT%H:%M:%S')
            response = self.url_open(
                '/3cx/webhook/recording/{}.wav?from_dn=10000&to_dn=101'
                '&caller={}&start_time={}.1234567%2B00:00'.format(
                    rec_id, caller, stamp),
                data=b'RIFF-fake-audio',
                headers={'X-Connect-Api-Key': API_KEY})
            self.assertEqual(response.status_code, 200)
            return self.env['connect.recording'].search(
                [('sid', '=', str(rec_id)), ('source', '=', '3cx')])

        recording = upload(142, 603)
        self.assertEqual(recording.channel.sid, '3cxcc-43-1')
        self.assertEqual(recording.partner, self.partner)
        self.assertEqual(recording.duration, 30)
        # Recorded on demand in the middle of the first call.
        self.assertEqual(upload(143, 20).channel.sid, '3cxcc-42-1')
        # Between the calls, or with somebody else: no guess.
        self.assertFalse(upload(144, 300).channel)
        self.assertFalse(upload(145, 603, caller='15559990000').channel)

    def test_recording_of_a_hidden_caller_is_linked(self):
        self._post_json('/3cx/webhook/events', [participant_event(
            status='Connected', callid=46, legid=1, party='anonymous',
            answered_at=T0 + 2)])

        def upload(rec_id, caller):
            self.url_open(
                '/3cx/webhook/recording/{}.wav?to_dn=101&caller={}'
                '&start_time=2025-07-07T14:53:25Z'.format(rec_id, caller),
                data=b'RIFF-fake-audio',
                headers={'X-Connect-Api-Key': API_KEY})
            return self.env['connect.recording'].search(
                [('sid', '=', str(rec_id)), ('source', '=', '3cx')])

        self.assertEqual(upload(150, 'anonymous').channel.sid, '3cxcc-46-1')
        self.assertEqual(upload(151, '').channel.sid, '3cxcc-46-1')
        self.assertFalse(upload(152, '15559990000').channel)

    def test_recording_of_a_journaled_call_is_linked(self):
        """The agent was down during the call: only the journal logged it."""
        start_ms = int(T0 * 1000)
        sid = self._post_json('/3cx/webhook/report_call', {
            'call_type': 'Inbound',
            'number': '+15551234567',
            'agent': '101',
            'start_utc_millis': str(start_ms),
            'established_utc_millis': str(start_ms + 5000),
            'end_utc_millis': str(start_ms + 47000),
            'recording_url': 'https://pbx.example.com/rec/153',
        }).json()['sid']
        self.assertTrue(sid.startswith('3cx-'))
        self.url_open(
            '/3cx/webhook/recording/153.wav?to_dn=101&caller=15551234567'
            '&start_time=2025-07-07T14:53:25Z',
            data=b'RIFF-fake-audio',
            headers={'X-Connect-Api-Key': API_KEY})
        recording = self.env['connect.recording'].search(
            [('sid', '=', '153'), ('source', '=', '3cx')])
        self.assertEqual(recording.channel.sid, sid)
        self.assertEqual(recording.partner, self.partner)
        # The audio joins the reference that the journal created.
        self.assertEqual(self.env['connect.recording'].search_count(
            [('channel', '=', recording.channel.id)]), 1)

    def test_heartbeat_updates_status(self):
        response = self._post_json('/3cx/webhook/heartbeat', {
            'version': '1.0.0', 'ws_connected': True})
        self.assertEqual(response.status_code, 200)
        self.assertIn('connected',
                      self.Settings.get_param('threecx_agent_status'))
        self.assertEqual(
            self.Settings.get_param('threecx_agent_version'), '1.0.0')

    def test_heartbeat_rejects_non_object(self):
        response = self._post_json('/3cx/webhook/heartbeat', ['x'])
        self.assertEqual(response.status_code, 400)

    def test_journal_merges_into_agent_channel(self):
        # The event was queued during an outage, and the Call Control API
        # reports the number without the plus sign of the CRM template.
        start = time.time() - 3600
        now_ms = int(start * 1000)
        self._post_json('/3cx/webhook/events', [
            participant_event(status='Connected', callid=51, legid=1,
                              party='15551234567', ts=start,
                              answered_at=start + 2),
            participant_event(kind='remove', status='Connected',
                              party='15551234567',
                              callid=51, legid=1, answered_at=start + 2,
                              ts=start + 44),
        ])
        channel = self.Channel.search([('sid', '=', '3cxcc-51-1')])
        self.assertTrue(channel)
        response = self._post_json('/3cx/webhook/report_call', {
            'call_type': 'Inbound',
            'number': '+15551234567',
            'agent': '101',
            'duration': '00:00:42',
            'start_utc_millis': str(now_ms),
            'established_utc_millis': str(now_ms + 2000),
            'end_utc_millis': str(now_ms + 44000),
            'transcription': 'Deep tier transcript.',
            'summary': 'Deep tier summary.',
            'sentiment': 'Neutral',
            'recording_url': 'https://pbx.example.com/rec/51',
        })
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue(data.get('merged'))
        self.assertEqual(data['sid'], '3cxcc-51-1')
        # No duplicate channel was created for the same call.
        channels = self.Channel.search(
            [('caller_number', 'like', '15551234567'),
             ('called_number', '=', '101')])
        self.assertEqual(len(channels), 1)
        recording = self.env['connect.recording'].search(
            [('channel', '=', channel.id)])
        self.assertEqual(len(recording), 1)
        self.assertEqual(recording.transcript, 'Deep tier transcript.')
        self.assertEqual(recording.start_time, channel.threecx_answered)
        self.assertIn('Deep tier summary.', recording.summary)
        self.assertIn('Deep tier summary.', channel.call.summary)

        # A failed upload must not make the retry look like a duplicate.
        def upload():
            return self.url_open(
                '/3cx/webhook/recording/58.wav?callid=51',
                data=b'RIFF-fake-audio',
                headers={'X-Connect-Api-Key': API_KEY})

        Recording = self.env.registry['connect.recording']
        write = Recording.write

        def rejected(records, vals):
            write(records, vals)
            raise ValidationError('rejected')

        with patch.object(Recording, 'write', autospec=True,
                          side_effect=rejected), \
                self.assertLogs('odoo.addons.connect_3cx', 'ERROR'):
            self.assertEqual(upload().status_code, 500)
        self.env['connect.recording'].invalidate_cache()
        self.assertFalse(recording.sid)
        self.assertEqual(upload().status_code, 200)
        self.env['connect.recording'].invalidate_cache()
        self.assertEqual(recording.sid, '58')

    def test_journal_before_the_final_event_has_a_duration(self):
        start = int(time.time()) - 60
        self._post_json('/3cx/webhook/events', [participant_event(
            status='Connected', callid=53, legid=1, ts=start,
            answered_at=start + 2)])
        response = self._post_json('/3cx/webhook/report_call', {
            'call_type': 'Inbound',
            'number': '+15551234567',
            'agent': '101',
            'start_utc_millis': str(int(start * 1000)),
            'established_utc_millis': str(int((start + 2) * 1000)),
            'end_utc_millis': str(int((start + 44) * 1000)),
            'transcription': 'Synthetic transcript.',
        })
        self.assertTrue(response.json().get('merged'))
        recording = self.env['connect.recording'].search(
            [('call_sid', '=', '3cxcc-53-1')])
        self.assertEqual(recording.duration, 42)

    def test_journal_merges_after_a_long_queue_wait(self):
        start = time.time() - 3600
        rings = start + 600
        self._post_json('/3cx/webhook/events', [
            participant_event(status='Connected', callid=52, legid=1,
                              ts=rings, answered_at=rings + 2),
            participant_event(kind='remove', status='Connected', callid=52,
                              legid=1, answered_at=rings + 2, ts=rings + 44),
        ])
        response = self._post_json('/3cx/webhook/report_call', {
            'call_type': 'Inbound',
            'number': '+15551234567',
            'agent': '101',
            'queue_extension': '800',
            'start_utc_millis': str(int(start * 1000)),
            'established_utc_millis': str(int((rings + 2) * 1000)),
            'end_utc_millis': str(int((rings + 44) * 1000)),
        })
        self.assertTrue(response.json().get('merged'))
        self.assertEqual(response.json()['sid'], '3cxcc-52-1')

    def test_journal_falls_back_without_match(self):
        now_ms = int(time.time() * 1000)
        response = self._post_json('/3cx/webhook/report_call', {
            'call_type': 'Inbound',
            'number': '+19995550000',
            'agent': '101',
            'duration': '00:00:10',
            'start_utc_millis': str(now_ms),
            'established_utc_millis': str(now_ms + 1000),
            'end_utc_millis': str(now_ms + 11000),
        })
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertNotIn('merged', data)
        self.assertTrue(data['sid'].startswith('3cx-'))
        self.assertTrue(self.Channel.search([('sid', '=', data['sid'])]))
