import base64
import io
import wave

from odoo.exceptions import ValidationError
from odoo.tests import tagged

from .common import AsteriskTestCommon


def greeting():
    buffer = io.BytesIO()
    with wave.open(buffer, 'wb') as stream:
        stream.setparams((1, 2, 8000, 0, 'NONE', ''))
        stream.writeframes(bytes(1600))
    return base64.b64encode(buffer.getvalue())


@tagged('post_install', '-at_install', 'connect_asterisk')
class TestManagedRouting(AsteriskTestCommon):
    def setUp(self):
        super().setUp()
        self.s = self.Settings.sudo().search([], limit=1)
        self.s.asterisk_managed = True
        self.E = self.env['connect.asterisk.exten']
        self.R = self.env['connect.asterisk.route']
        self.trunk = self.env['connect.asterisk.trunk'].create(dict(name='Local', host='pbx.example'))
        self.employee = self.E.create(dict(name='Desk', number='101', user_id=self.connect_user.id))
        self.audio = self.env['connect.asterisk.sound'].create(dict(name='Welcome', audio=greeting()))

    def test_inbound_chain_requires_matching_successor(self):
        first = self.R.create(dict(name='First', trunk_id=self.trunk.id, target_id=self.employee.id,
                                   ring_timeout=4, greeting_id=self.audio.id, cascade=True))
        with self.assertRaises(ValidationError):
            self.s._pbx_snapshot()
        self.R.create(dict(name='Overflow', trunk_id=self.trunk.id, target_id=self.employee.id))
        spec = self.s._pbx_snapshot()[0]
        self.assertTrue(spec['routes'][0]['cascade'])
        self.assertEqual(spec['routes'][0]['timeout'], 4)
        self.assertIn(str(self.audio.id), spec['media'])
        first.ring_timeout = 3601
        with self.assertRaises(ValidationError):
            self.s._pbx_snapshot()

    def test_menu_choices_and_directory(self):
        room = self.E.create(dict(name='Conference', kind='conference', number='303'))
        ivr = self.E.create(dict(name='Greeting', kind='ivr', sound_id=self.audio.id, number='600',
                                 ivr_extensions=True, ivr_attempts=3,
                                 choice_ids=[(0, 0, dict(digit='0101', target_id=room.id))]))
        self.assertEqual(ivr._export()['choices'], {'0101': '303', '101': '101'})
        self.assertEqual(ivr._export()['attempts'], 3)
        self.employee.listed = False
        self.assertEqual(ivr._export()['choices'], {'0101': '303'})
        self.employee.listed = True
        ivr.choice_ids.digit = '101'
        with self.assertRaises(ValidationError):
            self.s._pbx_snapshot()
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            ivr.choice_ids.digit = '1*'
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            ivr.ivr_attempts = 11

    def test_greeting_is_not_talk_time(self):
        event = self._ami_event('Newchannel', 'greeting', 'PJSIP/provider-5-0001', caller='12025550123',
                                exten='123', event_time=1700010000)
        self.Channel._on_ami_new_channel(event)
        self.Channel._on_ami_var_set(dict(event, Variable='PBX_DEST', Value='greeting-1'))
        self.Channel._on_ami_new_state(dict(event, ChannelStateDesc='Up'))
        self.Channel._on_ami_hangup(dict(event, Cause='16', EventTime=1700010008))
        channel = self.Channel._asterisk_get('greeting')
        self.assertEqual(channel.call.status, 'no-answer')
        self.assertEqual(channel.duration, 0)

    def test_mobile_requires_employee_authorization_and_an_allowed_route(self):
        from odoo.exceptions import AccessError
        from odoo.tests import new_test_user

        user = new_test_user(self.env, login='mobile-owner', groups='connect.group_user')
        owner = self.env['connect.user'].create({'user': user.id})
        self.endpoint.connect_user_id = owner
        self.employee.user_id = owner
        route = self.R.create(dict(name='North', direction='out', prefix='+1', length=11,
                                   trunk_id=self.trunk.id, caller_id='+12025550199'))
        pref = self.env['connect.asterisk.forwarding'].create({
            'extension_id': self.employee.id}).with_user(user)
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            pref.write({'ring_mobile': True})
        self.employee.write(dict(mobile_number='+12025550123', mobile_route_id=route.id))
        self.assertTrue(pref.mobile_allowed)
        self.assertNotIn('mobile', self.s._pbx_snapshot()[0]['destinations'][0])
        with self.assertRaises(AccessError):
            self.employee.with_user(user).read(['mobile_number', 'mobile_route_id'])
        with self.assertRaises(AccessError):
            self.employee.with_user(user).write({'mobile_number': '+12025550000'})
        pref.write({'ring_mobile': True})
        data = self.s._pbx_snapshot()[0]['destinations'][0]['mobile']
        self.assertEqual(data, dict(number='+12025550123', route=0, timeout=20))
        for change in (dict(prefix='+44'), dict(length=10), dict(caller_id=False),
                       dict(active=False), dict(strip=12)):
            with self.assertRaises(ValidationError), self.env.cr.savepoint():
                route.write(change)
                self.s._pbx_snapshot()
        self.employee.mobile_number = '+12025550112'
        self.assertFalse(pref.ring_mobile)
        self.assertNotIn('mobile', self.s._pbx_snapshot()[0]['destinations'][0])

    def test_feature_codes_follow_acknowledgement(self):
        self.s.write(dict(asterisk_pickup_code='*85', asterisk_attended_transfer_sequence='*75',
                          asterisk_blind_code='#6', asterisk_disconnect_call_sequence='*06',
                          asterisk_park_number=8100, asterisk_park_slots=4, asterisk_park_seconds=25))
        self.employee.pickup_group = 12
        self.s.action_pbx_apply()
        self.assertEqual(self.s.asterisk_get_phone_settings()['attended_transfer_sequence'], '*7')
        self.s.asterisk_pbx_applied = self.s.asterisk_pbx_revision_id.id
        self.s.asterisk_attended_transfer_sequence = '*91'
        active = self.s.asterisk_get_phone_settings()
        self.assertEqual(active['attended_transfer_sequence'], '*75')
        self.assertEqual(active['disconnect_call_sequence'], '*06')
        self.assertFalse(self.Channel._on_ami_new_channel(self._ami_event('Newchannel', 'pickup', exten='*85')))
        self.assertEqual(self.s._pbx_snapshot()[0]['destinations'][0]['pickup_group'], 12)
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            self.employee.pickup_group = 64
        self.E.create(dict(name='Old slot', number='7001', kind='conference'))
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            self.E.create(dict(name='New slot', number='8104', kind='conference'))
        for change in (dict(asterisk_pickup_code='*43'), dict(asterisk_pickup_code='*9'),
                       dict(asterisk_blind_code='11'), dict(asterisk_park_number=100),
                       dict(asterisk_park_slots=101), dict(asterisk_park_seconds=0)):
            with self.assertRaises(ValidationError), self.env.cr.savepoint():
                self.s.write(change)
                self.s._pbx_snapshot()

    def test_validate_sound_before_publication(self):
        for data in (b'#EXTM3U' + bytes(128), base64.b64decode(greeting())[:-20]):
            with self.assertRaises(ValidationError), self.env.cr.savepoint():
                self.audio.audio = base64.b64encode(data)
        for header in (b'ID3', b'OggS', b'\x00\x00\x00\x1cftypM4A ', b'\xff\xf1'):
            data = base64.b64encode(header + bytes(120))
            self.audio.audio = data
            self.s.asterisk_pbx_music_id = self.audio
            self.assertEqual(self.s._pbx_snapshot()[0]['media'][str(self.audio.id)], data.decode())
