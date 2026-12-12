from unittest.mock import patch

from odoo.tests import tagged
from odoo.tools.binary import BinaryBytes

from .common import LivekitTestCommon


def _participant_event(event, room_name, sid, phone='+15551239999',
                       trunk_phone='+15550000001', kind='SIP'):
    return {
        'event': event,
        'room': {'name': room_name, 'sid': 'RM_1'},
        'participant': {
            'sid': 'PA_' + sid,
            'identity': 'sip_' + sid,
            'kind': kind,
            'attributes': {
                'sip.callID': sid,
                'sip.phoneNumber': phone,
                'sip.trunkPhoneNumber': trunk_phone,
            },
        },
    }


@tagged('at_install', '-post_install')
class TestLivekitLedger(LivekitTestCommon):

    def _dispatch(self, event):
        return self.env['connect.call']._on_livekit_webhook(event)

    def _user_room(self):
        did = self.env['connect.livekit.number'].create({
            'trunk': self._create_trunk().id, 'phone_number': '+15550000001',
            'destination': 'user', 'user': self.connect_user.id,
        })
        return did._room_prefix() + 'test'

    def test_incoming_browser_answer_preserves_direction_and_user(self):
        room = self._user_room()
        browser = {'room': {'name': room},
                   'participant': {'sid': 'PA_web',
                                   'identity': 'user-{}'.format(self.connect_user.id)}}
        with self.mock_license_check():
            self._dispatch(_participant_event('participant_joined', room, 'SIP_in'))
            self._dispatch(dict(browser, event='participant_joined'))
            self._dispatch(_participant_event('participant_left', room, 'SIP_in'))
            self._dispatch(dict(browser, event='participant_left'))
        call = self.env['connect.call'].search([('livekit_room_name', '=', room)])
        self.assertEqual(call.direction, 'incoming')
        self.assertEqual(call.status, 'completed')
        self.assertEqual(call.answered_user, self.admin_user)
        self.assertEqual(call.caller, '+15551239999')

    def test_unanswered_did_is_final_and_registered_once(self):
        room = self._user_room()
        join = _participant_event('participant_joined', room, 'SIP_missed')
        leave = _participant_event('participant_left', room, 'SIP_missed')
        with self.mock_license_check(), patch.object(
                type(self.env['connect.call']), 'register_call') as register:
            for event in (join, leave, leave, join):
                self._dispatch(event)
            register.assert_called_once()
        call = self.env['connect.call'].search([('livekit_room_name', '=', room)])
        self.assertEqual(call.status, 'no-answer')
        self.assertFalse(call.answered_user)
        self.assertIn(self.admin_user, call.called_users)

    def test_room_finished_without_leave_preserves_no_answer(self):
        room = self._user_room()
        with self.mock_license_check():
            self._dispatch(_participant_event('participant_joined', room, 'SIP_last'))
            self._dispatch({'event': 'room_finished', 'room': {'name': room}})
        call = self.env['connect.call'].search([('livekit_room_name', '=', room)])
        self.assertEqual(call.status, 'no-answer')

    def test_foreign_room_ignored(self):
        result = self._dispatch({
            'event': 'participant_joined',
            'room': {'name': 'random-room'},
        })
        self.assertFalse(result)

    def test_inbound_did_creates_channel_and_call(self):
        with self.mock_license_check(True):
            self._dispatch(_participant_event(
                'participant_joined', 'did-1-abcd', 'CALL_1'))
        channel = self.env['connect.channel'].search(
            [('sid', '=', 'CALL_1')])
        self.assertTrue(channel)
        self.assertEqual(channel.technical_direction, 'inbound')
        self.assertEqual(channel.caller, '+15551239999')
        self.assertTrue(channel.call)
        self.assertEqual(channel.call.livekit_room_name, 'did-1-abcd')

    def test_participant_left_completes(self):
        with self.mock_license_check(True):
            self._dispatch(_participant_event(
                'participant_joined', 'did-1-ef01', 'CALL_2'))
            self._dispatch(_participant_event(
                'participant_left', 'did-1-ef01', 'CALL_2'))
        channel = self.env['connect.channel'].search(
            [('sid', '=', 'CALL_2')])
        self.assertEqual(channel.status, 'completed')

    def test_egress_ended_creates_recording(self):
        self.env['connect.call'].create({
            'caller': '+1', 'called': '+2', 'direction': 'incoming',
            'livekit_room_name': 'meet-rec01',
        })
        self._dispatch({
            'event': 'egress_ended',
            'egressInfo': {
                'egressId': 'EG_9',
                'roomName': 'meet-rec01',
                'status': 'EGRESS_COMPLETE',
                'fileResults': [{'filename': '/out/meet-rec01.ogg'}],
            },
        })
        rec = self.env['connect.recording'].search([('sid', '=', 'EG_9')])
        self.assertTrue(rec)
        self.assertEqual(rec.source, 'livekit')
        self.assertEqual(rec.recording_filename, 'meet-rec01.ogg')

    def test_store_recording_file_queues_transcription(self):
        self.settings.sudo().set_param('transcript_calls', True)
        self.settings.sudo().set_param('openai_api_key', 'test-key')
        rec_id = self.env['connect.recording']._livekit_store_recording_file(
            'meet-xyz.ogg', BinaryBytes(b'audio'))
        rec = self.env['connect.recording'].browse(rec_id)
        self.assertEqual(rec.source, 'livekit')
        self.assertTrue(rec.transcription_pending)

    def test_apply_agent_transcript(self):
        call = self.env['connect.call'].create({
            'caller': '+1', 'called': '+2', 'direction': 'incoming',
            'livekit_room_name': 'ai-out-abc',
        })
        agent = self._create_agent()
        rec_id = self.env['connect.call']._livekit_apply_agent_transcript(
            agent, {
                'room_name': 'ai-out-abc',
                'messages': [
                    {'role': 'user', 'text': 'Hi'},
                    {'role': 'assistant', 'text': 'Hello!'},
                ],
                'summary': 'Greeting exchange',
                'duration_secs': 12,
            })
        rec = self.env['connect.recording'].browse(rec_id)
        self.assertEqual(rec.source, 'livekit-ai')
        self.assertIn('user: Hi', rec.transcript)
        self.assertEqual(call.livekit_agent, agent)
        self.assertIn('Greeting exchange', call.summary or '')
        self.assertFalse(rec.transcription_pending)
