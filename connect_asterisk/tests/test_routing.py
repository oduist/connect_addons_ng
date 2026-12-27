import base64
import io
import json
import wave

from odoo.exceptions import AccessError, ValidationError
from odoo.tests import new_test_user, tagged
from odoo.addons.connect.compat import binary_content, binary_value

from ..models.routing_map import RouteMap
from .common import AsteriskTestCommon


def greeting():
    buffer = io.BytesIO()
    with wave.open(buffer, 'wb') as stream:
        stream.setparams((1, 2, 8000, 0, 'NONE', ''))
        stream.writeframes(bytes(1600))
    return binary_value(buffer.getvalue())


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

    def test_reassignment_resets_private_overrides_but_preserves_admin_routes(self):
        target = self.E.create(dict(name='Office', number='102', kind='conference'))
        route = self.R.create(dict(name='Mobile', direction='out', trunk_id=self.trunk.id,
                                   caller_id='+12025550199'))
        self.employee.write(dict(mobile_number='+12025550123', mobile_route_id=route.id,
                                 supervisor=True, coachable=True, fallback_id=target.id))
        pref = self.env['connect.asterisk.forwarding'].create(dict(
            extension_id=self.employee.id, ring_mobile=True, no_answer_id=target.id,
            busy_id=target.id, unavailable_id=target.id))
        self.employee.write({'user_id': self.connect_user.id, 'kind': 'user'})
        self.assertTrue(pref.ring_mobile and self.employee.coachable)
        other = new_test_user(self.env, login='next-owner', groups='base.group_user')
        self.employee.user_id = self.env['connect.user'].create({'user': other.id})
        self.assertFalse(pref.ring_mobile or pref.no_answer_id or pref.busy_id or pref.unavailable_id)
        self.assertFalse(self.employee.mobile_number or self.employee.mobile_route_id)
        self.assertFalse(self.employee.supervisor or self.employee.coachable)
        self.assertEqual(self.employee.fallback_id, target)
        self.assertFalse(self.connect_user.asterisk_exten_number)

    def test_reassignment_keeps_approvals_entered_for_the_new_owner(self):
        route = self.R.create(dict(name='Mobile', direction='out', trunk_id=self.trunk.id,
                                   caller_id='+12025550199'))
        self.employee.write(dict(mobile_number='+12025550123', mobile_route_id=route.id,
                                 supervisor=True, coachable=True))
        other = new_test_user(self.env, login='approved-owner', groups='base.group_user')
        self.employee.write(dict(user_id=self.env['connect.user'].create({'user': other.id}).id,
                                 mobile_number='+12025550188', mobile_route_id=route.id, coachable=True))
        self.assertEqual(self.employee.mobile_number, '+12025550188')
        self.assertEqual(self.employee.mobile_route_id, route)
        self.assertTrue(self.employee.coachable)
        self.assertFalse(self.employee.supervisor)

    def test_relinking_the_odoo_account_also_revokes_personal_approvals(self):
        target = self.E.create(dict(name='Office', number='102', kind='conference'))
        pref = self.env['connect.asterisk.forwarding'].create(dict(
            extension_id=self.employee.id, busy_id=target.id))
        self.employee.write(dict(supervisor=True, coachable=True))
        other = new_test_user(self.env, login='next-account', groups='base.group_user')
        self.connect_user.user = other
        self.assertFalse(pref.busy_id)
        self.assertFalse(self.employee.supervisor or self.employee.coachable)
        self.assertFalse(self.connect_user.asterisk_exten_number)

    def test_managed_directories_respect_listed_and_remove_obsolete_numbers(self):
        colleague = new_test_user(self.env, login='directory-caller', groups='base.group_user,connect.group_user')
        directory = self.env['connect.user'].with_user(colleague)
        self.assertEqual(directory.get_user_by_exten_number('101')['id'], self.connect_user.id)
        self.employee.listed = False
        for search in (directory.search_directory, directory.search_pbx_users):
            for query in ('101', self.connect_user.name):
                self.assertNotIn(self.connect_user.id, [row['id'] for row in search(query)])
        self.assertFalse(directory.get_user_by_exten_number('101'))
        self.employee.listed = True
        self.assertEqual(directory.search_pbx_users('101')[0]['id'], self.connect_user.id)
        self.employee.number = '109'
        self.s.action_pbx_apply()
        self.assertTrue(directory.get_user_by_exten_number('101'))
        self.s.asterisk_pbx_applied = self.s.asterisk_pbx_revision_id.id
        self.assertFalse(directory.get_user_by_exten_number('101'))
        self.assertEqual(directory.get_user_by_exten_number('109')['id'], self.connect_user.id)
        self.employee.unlink()
        self.assertFalse(directory.get_user_by_exten_number('109'))

    def test_external_pbx_keeps_independent_directory_numbers(self):
        self.s.asterisk_managed = False
        self.employee.listed = False
        self.assertTrue(self.env['connect.user'].with_user(self.odoo_user).search_pbx_users('101'))
        self.employee.unlink()
        self.assertEqual(self.connect_user.asterisk_exten_number, '101')

    def test_map_requires_admin_and_projects_only_the_selected_revision(self):
        admin = new_test_user(self.env, login='map-admin', groups='base.group_user,connect.group_admin')
        user = new_test_user(self.env, login='map-staff', groups='base.group_user,connect.group_user')
        with self.assertRaises(AccessError):
            self.R.with_user(user).routing_map('draft')
        routes = self.R.with_user(admin)
        self.trunk.write(dict(login='provider-user', password='provider-secret'))
        self.assertIsNone(routes.routing_map()['root'])
        self.R.create(dict(name='Desk', trunk_id=self.trunk.id, target_id=self.employee.id))
        room = self.E.create(dict(name='Conference', kind='conference', number='303', pin='551963'))
        self.employee.fallback_id = room
        self.s.action_pbx_apply()
        published = self.s.asterisk_pbx_revision_id
        self.s.asterisk_pbx_applied = published.id
        self.employee.fallback_id = False
        self.s.action_pbx_apply()
        report = routes.routing_map()
        self.assertTrue(report['pending'])
        self.assertEqual(report['revision'], published.id)
        self.assertIn('Conference', json.dumps(report))
        for value in ('provider-user', 'provider-secret', '551963', self.endpoint.asterisk_sip_password,
                      'password', 'snapshot'):
            self.assertNotIn(value, json.dumps(report))
        self.assertNotIn('Conference', json.dumps(routes.routing_map('draft')))
        self.employee.fallback_id = self.employee
        self.assertIn('problem', routes.routing_map('draft'))
        self.assertNotIn('problem', routes.routing_map())
        self.assertEqual(self.s.asterisk_pbx_applied, published.id)

    def test_map_shared_source_and_cascade(self):
        number = self.env['connect.asterisk.number'].create(dict(phone_number='+12025550123'))
        shared = self.trunk.create(dict(name='Shared', host='other.example', ingress_id=self.trunk.id))
        mailbox = self.E.create(dict(kind='mailbox', name='Messages', number='909', user_id=self.connect_user.id))
        self.employee.fallback_id = mailbox
        queue = self.E.create(dict(kind='queue', name='Team', number='700', member_ids=[(4, self.employee.id)],
                                   unavailable_id=mailbox.id))
        self.R.create(dict(name='First', number_id=number.id, trunk_id=shared.id, target_id=self.employee.id,
                           ring_timeout=4, greeting_id=self.audio.id, cascade=True))
        self.R.create(dict(name='All', trunk_id=self.trunk.id, target_id=queue.id))
        report = self.R.routing_map('draft')
        self.assertEqual(report['digits'], number.phone_number)
        self.assertEqual(len(report['providers']), 1)
        first = report['root']['children'][0]
        self.assertIn(('Provider', 'Shared'), first['details'])
        attempt = first['children'][0]
        self.assertEqual(attempt['caption'], 'Employee · 4 s')
        self.assertEqual([x['kind'] for x in attempt['children']], ['rule'])
        last = attempt['children'][0]['children'][0]
        self.assertEqual(last['number'], '700')
        self.assertEqual(last['children'][0]['number'], '909')
        for value in ('', '0012'):
            other = self.R.routing_map('draft', digits=value)
            self.assertEqual(other['root']['children'][0]['children'][0]['number'], '700')
        self.assertFalse(self.s._pbx_snapshot(include_media=False)[0]['media'])

    def test_map_schedule_and_menu(self):
        room = self.E.create(dict(name='Conference', kind='conference', number='303'))
        menu = self.E.create(dict(name='Menu', kind='ivr', sound_id=self.audio.id, number='600',
                                  ivr_extensions=True, ivr_attempts=3,
                                  choice_ids=[(0, 0, dict(digit='0101', target_id=room.id))]))
        self.R.create(dict(name='Entry', trunk_id=self.trunk.id, target_id=menu.id))
        spec = self.s._pbx_snapshot()[0]
        spec['routes'][0].update(closed='303', windows=[[10, 20]])
        graph = RouteMap(spec, {}, {})
        for epoch, active in ((9, False), (10, True), (19, True), (20, False)):
            graph.now = epoch
            opened, closed = graph.incoming(self.trunk.id, '')['children'][0]['children']
            self.assertEqual(closed['inactive'], active)
            self.assertEqual(opened['inactive'], not active)
            self.assertEqual([x['via'] for x in opened['children']], ['Key 0101', 'Key 101'])

    def test_map_dial_matching_and_backup(self):
        backup = self.trunk.create(dict(name='Backup', host='backup.example'))
        self.R.create(dict(name='Outbound', direction='out', prefix='+1', length=11,
                           strip=2, prepend='0', trunk_id=self.trunk.id, backup_id=backup.id))
        self.R.create(dict(name='Local', direction='out', trunk_id=self.trunk.id))

        def trace(n):
            return self.R.routing_map('draft', 'dial', digits=n)['root']

        self.assertEqual(trace('101')['kind'], 'user')
        for key in ('*8', '*43', '7000', '7001'):
            self.assertEqual(trace(key)['kind'], 'feature')
        self.assertEqual(trace('+123')['children'][0]['kind'], 'stop')
        self.assertEqual(trace('00123')['children'][0]['title'], 'Rule 2')
        primary = trace('+12025550123')['children'][0]['children'][0]
        self.assertEqual(primary['caption'], '02025550123')
        self.assertEqual(primary['children'][0]['title'], 'Backup')
        for value in ('123,4', '9999\n', '9' * 24, {}, ['1']):
            with self.assertRaises(ValidationError):
                trace(value)

    def test_map_mobile_privacy_and_limits(self):
        route = self.R.create(dict(name='Calls', direction='out', trunk_id=self.trunk.id,
                                   caller_id='+12025550123'))
        self.employee.write(dict(mobile_number='+12025550183', mobile_route_id=route.id))
        self.env['connect.asterisk.forwarding'].create(dict(extension_id=self.employee.id, ring_mobile=True))
        tree = self.R.routing_map('draft', 'dial', digits='101')['root']
        self.assertEqual(tree['children'][0]['kind'], 'mobile')
        self.assertNotIn('12025550183', json.dumps(tree))
        spec = self.s._pbx_snapshot()[0]
        spec['destinations'][0]['fallback'] = '101'
        tree = RouteMap(spec, {}, {}).dial('101')
        self.assertIn('truncated', json.dumps(tree))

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

    def test_application_editor_permissions_activation_and_restore(self):
        operator = new_test_user(self.env, login='desk-app-user', groups='base.group_user,connect.group_user')
        admin = new_test_user(self.env, login='desk-app-admin', groups='base.group_user,connect.group_admin')
        app = self.E.with_user(admin).create(dict(kind='application', number='650', name='Greeting',
            app_step_ids=[
                (0, 0, dict(operation='play', sound_id=self.audio.id, sequence=2)),
                (0, 0, dict(operation='prefix', value='+373', target_id=self.employee.id, sequence=1)),
                (0, 0, dict(operation='say', value='001', sequence=3)),
                (0, 0, dict(operation='wait', seconds=2, sequence=4)),
                (0, 0, dict(operation='music', seconds=5, sound_id=self.audio.id, sequence=5)),
                (0, 0, dict(operation='hangup', sequence=6)),
            ]))
        steps = app.app_step_ids.with_user(operator)
        for action in (lambda: steps.search([]), lambda: steps.read(['operation']), steps.unlink,
                       lambda: steps.create(dict(extension_id=app.id, operation='hangup')),
                       lambda: steps.write(dict(operation='hangup')), lambda: app.with_user(operator).read(['app_step_ids'])):
            with self.assertRaises(AccessError):
                action()
        self.assertEqual(app.with_user(operator).read(['number'])[0]['number'], '650')
        with self.assertRaises(ValidationError):
            self.s.action_pbx_apply()
        self.s.asterisk_pbx_capabilities = ['applications']
        self.s.action_pbx_apply()
        revision = self.s.asterisk_pbx_revision_id
        payload = json.loads(revision.snapshot)
        self.assertIn(str(self.audio.id), payload['media'])
        self.assertEqual([x['op'] for x in payload['destinations'][-1]['steps']],
                         ['prefix', 'play', 'say', 'wait', 'music', 'hangup'])
        tree = self.R.routing_map('draft', 'dial', digits='650')['root']
        self.assertEqual([n['kind'] for n in tree['children']], ['user', 'stop'])
        self.s.asterisk_pbx_capabilities = []
        with self.assertRaises(ValidationError):
            revision.action_restore()

    def test_application_validation_and_graph(self):
        app = self.E.create(dict(kind='application', number='655', name='Test'))
        Step = self.env['connect.asterisk.app.step']
        for bad in [dict(operation='play'), dict(operation='wait', seconds=61), dict(operation='say', value='+12'),
                    dict(operation='prefix', value='12\n', target_id=self.employee.id),
                    dict(operation='goto', target_id=app.id), dict(operation='goto')]:
            with self.assertRaises(ValidationError), self.env.cr.savepoint():
                Step.create(dict(bad, extension_id=app.id))
        with self.assertRaises(ValidationError):
            self.s._pbx_snapshot()
        waits = Step.create([dict(extension_id=app.id, operation='wait', seconds=60) for _ in range(3)])
        with self.assertRaises(ValidationError):
            self.s._pbx_snapshot()
        end = Step.create(dict(extension_id=app.id, operation='goto', target_id=self.employee.id, sequence=20))
        with self.assertRaises(ValidationError):
            self.s._pbx_snapshot()
        waits[0].unlink()
        self.s._pbx_snapshot()
        self.employee.busy_id = app
        with self.assertRaises(ValidationError):
            self.s._pbx_snapshot()
        self.employee.busy_id = False
        end.sequence = 1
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
                       dict(asterisk_disconnect_call_sequence='*2'), dict(asterisk_disconnect_call_sequence='*31'),
                       dict(asterisk_blind_code='11'), dict(asterisk_park_number=100),
                       dict(asterisk_park_slots=101), dict(asterisk_park_seconds=0)):
            with self.assertRaises(ValidationError), self.env.cr.savepoint():
                self.s.write(change)
                self.s._pbx_snapshot()

    def test_validate_sound_before_publication(self):
        for data in (b'#EXTM3U' + bytes(128), binary_content(greeting())[:-20]):
            with self.assertRaises(ValidationError), self.env.cr.savepoint():
                self.audio.audio = binary_value(data)
        for header in (b'ID3', b'OggS', b'\x00\x00\x00\x1cftypM4A ', b'\xff\xf1'):
            data = header + bytes(120)
            self.audio.audio = binary_value(data)
            self.s.asterisk_pbx_music_id = self.audio
            self.assertEqual(self.s._pbx_snapshot()[0]['media'][str(self.audio.id)], base64.b64encode(data).decode('ascii'))
