# -*- coding: utf-8 -*-
"""AMI event pipeline tests: adapters on connect.channel and the
/asterisk/webhook/events controller (Bearer auth, dispatch)."""
import json
import time
from unittest.mock import patch

from odoo.tests import tagged, HttpCase

from .common import AsteriskTestCommon, AGENT_TOKEN


@tagged('post_install', '-at_install', 'connect_asterisk')
class TestAmiAdapters(AsteriskTestCommon):

    def test_incoming_call_lifecycle(self):
        """External caller → DID → user endpoint answers → hangup."""
        a_sid, b_sid = 'uid-in-a', 'uid-in-b'
        # A-leg: trunk channel, external caller.
        self.Channel._on_ami_new_channel(self._ami_event(
            'Newchannel', a_sid, channel='PJSIP/trunk-0001',
            caller='+15551234567', exten='101'))
        a_chan = self.Channel.search([('sid', '=', a_sid)])
        self.assertTrue(a_chan)
        self.assertEqual(a_chan.technical_direction, 'inbound')
        self.assertEqual(a_chan.status, 'ringing')
        self.assertFalse(a_chan.caller_pbx_user)
        call = a_chan.call
        self.assertTrue(call)
        self.assertEqual(call.direction, 'incoming')
        self.assertEqual(call.partner, self.partner)
        # B-leg: dialing the user's phone.
        self.Channel._on_ami_new_channel(self._ami_event(
            'Newchannel', b_sid, channel='PJSIP/101-0002',
            caller='+15551234567', exten='s', linkedid=a_sid))
        b_chan = self.Channel.search([('sid', '=', b_sid)])
        self.assertEqual(b_chan.technical_direction, 'outbound-dial')
        self.assertEqual(b_chan.parent_channel, a_chan)
        self.assertEqual(b_chan.call, call)
        self.assertEqual(b_chan.called_pbx_user, self.connect_user)
        # Answer both legs.
        now = time.time()
        self.Channel._on_ami_new_state(self._ami_event(
            'Newstate', b_sid, channel='PJSIP/101-0002', state='Up',
            event_time=now))
        self.Channel._on_ami_new_state(self._ami_event(
            'Newstate', a_sid, channel='PJSIP/trunk-0001', state='Up',
            event_time=now))
        self.assertEqual(a_chan.status, 'in-progress')
        # Hangup both legs after 42 seconds.
        self.Channel._on_ami_hangup(self._ami_event(
            'Hangup', b_sid, channel='PJSIP/101-0002', state='Up',
            Cause='16', event_time=now + 42))
        self.Channel._on_ami_hangup(self._ami_event(
            'Hangup', a_sid, channel='PJSIP/trunk-0001', state='Up',
            Cause='16', event_time=now + 42))
        self.assertEqual(a_chan.status, 'completed')
        self.assertEqual(b_chan.status, 'completed')
        self.assertEqual(call.status, 'completed')
        self.assertEqual(call.duration, 42)
        self.assertEqual(call.answered_pbx_user, self.connect_user)

    def test_internal_call_direction(self):
        """Extension dials another extension → internal call."""
        user2 = self.env['res.users'].create({
            'name': 'User 102', 'login': 'ast_user_102'})
        cu2 = self.env['connect.user'].with_context(
            no_clear_cache=True).create({'user': user2.id})
        self.env['connect.asterisk.endpoint'].create({
            'name': 'Office phone 102',
            'connect_user_id': cu2.id,
            'asterisk_channel': 'PJSIP/102',
        })
        a_sid, b_sid = 'uid-int-a', 'uid-int-b'
        self.Channel._on_ami_new_channel(self._ami_event(
            'Newchannel', a_sid, channel='PJSIP/101-0003',
            caller='101', exten='102'))
        a_chan = self.Channel.search([('sid', '=', a_sid)])
        self.assertEqual(a_chan.caller_pbx_user, self.connect_user)
        self.assertEqual(a_chan.call.direction, 'outgoing')
        self.Channel._on_ami_new_channel(self._ami_event(
            'Newchannel', b_sid, channel='PJSIP/102-0004',
            caller='101', exten='s', linkedid=a_sid))
        b_chan = self.Channel.search([('sid', '=', b_sid)])
        self.assertEqual(b_chan.called_pbx_user, cu2)
        self.assertEqual(b_chan.call.direction, 'internal')

    def test_managed_service_without_second_phone_is_internal(self):
        self._activate_phone()
        for kind in ('application', 'ivr', 'conference', 'queue', 'user', 'mailbox'):
            with self.subTest(kind=kind):
                sid = 'service-' + kind
                event = self._ami_event('Newchannel', sid, exten='0650')
                self.Channel._on_ami_new_channel(event)
                root = self.Channel._asterisk_get(sid)
                self.assertEqual(root.call.direction, 'outgoing')
                destination = dict(event, Event='VarSet', Variable='PBX_DEST', Value=kind + '-0650')
                self.Channel._on_ami_var_set(destination)
                self.Channel._on_ami_var_set(destination)
                self.assertEqual(root.asterisk_route, kind + '-0650')
                self.assertEqual(root.call.direction, 'internal')
                self.Channel._on_ami_new_state(dict(event, Event='Newstate', ChannelStateDesc='Up'))
                self.Channel._on_ami_hangup(dict(event, Event='Hangup', Cause='16'))
                self.assertEqual(root.call.direction, 'internal')
                if kind == 'application':
                    self.assertEqual(root.call.status, 'no-answer')
                    self.assertFalse(root.call.answered_user)
                    self.assertEqual(root.call.duration, 0)

    def test_managed_service_keeps_incoming_and_unrelated_calls_external(self):
        self._activate_phone()
        for sid, device, number, marker, expected in (
                ('trunk', 'PJSIP/provider-1-000001', '650', 'application-650', 'incoming'),
                ('out', 'PJSIP/101-000002', '+15551234567', 'queue-650', 'outgoing'),
                ('zero', 'PJSIP/101-000003', '0650', 'ivr-650', 'outgoing'),
                ('cascade', 'PJSIP/101-000004', '650', 'greeting-650', 'outgoing'),
                ('mobile', 'PJSIP/101-000005', '650', 'mobile-650', 'outgoing')):
            with self.subTest(sid=sid):
                caller = '+15551234567' if sid == 'trunk' else '101'
                event = self._ami_event('Newchannel', sid, channel=device, caller=caller, exten=number)
                self.Channel._on_ami_new_channel(event)
                for step in (marker, 'user-650'):
                    self.Channel._on_ami_var_set(dict(event, Event='VarSet', Variable='PBX_DEST', Value=step))
                root = self.Channel._asterisk_get(sid)
                self.assertEqual(root.call.direction, expected)

    def test_external_pbx_ignores_managed_destination(self):
        self.Settings.set_param('asterisk_managed', False)
        event = self._ami_event('Newchannel', 'external-pbx', exten='650')
        self.Channel._on_ami_new_channel(event)
        self.Channel._on_ami_var_set(dict(event, Event='VarSet', Variable='PBX_DEST', Value='queue-650'))
        root = self.Channel._asterisk_get('external-pbx')
        self.assertEqual(root.call.direction, 'outgoing')
        self.assertFalse(root.asterisk_route)

    def test_local_channels_skipped(self):
        result = self.Channel._on_ami_new_channel(self._ami_event(
            'Newchannel', 'uid-local', channel='Local/101@from-queue-0001;2',
            caller='+15551234567', exten='101'))
        self.assertFalse(result)
        self.assertFalse(self.Channel.search([('sid', '=', 'uid-local')]))

    def test_managed_local_originate_tracks_route_caller_and_audio(self):
        self.Settings.set_param('asterisk_managed', True)
        local = 'Local/+15550101001@from-internal-00000001;2'
        caller, called = '+15550101002', '+15550101001'
        start = time.time()
        root = self._ami_event('Newchannel', 'dial', channel=local,
                               caller='<unknown>', exten=called, event_time=start)
        self.assertFalse(self.Channel._on_ami_new_channel(dict(root, Channel=local[:-1] + '1')))
        self.assertFalse(self.Channel._on_ami_new_channel(dict(root, Linkedid='nested')))
        self.Channel._on_ami_new_channel(root)
        leg = self.Channel._asterisk_get('dial')
        self.Channel._on_ami_var_set(dict(root, Event='VarSet', Variable='MIXMONITOR_FILENAME',
                                         Value='/var/spool/asterisk/monitor/dial.wav'))
        self.Channel._on_ami_new_connected_line(dict(root, ConnectedLineNum=called))
        self.assertFalse(leg.caller)
        self.Channel._on_ami_new_callerid(dict(root, Event='NewCallerid', CallerIDNum=caller))
        peer = self._ami_event('Newchannel', 'provider', channel='PJSIP/provider-3-0001',
                               linkedid='dial', caller='<unknown>', exten='s')
        self.Channel._on_ami_new_channel(peer)
        trunk = self.Channel._asterisk_get('provider')
        self.assertEqual(trunk.parent_channel, leg)
        self.assertEqual(trunk.call, leg.call)
        self.assertEqual(trunk.called, called)
        self.assertEqual(leg.call.direction, 'outgoing')
        for event in (peer, root):
            self.Channel._on_ami_new_state(dict(event, ChannelStateDesc='Up', EventTime=start + 2))
        for event in (peer, root):
            self.Channel._on_ami_hangup(dict(event, Cause='16', EventTime=start + 13))
        self.assertEqual((leg.call.caller, leg.call.called), (caller, called))
        self.assertEqual((leg.call.status, leg.call.duration), ('completed', 11))
        self.assertEqual(leg.asterisk_recording_file, '/var/spool/asterisk/monitor/dial.wav')
        self.assertEqual(len(leg.call.channels), 2)
        self.assertFalse(self.Channel._on_ami_new_callerid(dict(root, CallerIDNum=called)))

    def test_connected_line_fills_only_the_other_party(self):
        root = self._ami_event('Newchannel', 'cid-root', channel='PJSIP/trunk-0001',
                               caller='<unknown>', exten='s')
        self.Channel._on_ami_new_channel(root)
        self.Channel._on_ami_new_connected_line(dict(root, ConnectedLineNum='101'))
        channel = self.Channel._asterisk_get('cid-root')
        self.assertEqual(channel.called, '101')
        self.assertEqual(channel.call.called, '101')
        # An anonymous caller is not the employee who is being called.
        self.assertFalse(channel.caller)
        leg = self._ami_event('Newchannel', 'cid-leg', linkedid='cid-root', caller='', exten='s')
        self.Channel._on_ami_new_channel(leg)
        self.Channel._on_ami_new_connected_line(dict(leg, ConnectedLineNum='+15551234567'))
        leg = self.Channel._asterisk_get('cid-leg')
        self.assertEqual((leg.caller, leg.called), ('+15551234567', '101'))

    def test_event_without_uniqueid_matches_no_channel(self):
        self.Channel.create({'called': '101', 'status': 'ringing'})
        self.assertFalse(self.Channel._asterisk_get(None))
        self.assertFalse(self.Channel._asterisk_get(''))

    def test_managed_queue_without_reachable_members_is_no_answer(self):
        self.Settings.set_param('asterisk_managed', True)
        for result in ('JOINEMPTY', 'JOINUNAVAIL', 'LEAVEUNAVAIL', 'FULL', 'ESCALATED'):
            with self.subTest(result=result):
                event = self._ami_event('Newchannel', 'queue-' + result, channel='PJSIP/provider-1-0001',
                                        caller='+15551234567', exten='700')
                self.Channel._on_ami_new_channel(event)
                for key, value in (('PBX_DEST', 'queue-700'), ('PBX_QUEUE_RESULT', result)):
                    self.Channel._on_ami_var_set(dict(event, Variable=key, Value=value))
                self.Channel._on_ami_hangup(dict(event, Cause='16'))
                self.assertEqual(self.Channel._asterisk_get(event['Uniqueid']).status, 'no-answer')

    def test_second_queue_replaces_the_first_result(self):
        self.Settings.set_param('asterisk_managed', True)
        event = self._ami_event('Newchannel', 'two-queues', channel='PJSIP/provider-1-0001',
                                caller='+15551234567', exten='700')
        self.Channel._on_ami_new_channel(event)
        for key, value in (('PBX_DEST', 'queue-700'), ('PBX_QUEUE_RESULT', 'TIMEOUT'), ('PBX_DEST', 'queue-701')):
            self.Channel._on_ami_var_set(dict(event, Variable=key, Value=value))
        self.Channel._on_ami_hangup(dict(event, Cause='16'))
        channel = self.Channel._asterisk_get('two-queues')
        self.assertEqual((channel.asterisk_queue_result, channel.status), ('ABANDON', 'canceled'))

    def test_transfer_into_a_queue_measures_the_queue_only(self):
        self.Settings.set_param('asterisk_managed', True)
        start = 1700000000
        root = self._ami_event('Newchannel', 'to-queue', channel='PJSIP/provider-1-0001',
                               caller='+15551234567', exten='101', event_time=start)
        leg = self._ami_event('Newchannel', 'to-queue-leg', linkedid='to-queue', event_time=start)
        for item in (root, leg):
            self.Channel._on_ami_new_channel(item)
        self.Channel._on_ami_var_set(dict(root, Variable='PBX_DEST', Value='user-101'))
        for item in (leg, root):
            self.Channel._on_ami_new_state(dict(item, ChannelStateDesc='Up', EventTime=start + 5))
        self.Channel._on_ami_hangup(dict(leg, Cause='16', EventTime=start + 20))
        self.Channel._on_ami_var_set(dict(root, Variable='PBX_DEST', Value='queue-700', EventTime=start + 20))
        self.Channel._on_ami_hangup(dict(root, Cause='16', EventTime=start + 50))
        channel = self.Channel._asterisk_get('to-queue')
        self.assertEqual((channel.asterisk_wait, channel.asterisk_queue_result), (30, 'ABANDON'))
        self.assertEqual(channel.status, 'completed')

    def test_transfer_between_queues_starts_a_new_wait(self):
        self.Settings.set_param('asterisk_managed', True)
        start = 1700000000
        for sid, answered, expected in (('q-lost', False, (30, 'ABANDON')), ('q-won', True, (10, 'ANSWERED'))):
            with self.subTest(sid=sid):
                root = self._ami_event('Newchannel', sid, channel='PJSIP/provider-1-0001',
                                       caller='+15551234567', exten='700', event_time=start)
                first, second = (self._ami_event('Newchannel', sid + leg, linkedid=sid, event_time=start)
                                 for leg in ('-1', '-2'))
                enter = dict(root, Variable='PBX_DEST', Value='queue-701', EventTime=start + 60)
                self.Channel._on_ami_new_channel(root)
                self.Channel._on_ami_var_set(dict(enter, Value='queue-700', EventTime=start))
                self.Channel._on_ami_new_state(dict(root, ChannelStateDesc='Up'))
                self.Channel._on_ami_new_channel(first)
                self.Channel._on_ami_new_state(dict(first, ChannelStateDesc='Up', EventTime=start + 5))
                self.Channel._on_ami_hangup(dict(first, Cause='16', EventTime=start + 60))
                self.Channel._on_ami_var_set(enter)
                if answered:
                    self.Channel._on_ami_new_channel(second)
                    self.Channel._on_ami_new_state(dict(second, ChannelStateDesc='Up', EventTime=start + 70))
                    # A replayed batch must not move the entry time.
                    self.Channel._on_ami_var_set(enter)
                    self.Channel._on_ami_hangup(dict(second, Cause='16', EventTime=start + 90))
                self.Channel._on_ami_hangup(dict(root, Cause='16', EventTime=start + 90))
                channel = self.Channel._asterisk_get(sid)
                self.assertEqual((channel.asterisk_wait, channel.asterisk_queue_result), expected)
                self.assertEqual(channel.status, 'completed')

    def test_newstate_non_up_ignored(self):
        self.Channel._on_ami_new_channel(self._ami_event(
            'Newchannel', 'uid-ns', caller='+15551234567', exten='101',
            channel='PJSIP/trunk-0005'))
        result = self.Channel._on_ami_new_state(self._ami_event(
            'Newstate', 'uid-ns', state='Ringing',
            channel='PJSIP/trunk-0005'))
        self.assertFalse(result)
        self.assertEqual(
            self.Channel.search([('sid', '=', 'uid-ns')]).status, 'ringing')

    def test_hangup_cause_mapping(self):
        cases = [
            ('17', 'busy'),
            ('19', 'no-answer'),
            ('16', 'canceled'),   # never answered, caller gave up
            ('34', 'failed'),
            ('0', 'no-answer'),   # ring timeout
            ('127', 'canceled'),  # SIP CANCEL from the caller
        ]
        for idx, (cause, expected) in enumerate(cases):
            sid = 'uid-cause-%s' % idx
            self.Channel._on_ami_new_channel(self._ami_event(
                'Newchannel', sid, channel='PJSIP/trunk-%s' % idx,
                caller='+15551234567', exten='101'))
            self.Channel._on_ami_hangup(self._ami_event(
                'Hangup', sid, channel='PJSIP/trunk-%s' % idx,
                state='Ring', Cause=cause))
            channel = self.Channel.search([('sid', '=', sid)])
            self.assertEqual(channel.status, expected,
                             'cause %s must map to %s' % (cause, expected))
            self.assertEqual(channel.duration, 0)

    def test_hangup_unknown_channel_ignored(self):
        result = self.Channel._on_ami_hangup(self._ami_event(
            'Hangup', 'uid-ghost', Cause='16'))
        self.assertFalse(result)

    def test_hangup_replay_is_idempotent(self):
        sid = 'uid-replay'
        self.Channel._on_ami_new_channel(self._ami_event(
            'Newchannel', sid, channel='PJSIP/trunk-0009',
            caller='+15551234567', exten='101'))
        self.Channel._on_ami_hangup(self._ami_event(
            'Hangup', sid, channel='PJSIP/trunk-0009',
            state='Ring', Cause='17'))
        # Reconciler / batch retry replays the hangup with another cause.
        self.Channel._on_ami_hangup(self._ami_event(
            'Hangup', sid, channel='PJSIP/trunk-0009',
            state='Ring', Cause='16'))
        self.assertEqual(
            self.Channel.search([('sid', '=', sid)]).status, 'busy')

    def test_orphan_b_leg_relinked(self):
        """A B-leg arriving before its A-leg is linked when the A-leg comes."""
        a_sid, b_sid = 'uid-orph-a', 'uid-orph-b'
        self.Channel._on_ami_new_channel(self._ami_event(
            'Newchannel', b_sid, channel='PJSIP/101-0006',
            caller='+15551234567', exten='s', linkedid=a_sid))
        b_chan = self.Channel.search([('sid', '=', b_sid)])
        self.assertFalse(b_chan.parent_channel)
        orphan_call = b_chan.call
        recording = self.env['connect.recording'].create({
            'source': 'asterisk', 'call_sid': b_sid,
            'channel': b_chan.id, 'call': orphan_call.id,
        })
        self.Channel._on_ami_new_channel(self._ami_event(
            'Newchannel', a_sid, channel='PJSIP/trunk-0007',
            caller='+15551234567', exten='101'))
        a_chan = self.Channel.search([('sid', '=', a_sid)])
        self.assertEqual(b_chan.parent_channel, a_chan)
        self.assertEqual(b_chan.call, a_chan.call)
        self.assertEqual(recording.call, a_chan.call)
        if orphan_call and orphan_call != a_chan.call:
            self.assertFalse(orphan_call.exists())

    def test_var_set_records_filename(self):
        sid = 'uid-rec'
        self.Channel._on_ami_new_channel(self._ami_event(
            'Newchannel', sid, channel='PJSIP/trunk-0008',
            caller='+15551234567', exten='101'))
        self.Channel._on_ami_var_set(self._ami_event(
            'VarSet', sid, channel='PJSIP/trunk-0008',
            Variable='MIXMONITOR_FILENAME',
            Value='/var/spool/asterisk/monitor/uid-rec.wav'))
        self.assertEqual(
            self.Channel.search([('sid', '=', sid)]).asterisk_recording_file,
            '/var/spool/asterisk/monitor/uid-rec.wav')
        # Other variables are ignored.
        self.assertFalse(self.Channel._on_ami_var_set(self._ami_event(
            'VarSet', sid, Variable='OTHER', Value='x')))

    def test_full_batch_replay_keeps_final_status_and_duration(self):
        sid = 'uid-full-replay'
        now = time.time()
        self.Channel._on_ami_new_channel(self._ami_event('Newchannel', sid))
        self.Channel._on_ami_new_state(self._ami_event(
            'Newstate', sid, state='Up', event_time=now))
        self.Channel._on_ami_hangup(self._ami_event(
            'Hangup', sid, state='Up', event_time=now + 50))
        channel = self.Channel._asterisk_get(sid)
        self.Channel._on_ami_new_channel(self._ami_event('Newchannel', sid))
        self.Channel._on_ami_new_state(self._ami_event(
            'Newstate', sid, state='Up', event_time=now + 60))
        self.assertEqual(channel.status, 'completed')
        self.assertEqual(channel.duration, 50)


