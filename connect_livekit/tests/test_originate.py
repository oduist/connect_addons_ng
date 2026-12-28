from unittest.mock import MagicMock

from odoo.tests import tagged
from odoo.exceptions import ValidationError

from .common import LivekitTestCommon


@tagged('at_install', '-post_install')
class TestLivekitOriginate(LivekitTestCommon):

    def setUp(self):
        super().setUp()
        self.trunk = self._create_trunk(outbound_trunk_sid='ST_out')
        self.callerid = self.env['connect.livekit.outgoing_callerid'].create({
            'friendly_name': 'Main',
            'number': '+15550000001',
            'trunk': self.trunk.id,
            'is_default': True,
        })
        self.admin_user.connect_user.originate_provider = 'livekit'
        self.connect_user.livekit_client_enabled = True

    def test_disabled_phone_does_not_dial_carrier(self):
        self.connect_user.livekit_client_enabled = False
        with self.mock_api() as api:
            with self.assertRaises(ValidationError):
                self.settings.originate_call('+15559998877', user=self.admin_user)
        api.assert_not_called()

    def test_widget_dial_returns_room_and_preserves_number_on_join(self):
        sent = []
        with self.mock_api(
                return_value=MagicMock(sip_call_id='CALL_widget')):
            with self._capture_bus(sent):
                payload = self.settings.originate_call(
                    '+15559998877', user=self.admin_user, livekit_web_phone=True)
            self.assertFalse(any(c == 'connect_livekit.call' for _, c, _ in sent))
            room = payload['room_name']
            self.env['connect.call']._on_livekit_webhook({
                'event': 'participant_joined', 'room': {'name': room},
                'participant': {'sid': 'PA_browser',
                                'identity': 'user-{}'.format(self.connect_user.id)},
            })
        call = self.env['connect.call'].search([('livekit_room_name', '=', room)])
        self.assertEqual(len(call.channels), 2)
        self.assertEqual(call.called, '+15559998877')
        self.assertEqual(call.direction, 'outgoing')

    def test_originate_creates_channel_and_bus_push(self):
        # sip.create_sip_participant returns an object with sip_call_id.
        def _api(path, request=None):
            if path == 'sip.create_sip_participant':
                return MagicMock(sip_call_id='CALL_out')
            return MagicMock()

        sent = []
        with self.mock_api(side_effect=_api):
            with self._capture_bus(sent):
                self.env['connect.settings'].originate_call(
                    '+15559998877', user=self.admin_user)
        channel = self.env['connect.channel'].search(
            [('sid', '=', 'CALL_out')])
        self.assertTrue(channel)
        self.assertTrue(channel.call)
        self.assertEqual(
            channel.call.livekit_room_name, sent[0][2]['room_name'])
        self.assertEqual(channel.call.caller_user, self.admin_user)
        self.assertEqual(channel.technical_direction, 'outbound-api')
        self.assertEqual(channel.caller, '+15550000001')
        self.assertEqual(channel.called, '+15559998877')
        self.assertTrue(any(
            p.get('action') == 'join' for _, _, p in sent))

    def test_failure_after_dialing_ends_the_carrier_leg(self):
        rooms = []

        def _api(path, request):
            if path == 'room.create_room':
                rooms.append(request.name)
            if path == 'sip.create_sip_participant':
                # The server may still dial after a client timeout.
                raise ValidationError('Cannot reach the LiveKit server')
            return MagicMock()

        with self.mock_api(side_effect=_api):
            with self.assertRaises(ValidationError):
                self.settings.originate_call(
                    '+15559998877', user=self.admin_user)
        self.assertFalse(self.env['connect.call'].search(
            [('livekit_room_name', '=', rooms[0])]))
        undone = self.run_livekit_rollback()
        self.assertEqual([(path, request.room) for path, request in undone],
                         [('room.delete_room', rooms[0])])

    def test_originate_validates_the_number(self):
        with self.mock_api(
                return_value=MagicMock(sip_call_id='CALL_fmt')) as api:
            for number in (False, '', '+1555123 ext. 4'):
                with self.assertRaises(ValidationError):
                    self.settings.originate_call(number, user=self.admin_user)
            api.assert_not_called()
            self.settings.originate_call(
                '+1 (555) 999.88-77', user=self.admin_user)
            self.assertEqual(api.call_args.args[1].sip_call_to, '+15559998877')

    def test_originate_reuses_webhook_created_call(self):
        def _api(path, request=None):
            if path == 'sip.create_sip_participant':
                call = self.env['connect.call'].sudo().create({
                    'livekit_room_name': request.room_name,
                    'called': request.sip_call_to,
                    'caller': request.sip_number,
                    'status': 'in-progress',
                    'direction': 'outgoing',
                })
                self.env['connect.channel'].sudo().create({
                    'sid': 'CALL_race',
                    'call': call.id,
                    'technical_direction': 'outbound-api',
                    'status': 'in-progress',
                })
                return MagicMock(sip_call_id='CALL_race')
            return MagicMock()

        with self.mock_api(side_effect=_api):
            self.env['connect.settings'].originate_call(
                '+15559998877', user=self.admin_user)
        channels = self.env['connect.channel'].search(
            [('sid', '=', 'CALL_race')])
        calls = self.env['connect.call'].search([
            ('livekit_room_name', '=', channels.call.livekit_room_name)])
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(channels), 1)
        self.assertEqual(calls.caller_user, self.admin_user)

    def _capture_bus(self, sink):
        from contextlib import contextmanager
        from unittest.mock import patch

        @contextmanager
        def _cm():
            orig = type(self.env['bus.bus'])._sendone

            def _spy(self2, target, channel, message):
                sink.append((target, channel, message))
                return orig(self2, target, channel, message)

            with patch.object(
                    type(self.env['bus.bus']), '_sendone', _spy):
                yield
        return _cm()
