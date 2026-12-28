from unittest.mock import MagicMock

from odoo.tests import tagged
from odoo.exceptions import ValidationError

from ..models.settings import LivekitNotFound
from .common import LivekitTestCommon


@tagged('at_install', '-post_install')
class TestLivekitRoom(LivekitTestCommon):

    def test_create_generates_room_name_and_token(self):
        room = self.env['connect.livekit.room'].create({'name': 'Standup'})
        self.assertTrue(room.room_name.startswith('meet-'))
        self.assertTrue(room.sudo().guest_token)

    def test_copy_of_a_finished_room_is_a_new_meeting(self):
        room = self.env['connect.livekit.room'].create({
            'name': 'Weekly', 'state': 'finished', 'record': True,
            'call': self.env['connect.call'].create({
                'caller': '+1', 'called': '+2', 'direction': 'incoming'}).id})
        copy = room.copy()
        self.assertEqual(copy.state, 'draft')
        self.assertFalse(copy.call)
        self.assertTrue(copy.record)
        self.assertNotEqual(copy.room_name, room.room_name)
        self.assertEqual(copy._get_room_by_guest_token(
            copy.sudo().guest_token), copy)

    def test_public_url(self):
        room = self.env['connect.livekit.room'].create({'name': 'Demo'})
        self.assertIn('/livekit/meet/', room.public_url)
        self.assertIn(room.sudo().guest_token, room.public_url)

    def test_ensure_room_sets_active(self):
        room = self.env['connect.livekit.room'].create({'name': 'Demo'})
        with self.mock_api(return_value=MagicMock(sid='RM_1')) as api:
            room._ensure_livekit_room()
        request = api.call_args.args[1]
        self.assertEqual(
            (request.empty_timeout, request.departure_timeout), (300, 300))
        self.assertEqual(room.state, 'active')
        self.assertEqual(room.sid, 'RM_1')

    def test_negative_limits_are_refused(self):
        for field in ('empty_timeout', 'max_participants'):
            with self.assertRaises(ValidationError):
                self.env['connect.livekit.room'].create(
                    {'name': 'Demo', field: -1})

    def test_start_recording_stores_egress(self):
        room = self.env['connect.livekit.room'].create(
            {'name': 'Demo', 'state': 'active'})
        with self.mock_api(return_value=MagicMock(egress_id='EG_1')) as api:
            room.action_start_recording()
        request = api.call_args[0][1]
        self.assertEqual(
            request.file_outputs[0].filepath, '/out/{room_name}-{time}')
        self.assertEqual(room.egress_sid, 'EG_1')
        self.assertTrue(room.record)

    def test_start_recording_twice_raises(self):
        room = self.env['connect.livekit.room'].create(
            {'name': 'Demo', 'state': 'active', 'egress_sid': 'EG_1'})
        with self.assertRaises(ValidationError):
            room.action_start_recording()

    def test_manual_stop_disables_auto_record_on_subsequent_joins(self):
        room = self.env['connect.livekit.room'].create({
            'name': 'Demo', 'state': 'active', 'egress_sid': 'EG_1',
            'record': True,
        })
        with self.mock_api():
            room.action_stop_recording()
        self.assertFalse(room.record)
        self.assertFalse(room.egress_sid)

    def test_stop_frees_the_room_when_the_recording_is_gone(self):
        room = self.env['connect.livekit.room'].create({
            'name': 'Demo', 'state': 'active', 'egress_sid': 'EG_1'})
        with self.mock_api(side_effect=ValidationError('refused')):
            with self.assertRaises(ValidationError):
                room.action_stop_recording()
        self.assertEqual(room.egress_sid, 'EG_1')
        for error in (
                LivekitNotFound('gone'),
                ValidationError(
                    'LiveKit API error (failed_precondition, HTTP 412): egress '
                    'with status EGRESS_COMPLETE cannot be stopped')):
            room.egress_sid = 'EG_1'
            with self.mock_api(side_effect=error):
                room.action_stop_recording()
            self.assertFalse(room.egress_sid)

    def test_close_marks_finished(self):
        room = self.env['connect.livekit.room'].create(
            {'name': 'Demo', 'state': 'active'})
        with self.mock_api():
            room.action_close()
        self.assertEqual(room.state, 'finished')

    def test_get_room_by_guest_token(self):
        room = self.env['connect.livekit.room'].create({'name': 'Demo'})
        found = self.env['connect.livekit.room']._get_room_by_guest_token(
            room.sudo().guest_token)
        self.assertEqual(found, room)
        self.assertFalse(
            self.env['connect.livekit.room']._get_room_by_guest_token('nope'))

    def test_unlink_closes_active_room(self):
        room = self.env['connect.livekit.room'].create(
            {'name': 'Demo', 'state': 'active'})
        room_name = room.room_name
        with self.mock_api() as api:
            room.unlink()
        self.assertEqual(api.call_args.args[0], 'room.delete_room')
        self.assertEqual(api.call_args.args[1].room, room_name)

    def test_unsaved_room_has_no_public_url(self):
        room = self.env['connect.livekit.room'].new({'name': 'Demo'})
        self.assertFalse(room.public_url)

    def test_recreated_room_ignores_the_old_finish_event(self):
        room = self.env['connect.livekit.room'].create(
            {'name': 'Demo', 'state': 'active', 'sid': 'RM_old'})
        with self.mock_api(return_value=MagicMock(sid='RM_new')):
            room._ensure_livekit_room()
        self.assertEqual(room.sid, 'RM_new')
        finished = {'event': 'room_finished',
                    'room': {'name': room.room_name, 'sid': 'RM_old'}}
        self.env['connect.call']._on_livekit_webhook(finished)
        self.assertEqual(room.state, 'active')
        finished['room']['sid'] = 'RM_new'
        self.env['connect.call']._on_livekit_webhook(finished)
        self.assertEqual(room.state, 'finished')

    def test_close_keeps_room_open_when_livekit_refuses(self):
        room = self.env['connect.livekit.room'].create(
            {'name': 'Demo', 'state': 'active'})
        with self.mock_api(side_effect=ValidationError('refused')):
            with self.assertRaises(ValidationError):
                room.action_close()
        self.assertEqual(room.state, 'active')
        with self.mock_api(side_effect=LivekitNotFound('gone')):
            room.action_close()
        self.assertEqual(room.state, 'finished')
