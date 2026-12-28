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
        with patch.object(
                type(self.env['connect.call']), 'register_call') as register:
            for event in (join, leave, leave, join):
                self._dispatch(event)
            register.assert_called_once()
        call = self.env['connect.call'].search([('livekit_room_name', '=', room)])
        self.assertEqual(call.status, 'no-answer')
        self.assertFalse(call.answered_user)
        self.assertIn(self.admin_user, call.called_users)

    def test_unanswered_agent_or_meeting_call_is_not_completed(self):
        did = self.env['connect.livekit.number'].create({
            'trunk': self._create_trunk().id, 'phone_number': '+15550000001',
            'destination': 'agent', 'agent': self._create_agent().id})
        for room in (did._room_prefix() + 'x', 'meet-alone'):
            for other, status in ((False, 'no-answer'), (True, 'completed')):
                name = '{}{}'.format(room, status)
                sid = 'SIP_' + name
                self._dispatch(_participant_event('participant_joined', name, sid))
                call = self.env['connect.call'].search(
                    [('livekit_room_name', '=', name)])
                self.assertEqual(call.status, 'ringing')
                if other:
                    self._dispatch({
                        'event': 'participant_joined', 'room': {'name': name},
                        'participant': {'sid': 'PA_other' + name, 'kind': 'AGENT',
                                        'identity': 'agent-AJ_x'}})
                    self.assertEqual(call.status, 'in-progress')
                leave = _participant_event('participant_left', name, sid)
                leave['participant']['joinedAt'] = '1700000000'
                leave['createdAt'] = '1700000030'
                self._dispatch(leave)
                self._dispatch({'event': 'room_finished', 'room': {'name': name}})
                self.assertEqual(
                    (call.status, call.duration), (status, 30 if other else 0))

    def test_phone_only_meeting_is_completed(self):
        for first, last in (('SIP_a', 'SIP_b'), ('SIP_b', 'SIP_a')):
            name = 'meet-phones-' + first
            sids = {sid: '{}-{}'.format(sid, first) for sid in ('SIP_a', 'SIP_b')}
            for sid in ('SIP_a', 'SIP_b'):
                self._dispatch(
                    _participant_event('participant_joined', name, sids[sid]))
            call = self.env['connect.call'].search(
                [('livekit_room_name', '=', name)])
            self.assertEqual(call.status, 'in-progress')
            for sid in (first, last):
                leave = _participant_event('participant_left', name, sids[sid])
                leave['participant']['joinedAt'] = '1700000000'
                leave['createdAt'] = '1700000030'
                self._dispatch(leave)
            self.assertEqual(
                set(call.channels.mapped('status')), {'completed'})
            self.assertEqual((call.status, call.duration), ('completed', 30))

    def test_room_finished_without_leave_preserves_no_answer(self):
        room = self._user_room()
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
        call.partner = self.partner
        self.settings.sudo().set_param('register_summary', True)
        agent = self._create_agent()
        payload = {
            'room_name': 'ai-out-abc',
            'messages': [
                {'role': 'user', 'text': 'Hi'},
                {'role': 'assistant', 'text': 'Hello!'},
            ],
            'summary': 'Greeting exchange',
            'duration_secs': 12,
        }
        rec_id = self.env['connect.call']._livekit_apply_agent_transcript(
            agent, payload)
        # The worker repeats a delivery whose response was lost.
        self.assertEqual(
            self.env['connect.call']._livekit_apply_agent_transcript(
                agent, payload), rec_id)
        self.assertEqual(len(self.partner.message_ids.filtered(
            lambda m: 'Greeting exchange' in (m.body or ''))), 1)
        rec = self.env['connect.recording'].browse(rec_id)
        self.assertEqual(rec.source, 'livekit-ai')
        self.assertIn('user: Hi', rec.transcript)
        self.assertEqual(call.livekit_agent, agent)
        self.assertIn('Greeting exchange', call.summary or '')
        self.assertFalse(rec.transcription_pending)

    def test_unanswered_outbound_call_is_not_completed(self):
        call = self.env['connect.call'].create({
            'caller': '+15550000001', 'called': '+15551239999',
            'direction': 'outgoing', 'livekit_room_name': 'out-busy'})
        self.env['connect.channel'].create({
            'sid': 'SIP_busy', 'call': call.id, 'status': 'in-progress',
            'technical_direction': 'outbound-api'})
        browser = {'room': {'name': 'out-busy'}, 'participant': {
            'sid': 'PA_out', 'identity': 'user-{}'.format(self.connect_user.id)}}
        self._dispatch(dict(browser, event='participant_joined'))
        leave = _participant_event('participant_left', 'out-busy', 'SIP_busy')
        leave['participant'].update(
            disconnectReason='USER_REJECTED', joinedAt='1700000000')
        leave['createdAt'] = '1700000030'
        self._dispatch(leave)
        self._dispatch(dict(browser, event='participant_left'))
        self.assertEqual(call.status, 'busy')
        self.assertEqual(call.duration, 0)

    def test_answered_call_keeps_the_leg_duration(self):
        # LiveKit sends int64 values as strings.
        join = _participant_event('participant_joined', 'ai-out-len', 'SIP_len')
        self._dispatch(join)
        leave = _participant_event('participant_left', 'ai-out-len', 'SIP_len')
        leave['participant']['joinedAt'] = '1700000000'
        leave['createdAt'] = '1700000030'
        self._dispatch(leave)
        call = self.env['connect.call'].search(
            [('livekit_room_name', '=', 'ai-out-len')])
        self.assertEqual((call.status, call.duration), ('completed', 30))

    def test_outbound_ai_call_ignores_agent_and_recorder_legs(self):
        for kind in ('AGENT', 'EGRESS'):
            self._dispatch({
                'event': 'participant_joined', 'room': {'name': 'ai-out-x'},
                'participant': {'sid': 'PA_' + kind, 'kind': kind,
                                'identity': kind.lower()}})
        self._dispatch(_participant_event(
            'participant_joined', 'ai-out-x', 'SIP_ai'))
        call = self.env['connect.call'].search(
            [('livekit_room_name', '=', 'ai-out-x')])
        self.assertEqual(call.channels.sid, 'SIP_ai')
        self.assertEqual(call.direction, 'outgoing')
        self.assertEqual(call.called, '+15551239999')

    def test_meeting_dial_in_is_incoming(self):
        self._dispatch(_participant_event(
            'participant_joined', 'meet-dial', 'SIP_meet'))
        call = self.env['connect.call'].search(
            [('livekit_room_name', '=', 'meet-dial')])
        self.assertEqual(call.direction, 'incoming')
        self.assertEqual(call.caller, '+15551239999')

    def test_repeated_join_does_not_ring_an_answered_call(self):
        room = self._user_room()
        join = _participant_event('participant_joined', room, 'SIP_ring')
        self._dispatch(join)
        self._dispatch({
            'event': 'participant_joined', 'room': {'name': room},
            'participant': {'sid': 'PA_ring',
                            'identity': 'user-{}'.format(self.connect_user.id)}})
        with patch.object(
                type(self.env['bus.bus']), '_sendone', autospec=True) as send:
            self._dispatch(join)
        self.assertFalse([c for c in send.call_args_list
                          if c.args[2] == 'connect_livekit.call'])

    def test_answer_stops_ringing_in_other_browsers(self):
        room = self._user_room()
        self._dispatch(
            _participant_event('participant_joined', room, 'SIP_ring'))
        with patch.object(
                type(self.env['bus.bus']), '_sendone', autospec=True) as send:
            self._dispatch({
                'event': 'participant_joined', 'room': {'name': room},
                'participant': {
                    'sid': 'PA_ring',
                    'identity': 'user-{}'.format(self.connect_user.id)}})
        self.assertEqual(
            [c.args[3] for c in send.call_args_list
             if c.args[2] == 'connect_livekit.call'],
            [{'action': 'answered', 'room_name': room}])

    def test_egress_end_frees_room_and_keeps_final_status(self):
        room = self.env['connect.livekit.room'].create(
            {'name': 'R', 'state': 'active', 'egress_sid': 'EG_1'})
        event = {'event': 'egress_ended', 'egressInfo': {
            'egressId': 'EG_1', 'roomName': room.room_name,
            'status': 'EGRESS_COMPLETE'}}
        self._dispatch(event)
        self.assertFalse(room.egress_sid)
        event['egressInfo']['status'] = 'EGRESS_ACTIVE'
        self._dispatch(dict(event, event='egress_updated'))
        rec = self.env['connect.recording'].search([('sid', '=', 'EG_1')])
        self.assertEqual(rec.status, 'complete')

    def test_call_canceled_before_the_answer(self):
        for number, browser_first in enumerate((True, False)):
            room, sid = 'out-cancel{}'.format(number), 'SIP_cancel{}'.format(number)
            call = self.env['connect.call'].create({
                'caller': '+15550000001', 'called': '+15551239999',
                'direction': 'outgoing', 'livekit_room_name': room})
            self.env['connect.channel'].create({
                'sid': sid, 'call': call.id, 'status': 'in-progress',
                'technical_direction': 'outbound-api'})
            browser = {
                'room': {'name': room}, 'createdAt': '1700000030',
                'participant': {
                    'sid': 'PA_' + room, 'joinedAt': '1700000000',
                    'identity': 'user-{}'.format(self.connect_user.id)}}
            self._dispatch(dict(browser, event='participant_joined'))
            leave = _participant_event('participant_left', room, sid)
            leave['participant'].update(
                disconnectReason='ROOM_DELETED', joinedAt='1700000000')
            leave['participant']['attributes']['sip.callStatus'] = 'ringing'
            leave['createdAt'] = '1700000030'
            events = [dict(browser, event='participant_left'), leave]
            for event in events if browser_first else reversed(events):
                self._dispatch(event)
            self.assertEqual((call.status, call.duration), ('canceled', 0))
            self.assertEqual(set(call.channels.mapped('status')), {'canceled'})

    def test_carrier_error_before_the_answer_is_not_canceled(self):
        # On a carrier or network error livekit-sip leaves without a reason,
        # which the LiveKit server reports as CLIENT_INITIATED.
        call = self.env['connect.call'].create({
            'caller': '+15550000001', 'called': '+15551239999',
            'direction': 'outgoing', 'livekit_room_name': 'out-error'})
        self.env['connect.channel'].create({
            'sid': 'SIP_error', 'call': call.id, 'status': 'in-progress',
            'technical_direction': 'outbound-api'})
        leave = _participant_event('participant_left', 'out-error', 'SIP_error')
        leave['participant'].update(
            disconnectReason='CLIENT_INITIATED', joinedAt='1700000000')
        leave['participant']['attributes']['sip.callStatus'] = 'dialing'
        leave['createdAt'] = '1700000030'
        self._dispatch(leave)
        self.assertEqual((call.status, call.duration), ('failed', 0))
