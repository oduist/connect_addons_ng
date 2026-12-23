# -*- coding: utf-8 -*-
"""Web phone configuration (get_sip_user_config) tests."""
import time
from odoo.exceptions import ValidationError
from odoo.tests import tagged, new_test_user

from .common import AsteriskTestCommon


@tagged('post_install', '-at_install', 'connect_asterisk')
class TestPhoneConfig(AsteriskTestCommon):

    def test_archived_odoo_account_cannot_be_republished_or_restored(self):
        s = self._activate_phone()
        rev = s.asterisk_pbx_revision_id
        self.odoo_user.active = False
        self.assertTrue(self.connect_user.active)
        with self.assertRaisesRegex(ValidationError, 'active user'):
            s._pbx_snapshot()
        with self.assertRaisesRegex(ValidationError, 'retired'):
            rev.action_restore()

    def test_replayed_device_and_number_from_before_confirmation_do_not_change_owner(self):
        s = self._activate_phone()
        first = s.asterisk_pbx_applied
        other = new_test_user(self.env, login='pending-phone-owner', groups='base.group_user')
        self.connect_user.user = other
        s.action_pbx_apply()
        before = time.time()
        s.asterisk_pbx_applied = s.asterisk_pbx_revision_id.id
        # A later publication of the same binding must preserve the cutoff.
        s.action_pbx_apply()
        s.asterisk_pbx_applied = s.asterisk_pbx_revision_id.id
        self.assertFalse(self.endpoint._applied_phone_plan(event_time=before))
        event = self._ami_event('Newchannel', 'late-old', exten='101', event_time=before)
        self.Channel._on_ami_new_channel(event)
        leg = self.Channel._asterisk_get('late-old')
        self.assertFalse(leg.called_user or leg.caller_user)
        self.assertNotIn(other, leg.call.called_users)
        ahead = dict(event, Uniqueid='fast-clock', Linkedid='fast-clock',
                     PBXRevision=first, EventTime=before + 30)
        self.Channel._on_ami_new_channel(ahead)
        self.assertFalse(self.Channel._asterisk_get('fast-clock').caller_user)
        self.Channel._on_ami_new_channel(dict(event, Uniqueid='new-owner', Linkedid='new-owner',
                                               EventTime=time.time() + 2))
        self.assertEqual(self.Channel._asterisk_get('new-owner').caller_user, other)

    def test_managed_numbers_do_not_resolve_on_another_providers_channels(self):
        self._activate_phone()
        for field in ('called', 'caller'):
            params = {'sid': 'external-' + field, 'caller': '205', 'called': '205',
                      'technical_direction': 'inbound', 'status': 'completed'}
            params[field] = '101'
            channel = self.Channel.process_channel_event(params)
            self.Call.process_call_event(channel)
            self.assertFalse(channel.called_user or channel.caller_user)
            self.assertNotIn(self.odoo_user, channel.call.called_users)
            self.assertNotEqual(channel.call.answered_user, self.odoo_user)

    def test_events_before_status_use_their_own_revision_when_numbers_swap(self):
        E = self.env['connect.asterisk.exten']
        self.endpoint.asterisk_channel = 'PJSIP/deskA'
        employees = {}
        for login, number in [('deskB', '102'), ('deskC', '103')]:
            actor = new_test_user(self.env, login=login, groups='base.group_user')
            user = self.env['connect.user'].create({'user': actor.id, 'originate_provider': 'asterisk'})
            employees[login] = E.create(dict(name=login, number=number, user_id=user.id))
            self.env['connect.asterisk.endpoint'].create({
                'name': login, 'connect_user_id': user.id, 'asterisk_channel': 'PJSIP/' + login,
                'asterisk_sip_transport': 'udp'})
        settings = self._activate_phone()
        a = E.search([('user_id', '=', self.connect_user.id)])
        for ext, number in [(a, '999'), (employees['deskB'], '101'), (a, '102')]:
            ext.number = number
            ext.flush_recordset(['number'])
        settings.action_pbx_apply()
        current = settings.asterisk_pbx_revision_id.id
        self.assertNotEqual(current, settings.asterisk_pbx_applied)
        for sid, attrs in [('switching', {'PBXRevision': 0}), ('legacy', {}), ('missing', {'PBXRevision': 2147483647})]:
            self.Channel._on_ami_new_channel(self._ami_event(
                'Newchannel', sid, channel='PJSIP/deskC-01', caller='103', exten='101', **attrs))
            self.assertFalse(self.Channel._asterisk_get(sid).called_user)
        event = self._ami_event('Newchannel', 'direct', channel='PJSIP/deskC-01',
                                caller='103', exten='101', PBXRevision=current)
        self.Channel._on_ami_new_channel(event)
        self.Settings.with_user(employees['deskC'].user_id.user).originate_call('101')
        self.env.cr.postcommit.clear()
        queued = self.Channel.search([('called', '=', '101'), ('status', '=', 'queued')])
        self.assertFalse(queued.called_user)
        self.Channel._on_ami_new_channel(dict(event, Uniqueid=queued.sid, Linkedid=queued.sid))
        for root in (self.Channel._asterisk_get('direct'), queued):
            child = self._ami_event('Newchannel', root.sid + '-answer', channel='PJSIP/deskB-01',
                                    linkedid=root.sid, exten='s', PBXRevision=current)
            self.Channel._on_ami_new_channel(child)
            leg = self.Channel._asterisk_get(child['Uniqueid'])
            self.assertEqual(leg.called, '101')
            self.assertEqual(leg.called_user, employees['deskB'].user_id.user)
            self.assertEqual(root.called_user, leg.called_user)
            self.assertNotIn(self.odoo_user, root.call.called_users)
            self.assertFalse(self.Call.with_user(self.odoo_user).search([('id', '=', root.call.id)]))
        settings.asterisk_pbx_applied = current
        self.assertNotIn(self.odoo_user, queued.call.called_users)

    def test_directory_tracks_only_confirmed_numbers_including_rollback(self):
        E = self.env['connect.asterisk.exten']
        self.endpoint.asterisk_channel = 'PJSIP/deskA'
        other = new_test_user(self.env, login='desk-b', groups='base.group_user')
        second = self.env['connect.user'].create({'user': other.id})
        b = E.create(dict(name='Bob', number='102', user_id=second.id))
        self.env['connect.asterisk.endpoint'].create({
            'name': 'Bob', 'connect_user_id': second.id, 'asterisk_channel': 'PJSIP/deskB',
            'asterisk_sip_transport': 'udp'})
        s = self._activate_phone()
        old = s.asterisk_pbx_revision_id
        a = E.search([('user_id', '=', self.connect_user.id)])
        a.number = '999'
        a.flush_recordset(['number'])
        b.number = '101'
        b.flush_recordset(['number'])
        a.number = '102'
        s.action_pbx_apply()
        directory = self.env['connect.user'].with_user(other)

        def check(number):
            self.assertEqual(directory.get_user_by_exten_number(number)['id'], self.connect_user.id)
            self.assertEqual(directory.search_pbx_users(number)[0]['id'], self.connect_user.id)
            self.assertEqual(directory.search_directory(self.connect_user.name)[0]['exten_number'], number)

        check('101')
        s.asterisk_pbx_applied = s.asterisk_pbx_revision_id.id
        check('102')
        old.action_restore()
        check('102')
        s.asterisk_pbx_applied = s.asterisk_pbx_revision_id.id
        check('101')
        leg = self._ami_event('Newchannel', 'restored-leg', channel='PJSIP/deskA-001',
                              linkedid='root', exten='s')
        self.Channel._on_ami_new_channel(leg)
        self.assertEqual(self.Channel._asterisk_get('restored-leg').called, '101')

    def test_root_upload_waits_for_the_answering_leg_to_finish(self):
        self._activate_phone()
        root = self._ami_event('Newchannel', 'provider-root', channel='PJSIP/provider-5-00000001',
                               caller='+12025550123', exten='888')
        leg = self._ami_event('Newchannel', 'desk-end', caller='+12025550123', exten='101',
                              linkedid='provider-root')
        for event in (root, leg):
            self.Channel._on_ami_new_channel(event)
            self.Channel._on_ami_new_state(dict(event, ChannelStateDesc='Up'))
        self.Channel._on_ami_hangup(dict(root, Cause='16', EventTime=root['EventTime'] + 10))
        stale = self.Channel._asterisk_get('provider-root')._asterisk_recording_values()
        self.assertTrue(stale['asterisk_link_pending'])
        self.Channel._on_ami_hangup(dict(leg, Cause='16', EventTime=leg['EventTime'] + 10))
        audio = self.env['connect.recording'].create(dict(stale, source='asterisk', call_sid='provider-root'))
        self.Channel._asterisk_reconcile_media()
        self.assertEqual(audio.called_user, self.odoo_user)
        self.assertFalse(audio.asterisk_link_pending)

    def test_incoming_whole_call_audio_remains_private_after_transfer_and_lost_up(self):
        self._whole_call_transfer('lost-up')

    def test_upgrade_with_only_a_root_recording_and_two_answers(self):
        self._whole_call_transfer('upgrade')

    def test_synthetic_first_hangup_does_not_grant_the_last_employee_the_entire_wav(self):
        self._whole_call_transfer('unknown')

    def test_whole_recording_spanning_an_unseen_ami_interval_is_private(self):
        self._whole_call_transfer('interrupted')

    def _whole_call_transfer(self, scenario):
        employee = new_test_user(self.env, login='next-owner', groups='base.group_user')
        owner = self.env['connect.user'].create({'user': employee.id})
        self.env['connect.asterisk.exten'].create(dict(name='Next', number='102', user_id=owner.id))
        self.env['connect.asterisk.endpoint'].create({
            'name': 'Next', 'connect_user_id': owner.id, 'asterisk_channel': 'PJSIP/102',
            'asterisk_sip_transport': 'udp'})
        self._activate_phone()
        root = self._ami_event('Newchannel', 'outside', channel='PJSIP/provider-5-0001', caller='+12025550123')
        first = self._ami_event('Newchannel', 'one', linkedid='outside')
        last = self._ami_event('Newchannel', 'two', channel='PJSIP/102-0001', linkedid='outside')
        for event in (root, first, last):
            if event is first and scenario == 'interrupted':
                continue
            self.Channel._on_ami_new_channel(event)
            if event is first and scenario == 'unknown':
                self.Channel._on_ami_hangup(dict(event, Cause='16', ChannelStateDesc='Unknown',
                                                 **{'Cause-txt': 'agent-reconciled'}))
                continue
            if event is not last or scenario != 'lost-up':
                self.Channel._on_ami_new_state(dict(event, ChannelStateDesc='Up'))
            if event is not root:
                self.Channel._on_ami_hangup(dict(event, Cause='16', ChannelStateDesc='Up'))
        self.Channel._on_ami_hangup(dict(root, Cause='16', ChannelStateDesc='Up',
                                         PBXInterrupted=scenario == 'interrupted'))
        origin = self.Channel._asterisk_get('outside')
        self.assertEqual(origin.call.answered_user, employee)
        Recording = self.env['connect.recording']
        if scenario == 'upgrade':
            origin.call.channels.asterisk_after_transfer = False
            wav = Recording.create({'channel': origin.id, 'call': origin.call.id, 'call_sid': 'outside',
                                    'source': 'asterisk', 'called_user': employee.id, 'transcript': 'Private A'})
            Recording._backfill_asterisk_recording_scope()
        else:
            wav = Recording.create(dict(origin._asterisk_recording_values(), source='asterisk', call_sid='outside'))
            wav.transcript = 'Private A'
        self.assertFalse(wav.called_user)
        if scenario in ('interrupted', 'unknown'):
            self.assertEqual(wav.asterisk_scope, 'private')
        self.assertFalse(Recording.with_user(employee).search([('id', '=', wav.id)]))
        self.assertFalse(wav.call.with_user(employee).transcript)
        self.assertEqual(wav.transcript, 'Private A')

    def test_transfer_does_not_assign_a_provider_recording_to_the_later_employee(self):
        employee = new_test_user(self.env, login='late-answer', groups='base.group_user')
        owner = self.env['connect.user'].create({'user': employee.id})
        self.env['connect.asterisk.exten'].create(dict(name='Answer', number='102', user_id=owner.id))
        self.env['connect.asterisk.endpoint'].create({
            'name': 'Answer', 'connect_user_id': owner.id, 'asterisk_channel': 'PJSIP/102',
            'asterisk_sip_transport': 'udp'})
        self._activate_phone()
        first = self._ami_event('Newchannel', 'desk', exten='+12025550123')
        trunk = self._ami_event('Newchannel', 'outside', channel='PJSIP/provider-3-01', linkedid='desk')
        last = self._ami_event('Newchannel', 'later', channel='PJSIP/102-01', linkedid='desk')
        for event in (first, trunk, last):
            self.Channel._on_ami_new_channel(event)
            self.Channel._on_ami_new_state(dict(event, ChannelStateDesc='Up'))
        for event in (first, trunk):
            self.Channel._on_ami_hangup(dict(event, Cause='16', EventTime=first['EventTime'] + 15))
        provider = self.Channel._asterisk_get('outside')
        Recording = self.env['connect.recording']
        early = Recording.create(dict(provider._asterisk_recording_values(), source='asterisk', call_sid='outside'))
        self.Channel._on_ami_hangup(dict(last, Cause='16', EventTime=first['EventTime'] + 16))
        self.assertEqual(provider.call.answered_user, employee)
        late = Recording.create(dict(provider._asterisk_recording_values(), source='asterisk', call_sid='outside'))
        self.assertFalse(early.called_user or late.called_user)
        self.assertFalse(Recording.with_user(employee).search([('id', 'in', (early | late).ids)]))

    def test_blind_transferor_cannot_play_the_new_conversation(self):
        self._blind_transfer('normal')

    def test_blind_transfer_reconciled_hangup_after_new_answer(self):
        self._blind_transfer('reconciled')

    def test_blind_transfer_missing_up_restricts_original_caller(self):
        self._blind_transfer('lost-up')

    def test_upgrade_preserves_audio_but_restricts_ambiguous_transfers(self):
        self._blind_transfer('upgrade')

    def _blind_transfer(self, scenario):
        employee = new_test_user(self.env, login='blind-answer', groups='base.group_user')
        owner = self.env['connect.user'].create({'user': employee.id})
        self.env['connect.asterisk.exten'].create(dict(name='Answer', number='102', user_id=owner.id))
        self.env['connect.asterisk.endpoint'].create({
            'name': 'Answer', 'connect_user_id': owner.id, 'asterisk_channel': 'PJSIP/102',
            'asterisk_sip_transport': 'udp'})
        self._activate_phone()
        root = self._ami_event('Newchannel', 'origin', exten='+12025550123')
        trunk = self._ami_event('Newchannel', 'provider', channel='PJSIP/provider-3-01', linkedid='origin')
        late = self._ami_event('Newchannel', 'recipient', channel='PJSIP/102-01', linkedid='origin')
        for event in (root, trunk, late):
            self.Channel._on_ami_new_channel(event)
            if event is not late:
                self.Channel._on_ami_new_state(dict(event, ChannelStateDesc='Up'))
        Recording = self.env['connect.recording']
        leg = self.Channel._asterisk_get('recipient')
        provider = self.Channel._asterisk_get('provider')
        wav = Recording.create(dict(leg._asterisk_recording_values(), source='asterisk', call_sid=leg.sid))
        self.assertTrue(wav.asterisk_link_pending)
        self.assertFalse(Recording.with_user(self.odoo_user).search([('id', '=', wav.id)]))
        wav.write({'transcript': 'Private B conversation'})
        self.assertFalse(wav.call.transcript)
        at = root['EventTime'] + 10
        if scenario == 'reconciled':
            self.Channel._on_ami_new_state(dict(late, ChannelStateDesc='Up', EventTime=at))
            self.Channel._on_ami_hangup(dict(root, Cause='16', EventTime=at + 2,
                                              **{'Cause-txt': 'agent-reconciled'}))
        else:
            self.Channel._on_ami_hangup(dict(root, Cause='16', EventTime=at))
            if scenario != 'lost-up':
                self.Channel._on_ami_new_state(dict(late, ChannelStateDesc='Up', EventTime=at))
        for event in (trunk, late):
            self.Channel._on_ami_hangup(dict(event, Cause='16', ChannelStateDesc='Up', EventTime=at + 15))
        initial = Recording.create(dict(provider._asterisk_recording_values(), source='asterisk', call_sid=provider.sid))
        self.assertEqual(wav.call.caller_user, self.odoo_user)
        self.assertFalse(wav.asterisk_link_pending)
        self.assertEqual(wav.asterisk_scope, 'answerer')
        original = self.Channel._asterisk_get('origin')
        full = Recording.create(dict(original._asterisk_recording_values(), source='asterisk', call_sid='origin'))
        full.write({'transcript': 'Originator conversation'})
        self.assertFalse(Recording.with_user(employee).search([('id', '=', full.id)]))
        wav.write({'summary': '<p>Private B summary</p>'})
        initial.write({'transcript': 'First bridge', 'summary': '<p>Private A summary</p>'})
        self.assertFalse(wav.call.with_user(self.odoo_user).summary)
        self.assertFalse(wav.call.with_user(self.odoo_user).transcript)
        if scenario == 'upgrade':
            (wav | initial).write({'asterisk_scope': False})
            leg.asterisk_after_transfer = False
            wav.call.write({'summary': wav.summary, 'summary_recording_id': wav.id,
                            'transcript': 'Independent edit', 'transcript_recording_id': wav.id})
            Recording._backfill_asterisk_recording_scope()
            Recording._backfill_asterisk_recording_scope()
            self.assertFalse(wav.call.summary)
            self.assertEqual(wav.call.transcript, 'Independent edit')
            self.assertEqual(wav.asterisk_scope, 'answerer')
        self.assertEqual(wav.transcript, 'Private B conversation')
        recordings = [('id', 'in', (initial | wav).ids)]
        visible = Recording.with_user(self.odoo_user).search(recordings)
        if scenario in ('reconciled', 'upgrade'):
            self.assertFalse(visible)
        else:
            self.assertEqual(visible, initial)
        self.assertEqual(Recording.with_user(employee).search(recordings), wav)
        self.assertEqual(Recording.with_user(self.env.ref('connect.user_connect_webhook')).search_count(recordings), 2)
        admin = new_test_user(self.env, login='transfer-auditor', groups='connect.group_admin')
        self.assertEqual(Recording.with_user(admin).search_count(recordings), 2)
        leg.unlink()
        self.assertFalse(wav.channel)
        self.assertFalse(Recording.with_user(self.odoo_user).search([('id', '=', wav.id)]))
        self.assertEqual(Recording.with_user(employee).search(recordings), wav)

    def test_account_reassignment_must_be_acknowledged_and_cannot_reuse_a_secret(self):
        self.endpoint.asterisk_sip_transport = 'webrtc'
        s = self._activate_phone()
        old = s.asterisk_pbx_revision_id
        secret = self.endpoint.asterisk_sip_password
        self.assertTrue(self.odoo_user.with_user(self.odoo_user).get_sip_user_config(self.odoo_user.id))
        other = new_test_user(self.env, login='new-phone-account', groups='base.group_user')
        self.connect_user.user = other
        self.assertNotEqual(secret, self.endpoint.asterisk_sip_password)
        self.assertFalse(other.with_user(other).get_sip_user_config(other.id))
        with self.assertRaisesRegex(ValidationError, 'confirm'):
            self.Settings.with_user(other).originate_call('00202001')
        self.Channel._on_ami_new_channel(self._ami_event('Newchannel', 'pending-owner', exten='222'))
        self.assertFalse(self.Channel._asterisk_get('pending-owner').caller_user)
        s.action_pbx_apply()
        self.assertFalse(other.with_user(other).get_sip_user_config(other.id))
        s.asterisk_pbx_applied = s.asterisk_pbx_revision_id.id
        config = other.with_user(other).get_sip_user_config(other.id)
        self.assertEqual(config['user_config']['sip_password'], self.endpoint.asterisk_sip_password)
        with self.assertRaisesRegex(ValidationError, 'retired'):
            old.action_restore()
        self.Channel._on_ami_new_channel(self._ami_event(
            'Newchannel', 'old-delivery', exten='222', event_time=1700150000))
        self.assertFalse(self.Channel._asterisk_get('old-delivery').caller_user)
        s.asterisk_pbx_applied = old.id
        self.assertFalse(other.with_user(other).get_sip_user_config(other.id))

    def test_device_reassignment_rotates_only_the_moved_managed_phone(self):
        self._activate_phone()
        secret = self.endpoint.asterisk_sip_password
        self.endpoint.connect_user_id = self.connect_user
        self.assertEqual(secret, self.endpoint.asterisk_sip_password)
        other = new_test_user(self.env, login='new-device-owner', groups='base.group_user')
        self.endpoint.connect_user_id = self.env['connect.user'].create({'user': other.id})
        self.assertNotEqual(secret, self.endpoint.asterisk_sip_password)
        self.assertFalse(self.endpoint._owned_phones(self.endpoint._applied_phone_plan()))

    def test_reassignment_mid_call_keeps_the_answering_employee(self):
        self._activate_phone()
        root = self._ami_event('Newchannel', 'before', channel='PJSIP/provider-5-00000001',
                               caller='+12025550123', exten='888')
        leg = self._ami_event('Newchannel', 'answered', caller='+12025550123', exten='101', linkedid='before')
        for event in (root, leg):
            self.Channel._on_ami_new_channel(event)
            self.Channel._on_ami_new_state(dict(event, ChannelStateDesc='Up'))
        other = new_test_user(self.env, login='account-mid-call', groups='base.group_user')
        self.connect_user.user = other
        for event in (leg, root):
            self.Channel._on_ami_hangup(dict(event, Cause='16', EventTime=event['EventTime'] + 10))
        channel = self.Channel._asterisk_get('answered')
        self.assertEqual(channel.call.answered_user, self.odoo_user)
        self.assertEqual(channel._asterisk_recording_owner(), self.odoo_user)
        self.assertNotIn(other, channel.call.called_users)

    def test_dialed_extension_and_sip_login_may_have_different_owners(self):
        self.endpoint.asterisk_channel = 'PJSIP/desk101'
        extra = []
        for n, login in [('104', '101'), ('105', 'desk105')]:
            actor = new_test_user(self.env, login='employee-' + n, groups='base.group_user')
            owner = self.env['connect.user'].create({'user': actor.id, 'originate_provider': 'asterisk'})
            self.env['connect.asterisk.exten'].create({'name': n, 'number': n, 'user_id': owner.id})
            self.env['connect.asterisk.endpoint'].create({
                'name': n, 'connect_user_id': owner.id, 'asterisk_channel': 'PJSIP/' + login,
                'asterisk_sip_transport': 'udp'})
            extra.append(actor)
        self._activate_phone()
        event = self._ami_event('Newchannel', 'to-office', channel='PJSIP/desk105-00000003',
                                caller='105', exten='101')
        self.Channel._on_ami_new_channel(event)
        self.Settings.with_user(extra[1]).originate_call('101')
        self.env.cr.postcommit.clear()
        queued = self.Channel.search([('called', '=', '101'), ('status', '=', 'queued')])
        self.assertFalse(queued.called_user)
        self.Channel._on_ami_new_channel(dict(event, Uniqueid=queued.sid, Linkedid=queued.sid))
        channels = self.Channel.search([('caller_user', '=', extra[1].id), ('called', '=', '101')])
        self.assertEqual(len(channels), 2)
        for channel in channels:
            self.assertEqual(channel.called_user, self.odoo_user)
            self.assertNotIn(extra[0], channel.call.called_users)

    def test_no_webrtc_endpoint_returns_false(self):
        # The default endpoint is UDP — no web phone config.
        result = self.env['res.users'].with_user(
            self.odoo_user).get_sip_user_config(self.odoo_user.id)
        self.assertFalse(result)

    def test_webrtc_endpoint_config(self):
        self.endpoint.sudo().asterisk_sip_transport = 'webrtc'
        result = self.env['res.users'].with_user(
            self.odoo_user).get_sip_user_config(self.odoo_user.id)
        self.assertTrue(result)
        self.assertEqual(result['user_config']['sip_user'], '101')
        self.assertEqual(
            result['user_config']['sip_password'],
            self.endpoint.sudo().asterisk_sip_password)
        self.assertIn('phone_ring_volume', result['phone_config'])
        self.assertIn('mask_call_number', result['phone_config'])

    def test_other_user_config_denied(self):
        self.endpoint.sudo().asterisk_sip_transport = 'webrtc'
        other = new_test_user(
            self.env, login='ast_other', groups='base.group_user')
        result = self.env['res.users'].with_user(
            other).get_sip_user_config(self.odoo_user.id)
        self.assertFalse(result)

    def test_search_pbx_users_requires_group(self):
        found = self.env['connect.user'].with_user(
            self.odoo_user).search_pbx_users(self.odoo_user.name)
        self.assertTrue(found)
        self.assertEqual(found[0]['name'], self.connect_user.name)

    def test_directory_can_find_another_asterisk_extension(self):
        other = new_test_user(
            self.env, login='ast_other_directory', groups='base.group_user')
        colleague = self.env['connect.user'].create({
            'user': other.id, 'asterisk_exten_number': '91876'})
        found = self.env['connect.user'].with_user(self.odoo_user).search_pbx_users('91876')
        self.assertEqual(found[0]['id'], colleague.id)
        self.assertEqual(found[0]['exten_number'], '91876')
        self.assertEqual(found[0]['user'][0], other.id)
