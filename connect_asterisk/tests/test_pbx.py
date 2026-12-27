from odoo.addons.connect import compat
from datetime import datetime
import json

from odoo.exceptions import AccessError, ValidationError
from odoo.tests import new_test_user, tagged
from odoo.addons.connect.compat import binary_value

from .common import AsteriskTestCommon


@tagged('post_install', '-at_install', 'connect_asterisk')
class TestOduistPBX(AsteriskTestCommon):
    def setUp(self):
        super().setUp()
        self.settings = self.Settings.sudo().search([], limit=1)
        self.Ext = self.env['connect.asterisk.exten']
        self.ext = self.Ext.create({'name': 'Alice', 'number': '101', 'user_id': self.connect_user.id})

    def test_two_replayed_calls_keep_their_original_local_days(self):
        self.settings.asterisk_managed = True
        # Midnight in Chisinau occurs at 22:00 UTC in January.
        times = [datetime(2025, 1, 25, 21, 59, 59), datetime(2025, 1, 25, 22, 0, 1)]
        calls = self.Call.with_context(tz='Europe/Chisinau')
        rows = calls.browse()
        for i, when in enumerate(times):
            stamp = (when - datetime(1970, 1, 1)).total_seconds()
            event = self._ami_event('Newchannel', 'replay-%s' % i, exten='102', event_time=stamp)
            self.Channel._on_ami_new_channel(event)
            self.Channel._on_ami_new_channel(dict(event, EventTime=stamp + 90))
            self.Channel._on_ami_hangup(dict(event, EventTime=stamp + 100, Cause='19'))
            call = self.Channel._asterisk_get(event['Uniqueid']).call
            self.assertEqual(call.started_at, when)
            self.assertNotEqual(call.started_at, call.create_date)
            rows |= call
        report = calls.call_dashboard(start='2025-01-25', end='2025-01-26')['current']
        self.assertEqual(len(report['days']), 2)
        self.assertEqual(len(rows), 2)
        for day, expected in zip(report['days'], rows):
            self.assertEqual(calls.search(day['period'] + [('id', 'in', rows.ids)]), expected)

    def test_invalid_start_time_uses_odoo_clock(self):
        for i, value in enumerate((None, True, 'invalid', -1, 10 ** 30, float('nan'))):
            event = self._ami_event('Newchannel', f'bad-start-{i}', exten='102', event_time=value)
            self.Channel._on_ami_new_channel(event)
            call = self.Channel._asterisk_get(event['Uniqueid']).call
            self.assertTrue(call)
            self.assertEqual(call.started_at, call.create_date)

    def test_selective_recording_policy(self):
        self.settings.asterisk_managed = True
        self.assertTrue(self.settings.asterisk_record_by_default)
        t = self.env['connect.asterisk.trunk'].create(dict(name='QA', host='sip.example.org',
                                                          recording_policy='always'))
        self.ext.recording_policy = 'never'
        self.settings.asterisk_record_by_default = False
        self.settings.action_pbx_preview()
        self.assertIn('101 — Never record', self.settings.asterisk_pbx_preview)
        self.assertIn(f'Provider {t.id} — Record', self.settings.asterisk_pbx_preview)
        self.settings.action_pbx_apply()
        snapshot = json.loads(self.settings.asterisk_pbx_revision_id.snapshot)
        self.assertFalse(snapshot['record_default'])
        self.assertEqual(snapshot['trunks'][0]['recording'], 'always')
        self.assertEqual(snapshot['destinations'][0]['recording'], 'never')
        self.settings.asterisk_recordings_enabled = False
        self.assertFalse(self.settings._pbx_snapshot()[0]['record'])

    def test_explicit_activation_and_restore(self):
        with self.assertRaises(ValidationError):
            self.settings.action_pbx_apply()
        self.assertNotIn('pbx_revision', self.settings._asterisk_get_agent_config())
        self.settings.asterisk_managed = True
        self.settings.action_pbx_apply()
        first = self.settings.asterisk_pbx_revision_id
        self.assertIn(f'#{first.id} ', first.display_name)
        self.ext.timeout = 9
        self.assertEqual(json.loads(first.snapshot)['destinations'][0]['timeout'], 25)
        self.settings.action_pbx_apply()
        self.assertEqual(json.loads(self.settings.asterisk_pbx_revision_id.snapshot)
                         ['destinations'][0]['timeout'], 9)
        first.action_restore()
        restored = self.settings.asterisk_pbx_revision_id
        self.assertGreater(restored.id, first.id)
        self.assertEqual(json.loads(restored.snapshot)['destinations'][0]['timeout'], 25)
        self.assertEqual(self.settings._asterisk_get_agent_config()['pbx_revision'], restored.id)

    def test_retired_mailbox_owner_cannot_return_on_restore_or_refresh(self):
        actor = new_test_user(self.env, login='mailbox-only', groups='base.group_user')
        user = self.env['connect.user'].create({'user': actor.id})
        box = self.Ext.create(dict(name='Back office', number='900', kind='mailbox', user_id=user.id))
        self.settings.asterisk_managed = True
        self.settings.action_pbx_apply()
        old = self.settings.asterisk_pbx_revision_id
        self.assertTrue(old._current_phones(json.loads(old.snapshot)))
        box.user_id = self.connect_user
        with self.assertRaisesRegex(ValidationError, 'mailbox owner'):
            old.action_restore()
        box.user_id = user
        actor.active = False
        old.calendar_ids = {'0': 1}
        with self.assertLogs('odoo.addons.connect_asterisk.models.pbx', 'WARNING'):
            old._cron_refresh()
        self.assertEqual(self.settings.asterisk_pbx_revision_id, old)
        with self.assertRaisesRegex(ValidationError, 'mailbox owner'):
            old.action_restore()

    def test_queue_and_route(self):
        self.settings.asterisk_managed = True
        q = self.Ext.create({'name': 'Sales', 'number': '700', 'kind': 'queue',
                             'member_ids': [(4, self.ext.id)]})
        trunk = self.env['connect.asterisk.trunk'].create({'name': 'Lab', 'host': 'pbx.example'})
        self.env['connect.asterisk.route'].create({
            'name': 'Default', 'trunk_id': trunk.id, 'target_id': q.id})
        self.settings.action_pbx_preview()
        self.assertNotIn(self.endpoint.sudo().asterisk_sip_password, self.settings.asterisk_pbx_preview)
        spec, _, _ = self.settings._pbx_snapshot()
        self.assertEqual(spec['routes'][0]['target'], '700')
        self.assertEqual(spec['destinations'][1]['members'], ['101'])

    def test_reject_loop_and_invalid_number(self):
        self.settings.asterisk_managed = True
        self.ext.fallback_id = self.ext
        with self.assertRaises(ValidationError):
            self.settings.action_pbx_apply()
        for number in ['7001', '123,4', '101\n', '12-3']:
            with self.assertRaises(ValidationError), self.env.cr.savepoint():
                self.ext.number = number

    def test_directory_and_privacy(self):
        employee = new_test_user(self.env, login='pbx-directory', groups='connect.group_user')
        self.settings.asterisk_managed = True
        self.settings.action_pbx_apply()
        directory = self.Ext.with_user(employee)
        self.assertEqual(directory.search([('id', '=', self.ext.id)]).number, '101')
        self.ext.listed = False
        self.assertFalse(directory.search([('id', '=', self.ext.id)]))
        with self.assertRaises(AccessError):
            self.settings.with_user(employee).action_pbx_apply()
        with self.assertRaises(AccessError):
            self.env['connect.asterisk.revision'].with_user(employee).search([])
        self.assertFalse(self.env['connect.asterisk.forwarding'].with_user(employee).search([]))

    def test_ivr_answer_is_not_a_conversation(self):
        self.settings.asterisk_managed = True
        event = dict(Uniqueid='ivr-leg', Linkedid='ivr-leg', Channel='PJSIP/provider-5-0001',
                     CallerIDNum='12025550123', Exten='123', EventTime=1700010000)
        self.Channel._on_ami_new_channel(event)
        self.Channel._on_ami_var_set(dict(event, Variable='PBX_DEST', Value='ivr-600'))
        self.Channel._on_ami_new_state(dict(event, ChannelStateDesc='Up'))
        self.Channel._on_ami_hangup(dict(event, Cause='16', EventTime=1700010008))
        channel = self.Channel._asterisk_get('ivr-leg')
        self.assertEqual(channel.call.status, 'canceled')
        self.assertEqual(channel.duration, 0)

    def test_mailbox_without_conversation_is_missed(self):
        self.settings.asterisk_managed = True
        event = self._ami_event('Newchannel', 'voicemail-leg', exten='800')
        self.Channel._on_ami_new_channel(event)
        self.Channel._on_ami_var_set(dict(event, Variable='PBX_DEST', Value='mailbox-800'))
        self.Channel._on_ami_new_state(dict(event, ChannelStateDesc='Up'))
        self.Channel._on_ami_hangup(dict(event, Cause='0', ChannelStateDesc='Up'))
        channel = self.Channel._asterisk_get('voicemail-leg')
        self.assertEqual(channel.call.status, 'no-answer')
        self.assertEqual(channel.duration, 0)

    def test_outgoing_placeholder_does_not_block_replay(self):
        for _ in range(2):
            self.Channel._on_ami_new_channel(dict(
                Uniqueid='phone', Linkedid='phone', Channel='PJSIP/101-0001',
                CallerIDNum='101', Exten='99123456789'))
            self.Channel._on_ami_new_channel(dict(
                Uniqueid='carrier', Linkedid='phone', Channel='PJSIP/provider-5-0002',
                CallerIDNum='<unknown>', Exten='s'))
        carrier = self.Channel._asterisk_get('carrier')
        self.assertEqual(carrier.called, '99123456789')
        self.assertEqual(carrier.call, self.Channel._asterisk_get('phone').call)

    def test_owner_access(self):
        employee = new_test_user(self.env, login='pbx-owner', groups='connect.group_user')
        owner = self.env['connect.user'].create({'user': employee.id})
        self.ext.user_id = owner
        public = self.Ext.create({'name': 'Public', 'number': '900', 'kind': 'conference'})
        private = self.Ext.create({
            'name': 'Private', 'number': '901', 'kind': 'conference', 'listed': False})
        forwarding = self.env['connect.asterisk.forwarding'].create({
            'extension_id': self.ext.id}).with_user(employee)
        forwarding.write({'busy_id': public.id})
        with self.assertRaises(AccessError):
            forwarding.write({'busy_id': private.id})
        with self.assertRaises(AccessError):
            forwarding.write({'extension_id': public.id})
        messages = self.env['connect.asterisk.voicemail'].create([
            {'owner_id': user.id, 'filename': f'{user.id}-demo.wav',
             'audio': binary_value(b'audio')}
            for user in [employee, self.odoo_user]])
        self.assertEqual(messages.with_user(employee).search(
            [('id', 'in', messages.ids)]).ids, messages[:1].ids)
        self.assertTrue(compat.has_access(messages[0].with_user(employee), 'read'))
        self.assertTrue(compat.has_access(public.with_user(employee), 'read'))
        messages[0].owner_id = self.odoo_user
        public.listed = False
        self.assertFalse(compat.has_access(messages[0].with_user(employee), 'read'))
        self.assertFalse(compat.has_access(public.with_user(employee), 'read'))

    def test_health_job_repairs_concurrent_uploads_after_final_event(self):
        self.settings.asterisk_managed = True
        sid = 'replay-with-hyphens-123'
        event = self._ami_event('Newchannel', sid, exten='222', event_time=1700150000)
        self.Channel._on_ami_new_channel(event)
        channel = self.Channel._asterisk_get(sid)
        # The upload transaction still sees a ringing channel. Its write
        # becomes visible only after Hangup has looked for pending audio.
        stale = channel._asterisk_recording_values()
        self.assertTrue(stale['asterisk_link_pending'])
        self.Channel._on_ami_new_state(dict(event, ChannelStateDesc='Up', EventTime=1700150001))
        self.Channel._on_ami_hangup(dict(event, Cause='16', EventTime=1700150011))
        records = self.env['connect.recording'].create([
            dict(source='asterisk', call_sid='missing', asterisk_link_pending=True),
            dict(stale, source='asterisk', call_sid=sid),
            dict(source='asterisk', call_sid=sid, asterisk_link_pending=True),
        ])
        mail = self.env['connect.asterisk.voicemail'].create({
            'owner_id': self.odoo_user.id, 'filename': f'{self.odoo_user.id}-{sid}.wav',
            'audio': binary_value(b'audio')})
        self.Channel._asterisk_reconcile_media(limit=1)
        self.assertEqual(mail.call_id, channel.call)
        self.assertTrue(records[0].asterisk_link_pending)
        for record in records[1:]:
            self.assertEqual(record.call, channel.call)
            self.assertEqual(record.channel, channel)
            self.assertEqual(record.duration, channel.duration)
            self.assertFalse(record.asterisk_link_pending)

    def test_calendar_refresh_preserves_published_routing(self):
        self.settings.asterisk_managed = True
        closed = self.Ext.create({'name': 'Evening', 'number': '902', 'kind': 'conference'})
        schedule = self.env['connect.schedule'].create({
            'name': 'Office', 'calendar_id': self.env.company.resource_calendar_id.id})
        trunk = self.env['connect.asterisk.trunk'].create({'name': 'Lab', 'host': 'pbx.example'})
        route = self.env['connect.asterisk.route'].create({
            'name': 'Schedule', 'trunk_id': trunk.id, 'target_id': self.ext.id,
            'schedule_id': schedule.id, 'closed_id': closed.id})
        self.settings.action_pbx_apply()
        before = self.settings.asterisk_pbx_revision_id
        route.target_id = closed
        self.env['connect.asterisk.revision']._cron_refresh()
        after = self.settings.asterisk_pbx_revision_id
        self.assertGreater(after.id, before.id)
        exported = json.loads(after.snapshot)['routes'][0]
        self.assertTrue(exported['windows'])
        self.assertEqual(exported['target'], '101')
        self.assertEqual(exported['closed'], '902')
        # A restore must not bring back windows that ended weeks ago.
        spec = json.loads(before.snapshot)
        spec['routes'][0]['windows'] = [[1700000000, 1700003600]]
        before.snapshot = json.dumps(spec)
        before.action_restore()
        restored = json.loads(self.settings.asterisk_pbx_revision_id.snapshot)['routes'][0]
        self.assertEqual(restored['windows'], exported['windows'])
        self.assertEqual(restored['target'], '101')

    def test_pickup_keeps_the_original_call(self):
        self.settings.asterisk_managed = True
        self.settings.action_pbx_apply()
        self.settings.asterisk_pbx_applied = self.settings.asterisk_pbx_revision_id.id
        first = self.settings.asterisk_pbx_applied
        self.settings.asterisk_pickup_code = '*85'
        self.settings.action_pbx_apply()
        second = self.settings.asterisk_pbx_revision_id.id
        # A pickup under the new plan can arrive before the first status report.
        self.assertFalse(self.Channel._on_ami_new_channel(self._ami_event(
            'Newchannel', 'early', exten='*85', PBXRevision=second)))
        self.settings.asterisk_pbx_applied = second
        # Replay the original call after confirmation of the new code.
        root = self._ami_event('Newchannel', 'incoming', channel='PJSIP/provider-3-001',
                               caller='12025550123', exten='5551237', PBXRevision=first)
        self.Channel._on_ami_new_channel(root)
        original = self.Channel._asterisk_get('incoming').call
        phone = self._ami_event('Newchannel', 'picking', exten='*8', PBXRevision=first,
                                event_time=root['EventTime'] + 4)
        self.assertFalse(self.Channel._on_ami_new_channel(phone))
        self.Channel._on_ami_new_state(dict(phone, ChannelStateDesc='Up'))
        pickup = dict(phone, Event='Pickup', TargetLinkedid='incoming')
        for _ in range(2):
            self.Channel._on_ami_pickup(pickup)
        self.Channel._on_ami_new_state(dict(root, ChannelStateDesc='Up', EventTime=phone['EventTime']))
        self.Channel._on_ami_hangup(dict(phone, Cause='16', EventTime=phone['EventTime'] + 6))
        self.Channel._on_ami_hangup(dict(root, Cause='16', EventTime=phone['EventTime'] + 6))
        leg = self.Channel._asterisk_get('picking')
        self.assertEqual(leg.call, original)
        self.assertEqual(leg.called_pbx_user, self.connect_user)
        self.assertEqual(original.status, 'completed')
        self.assertEqual(original.duration, 6)
        self.assertEqual(len(original.channels), 2)

    def test_attended_transfer_keeps_call_active(self):
        self.settings.asterisk_managed = True
        first = self._ami_event('Newchannel', 'origin', exten='102', event_time=1700000000)
        second = self._ami_event('Newchannel', 'desk', channel='PJSIP/102-0002',
                                 linkedid='origin', exten='102')
        third = self._ami_event('Newchannel', 'consult', channel='PJSIP/provider-3-0003',
                                linkedid='origin', exten='s')
        for leg, start in [(first, 1), (second, 1), (third, 5)]:
            self.Channel._on_ami_new_channel(leg)
            self.Channel._on_ami_new_state(dict(leg, ChannelStateDesc='Up', EventTime=1700000000 + start))
        root = self.Channel._asterisk_get('origin')
        self.Channel._on_ami_hangup(dict(first, Cause='16', EventTime=1700000007))
        self.assertTrue(root.asterisk_transferred_at)
        self.assertEqual(root.call.status, 'in-progress')
        self.Channel._on_ami_hangup(dict(second, Cause='16', EventTime=1700000021))
        self.assertEqual(root.call.status, 'in-progress')
        self.Channel._on_ami_hangup(dict(third, Cause='16', EventTime=1700000021))
        self.assertEqual(len(root.call.channels), 3)
        self.assertEqual(root.call.status, 'completed')
        self.assertEqual(root.call.duration, 20)
