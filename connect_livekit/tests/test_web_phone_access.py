from odoo.exceptions import AccessError, ValidationError
from odoo.tests import new_test_user, tagged

from .common import LivekitTestCommon


@tagged('at_install', '-post_install')
class TestLivekitWebPhoneAccess(LivekitTestCommon):
    """The web phone RPCs are reachable by every internal user.

    get_livekit_phone_config is called from JS on every web client load, so
    it must answer neutrally for a user outside the Connect groups rather
    than doing the connect.user lookup. The token/hangup calls have to give
    a definite answer, so those refuse explicitly.
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.plain_user = new_test_user(
            cls.env, login='lk_plain', groups='base.group_user')

    def test_phone_config_is_neutral_for_plain_user(self):
        config = self.env['connect.user'].with_user(
            self.plain_user).get_livekit_phone_config()
        self.assertEqual(config, {})

    def test_token_rotation_requires_admin(self):
        agent = self._create_agent()
        with self.assertRaises(AccessError):
            agent.with_user(self.plain_user).action_rotate_tool_token()
        with self.assertRaises(AccessError):
            self.settings.with_user(self.plain_user).action_generate_livekit_agent_token()

    def test_privileged_helpers_are_not_public_rpc_methods(self):
        for model, method in (
                ('connect.settings', 'livekit_create_token'),
                ('connect.settings', 'livekit_api_call'),
                ('connect.call', 'on_livekit_webhook'),
                ('connect.channel', 'livekit_process_event'),
                ('connect.recording', 'livekit_store_recording_file'),
                ('connect.recording', 'on_livekit_egress'),
                ('connect.call', 'livekit_apply_agent_transcript')):
            self.assertFalse(hasattr(self.env[model], method), method)

    def test_phone_cannot_join_or_close_a_meeting_by_room_name(self):
        room = self.env['connect.livekit.room'].create({'name': 'Private'})
        self.connect_user.livekit_client_enabled = True
        phone = self.env['connect.user'].with_user(self.admin_user)
        with self.assertRaises(ValidationError):
            phone.get_livekit_room_token(room.room_name)
        with self.assertRaises(ValidationError):
            phone.livekit_hangup_room(room.room_name)

    def test_room_token_refused_for_plain_user(self):
        with self.assertRaises(ValidationError):
            self.env['connect.user'].with_user(
                self.plain_user).get_livekit_room_token('some-room')

    def test_hangup_refused_for_plain_user(self):
        with self.assertRaises(ValidationError):
            self.env['connect.user'].with_user(
                self.plain_user).livekit_hangup_room('some-room')

    def test_phone_config_still_served_to_connect_user(self):
        """The guard must not lock out the users the widget is meant for."""
        self.connect_user.sudo().livekit_client_enabled = True
        config = self.env['connect.user'].with_user(
            self.admin_user).get_livekit_phone_config()
        self.assertTrue(config.get('enabled'))
        self.assertEqual(config.get('ws_url'), 'ws://livekit:7880')

    def test_hangup_reports_a_refused_room_close(self):
        self.env['connect.call'].create({
            'direction': 'outgoing', 'status': 'in-progress',
            'caller_user': self.admin_user.id,
            'livekit_room_name': 'out-refused'})
        phone = self.env['connect.user'].with_user(self.admin_user)
        with self.mock_api(side_effect=ValidationError('refused')):
            with self.assertRaises(ValidationError):
                phone.livekit_hangup_room('out-refused')