@tagged('post_install', '-at_install', 'connect_asterisk')
class TestEventsWebhook(HttpCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env['connect.settings'].set_param('asterisk_enabled', True)
        cls.env['connect.settings'].set_param(
            'asterisk_agent_token', AGENT_TOKEN)

    def test_voicemail_for_a_deleted_owner_is_acknowledged(self):
        self.env['connect.settings'].set_param('asterisk_managed', True)
        wav = b'RIFF\x00\x00\x00\x00WAVEfmt payload'
        headers = {'Authorization': 'Bearer ' + AGENT_TOKEN}
        owner = self.env.ref('base.user_admin').id
        for user_id, stored in ((999999999, 0), (owner, 1)):
            name = '%s-mail.1.wav' % user_id
            with patch('odoo.addons.connect_asterisk.controllers.webhooks.logger.warning') as warning:
                reply = self.opener.put(self.base_url() + '/asterisk/webhook/voicemail/' + name,
                                        data=wav, headers=headers)
            self.assertEqual(reply.status_code, 200)
            self.assertEqual(warning.called, not stored)
            self.assertEqual(self.env['connect.asterisk.voicemail'].search_count(
                [('filename', '=', name)]), stored)

    def _post_events(self, payload, token=AGENT_TOKEN):
        headers = {'Content-Type': 'application/json'}
        if token:
            headers['Authorization'] = 'Bearer %s' % token
        return self.url_open(
            '/asterisk/webhook/events', data=json.dumps(payload),
            headers=headers)

    def test_events_requires_token(self):
        response = self._post_events([], token=None)
        self.assertEqual(response.status_code, 401)
        response = self._post_events([], token='wrong-token')
        self.assertEqual(response.status_code, 401)

    def test_events_batch_processed(self):
        events = [
            {'Event': 'Newchannel', 'Uniqueid': 'uid-http-1',
             'Linkedid': 'uid-http-1', 'Channel': 'PJSIP/trunk-1000',
             'CallerIDNum': '+15550001111', 'Exten': '101',
             'ChannelStateDesc': 'Ring', 'EventTime': time.time()},
            {'Event': 'UnknownEvent', 'Uniqueid': 'x'},
        ]
        response = self._post_events(events)
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue(data['ok'])
        self.assertEqual(data['processed'], 1)
        channel = self.env['connect.channel'].search(
            [('sid', '=', 'uid-http-1')])
        self.assertTrue(channel)
        self.assertEqual(channel.status, 'ringing')

    def test_events_bad_json(self):
        response = self.url_open(
            '/asterisk/webhook/events', data='{not json',
            headers={'Content-Type': 'application/json',
                     'Authorization': 'Bearer %s' % AGENT_TOKEN})
        self.assertEqual(response.status_code, 400)

    def test_disabled_events_acknowledged_without_processing(self):
        self.env['connect.settings'].set_param('asterisk_enabled', False)
        response = self._post_events([{'Event': 'Newchannel', 'Uniqueid': 'uid-off'}])
        self.assertEqual(response.json()['processed'], 0)
        self.assertFalse(self.env['connect.channel']._asterisk_get('uid-off'))

    def test_failed_batch_rolls_back_prior_events_and_can_retry(self):
        events = [{'Event': 'Newchannel', 'Uniqueid': 'uid-rollback'},
                  {'Event': 'Newstate', 'Uniqueid': 'uid-rollback', 'ChannelStateDesc': 'Up'}]
        Channel = self.env['connect.channel']
        with patch.object(type(Channel), '_on_ami_new_state', side_effect=ValueError), \
                patch('odoo.addons.connect_asterisk.controllers.webhooks.logger.exception'):
            self.assertEqual(self._post_events(events).status_code, 500)
        self.assertFalse(Channel._asterisk_get('uid-rollback'))
        self.assertEqual(self._post_events(events).status_code, 200)
        self.assertEqual(Channel._asterisk_get('uid-rollback').status, 'in-progress')

    def test_managed_trace_is_idempotent_and_private(self):
        from datetime import timedelta
        from odoo import fields
        from odoo.exceptions import AccessError
        from odoo.tests import new_test_user

        settings = self.env['connect.settings']
        settings.set_param('asterisk_managed', True)
        now = time.time()
        base = dict(Uniqueid='trace-001', Linkedid='trace-001', Channel='PJSIP/provider-3-00000001',
                    EventTime=now, CallerIDNum='+15550001212', Exten='101')
        sample = 'lp=3;rxcount=97;txcount=95;rlp=1;rxjitter=0.005;txjitter=0.008;rtt=0.220'
        events = [
            dict(base, Event='Newchannel', ChannelStateDesc='Ring'),
            dict(base, Event='Newexten', Context='in-3', Priority='4', Application='Dial',
                 AppData='SECRET'),
            dict(base, Event='VarSet', Variable='PBX_LOGID', Value='[C-00000001]'),
            dict(base, Event='VarSet', Variable='PBX_SIPID', Value='a' * 32),
            dict(base, Event='VarSet', Variable='PBX_DEST', Value='user-101'),
            dict(base, Event='VarSet', Variable='RTPAUDIOQOS', Value=sample),
            dict(base, Event='AsteriskLog', Level='NOTICE', Source='app_dial.c',
                 LogID='00000001', Category='Channel unavailable'),
            dict(base, Event='Hangup', Cause='16', **{'Cause-txt': 'Normal Clearing'}),
            dict(base, Event='ContactStatus', AOR='201', ContactStatus='Removed'),
        ]
        for _ in range(2):
            self.assertEqual(self._post_events(events).status_code, 200)
        trace = self.env['connect.asterisk.trace']
        channel = self.env['connect.channel']._asterisk_get('trace-001')
        rows = trace.search(channel.call.action_pbx_trace()['domain'])
        self.assertEqual(len(rows), 8)
        self.assertTrue(channel.call.asterisk_has_trace)
        self.assertTrue(all(r.channel_id == channel for r in rows))
        self.assertNotIn('SECRET', str(rows.mapped('detail')))
        media = rows.filtered(lambda r: r.kind == 'media')
        self.assertEqual(media.peer, 'provider-3')
        self.assertEqual(media.loss_pct, 3.0)
        self.assertEqual(media.rtt_ms, 220.0)
        self.assertEqual(media.rx_jitter, 5)
        self.assertEqual(rows.filtered(lambda r: r.kind == 'hangup').cause, 16)
        employee = new_test_user(self.env, login='trace-staff', groups='base.group_user,connect.group_user')
        with self.assertRaises(AccessError):
            channel.call.with_user(employee).action_pbx_trace()
        with self.assertRaises(AccessError):
            trace.with_user(employee).search_read([], ['detail'])
        rows.write({'observed_at': fields.Datetime.now() - timedelta(days=8)})
        trace._expire_traces()
        self.assertEqual(rows.exists(), media)
        self.assertTrue(channel.call.exists())

    def test_external_events_do_not_enable_diagnostics(self):
        self.env['connect.settings'].set_param('asterisk_managed', False)
        events = [dict(Event='ContactStatus', AOR='external', ContactStatus='Removed', EventTime=time.time()),
                  dict(Event='Newexten', Uniqueid='test', Application='Dial', Priority='1', Context='pbx')]
        self.assertEqual(self._post_events(events).json()['processed'], 0)
        self.assertFalse(self.env['connect.asterisk.health'].search([('peer', '=', 'external')]))
