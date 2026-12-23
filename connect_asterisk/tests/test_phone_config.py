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
        self.Channel._on_ami_new_channel(dict(event, Uniqueid='new-owner', Linkedid='new-owner',
                                               EventTime=time.time() + 2))
        self.assertEqual(self.Channel._asterisk_get('new-owner').caller_user, other)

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
