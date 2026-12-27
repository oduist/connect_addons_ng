from unittest.mock import patch

from odoo.exceptions import AccessError, UserError
from odoo.tests import TransactionCase, new_test_user

LEG = 'adc66193-9a8b-47dc-9da2-5150d26db279'
PEER = '32712a45-a11b-42ca-8441-8c081b995bec'
KEY = 'b' * 32


class TestCoaching(TransactionCase):
    def setUp(self):
        super().setUp()
        owner = new_test_user(self.env, login='employee', groups='base.group_user,connect.group_user')
        employee = self.env['connect.user'].create({'user': owner.id, 'webrtc_enabled': True})
        self.channel = self.env['connect.channel'].with_user(owner)
        self.settings = self.env['connect.settings'].search([], limit=1)
        self.settings.write({'copilot_enabled': True, 'copilot_users': [(4, owner.id)],
                             'copilot_company_id': self.env.company.id, 'freeswitch_domain': 'fs.test',
                             'copilot_origin': 'https://coach.example.org', 'copilot_token': 'c' * 40})
        self.variables = {'verto_user': employee._get_verto_login() + '@fs.test', 'bridge_uuid': PEER}
        self.fs = self.startPatcher(patch.object(type(self.settings), 'freeswitch_api', side_effect=self.api))
        self.service = self.startPatcher(patch.object(type(self.channel), '_copilot_request',
                                                     return_value={'key': KEY, 'ticket': 'd' * 43}))

    def api(self, command, args):
        if command == 'uuid_getvar':
            return self.variables[args.split()[1]]
        return '+OK Success'

    def test_participant_consent_and_uuid(self):
        for leg, consent in [(LEG, False), (LEG, 'true'), (LEG + ' other', True)]:
            with self.assertRaises(AccessError):
                self.channel.copilot_start('freeswitch', leg, consent)
        self.fs.assert_not_called()
        self.variables['verto_user'] = 'another@fs.test'
        with self.assertRaises(AccessError):
            self.channel.copilot_start('freeswitch', LEG, True)
        self.service.assert_not_called()

    def test_session_and_transfer(self):
        handle = self.channel.copilot_start('freeswitch', LEG, True)
        self.assertNotIn('ticket', handle)
        self.assertIn('stereo 16k copilot_' + KEY + ' {} false false 16000', self.fs.call_args.args[1])
        self.service.return_value = {'state': 'live'}
        self.assertEqual(self.channel.copilot_session('freeswitch', LEG, handle), {'state': 'live'})
        with self.assertRaises(AccessError):
            self.channel.copilot_session('freeswitch', LEG, dict(handle, key='a' * 32))
        self.variables['bridge_uuid'] = '17c9dafe-a1d4-4412-b9b4-c9ff927bc274'
        with self.assertRaises(AccessError):
            self.channel.copilot_session('freeswitch', LEG, handle)
        self.assertEqual(self.service.call_args.args[1:], ('DELETE', KEY))
        self.fs.assert_called_with('uuid_audio_fork', LEG + ' stop copilot_' + KEY)

    def test_fork_failure_cancels_reservation(self):
        self.fs.side_effect = lambda cmd, args: self.api(cmd, args) if cmd == 'uuid_getvar' else '-ERR'
        with self.assertRaises(UserError):
            self.channel.copilot_start('freeswitch', LEG, True)
        self.assertEqual(self.service.call_args.args[1:], ('DELETE', KEY))

    def test_change_during_reservation_never_starts_media(self):
        def reserve(settings, method, **kwargs):
            self.variables['bridge_uuid'] = '17c9dafe-a1d4-4412-b9b4-c9ff927bc274'
            return {'key': KEY, 'ticket': 'd' * 43}

        self.service.side_effect = lambda *a, **kw: reserve(*a, **kw) if kw else None
        with self.assertRaises(AccessError):
            self.channel.copilot_start('freeswitch', LEG, True)
        self.assertFalse(any(' start ' in c.args[1] for c in self.fs.call_args_list))

    def test_stop_after_revocation_and_control_failure(self):
        handle = self.channel.copilot_start('freeswitch', LEG, True)
        self.settings.copilot_enabled = False
        self.service.side_effect = UserError('unreachable')
        self.fs.side_effect = None
        self.fs.return_value = False
        self.assertFalse(self.channel.copilot_session('freeswitch', LEG, handle, stop=True))
        self.fs.assert_called_with('uuid_audio_fork', LEG + ' stop copilot_' + KEY)
