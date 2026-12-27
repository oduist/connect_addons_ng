# -*- coding: utf-8 -*-
from unittest.mock import MagicMock, patch

from odoo.addons.connect.system_parameters import set_system_param
from odoo.exceptions import AccessError, UserError
from odoo.tests import TransactionCase, tagged, new_test_user
from twilio.rest import Client

from .common import response


@tagged('at_install', '-post_install')
class TestTwilioRecordingControls(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.owner_user = new_test_user(
            cls.env, login='tw_rec_owner',
            groups='base.group_user,connect.group_user')
        cls.other_user = new_test_user(
            cls.env, login='tw_rec_other',
            groups='base.group_user,connect.group_user')
        cls.connect_user = cls.env['connect.user'].with_context(
            no_clear_cache=True, no_twilio_create=True).create({
                'user': cls.owner_user.id,
                'record_calls': False,
                'sip_enabled': False,
                'client_enabled': False,
            })
        cls.Settings = cls.env['connect.settings']
        set_system_param(cls.env, 'connect.api_url', 'https://odoo.example.com/')
        cls.Settings.invalidate_model(['api_url'])
        cls.Settings.set_param('twilio_edge', 'ashburn')

    def _channel(self, sid='CAREC1', status='in-progress'):
        call = self.env['connect.call'].with_context(
            tracking_disable=True).create({
                'caller': '+15551111111',
                'called': '+15552222222',
                'status': status,
                'direction': 'outgoing',
                'caller_user': self.owner_user.id,
            })
        return self.env['connect.channel'].with_context(
            tracking_disable=True).create({
                'sid': sid,
                'caller': '+15551111111',
                'called': '+15552222222',
                'status': status,
                'technical_direction': 'outbound-api',
                'caller_user': self.owner_user.id,
                'caller_pbx_user': self.connect_user.id,
                'call': call.id,
            })

    def _mock_client(self, recording_sid='RE123', active_calls=None):
        """Build a Twilio client mock.

        ``active_calls`` maps a call SID to the SID of a recording that is
        already running on that leg; every other leg reports no active
        recording.
        """
        active_calls = active_calls or {}
        created = MagicMock()
        created.sid = recording_sid
        recordings = MagicMock()
        recordings.create.return_value = created
        call_context = MagicMock()
        call_context.recordings = recordings
        client = MagicMock()
        requested = {'sid': None}

        def _calls(call_sid):
            requested['sid'] = call_sid
            return call_context

        # Mirror twilio.rest...call.recording.RecordingList.list(): it
        # filters by date only. A **kwargs stub would accept status= and hide
        # the TypeError the real library raises.
        def _list(date_created=None, date_created_before=None,
                  date_created_after=None, limit=None, page_size=None):
            running = active_calls.get(requested['sid'])
            recordings = []
            done = MagicMock()
            done.sid = 'REDONE'
            done.status = 'completed'
            recordings.append(done)
            if running:
                active = MagicMock()
                active.sid = running
                active.status = 'in-progress'
                recordings.append(active)
            return recordings

        client.calls.side_effect = _calls
        recordings.list.side_effect = _list
        return client, recordings

    def _link_parent(self, child, parent):
        """Attach ``child`` to ``parent`` the way a callflow dial does."""
        child.sudo().write({
            'parent_sid': parent.sid,
            'parent_channel': parent.id,
        })
        return child

    def test_sdk_creates_finds_and_stops_the_same_recording(self):
        account = 'AC' + '8' * 32
        self.Settings.set_param('account_sid', account)
        channel = self._channel('CA' + '7' * 32)
        channel.twilio_account_sid = account
        active = {'sid': 'RE' + '3' * 32, 'account_sid': account, 'call_sid': channel.sid,
                  'status': 'in-progress'}
        client = Client(account, 'fixture')
        user = self.env['connect.channel'].with_user(self.owner_user)
        payload = {'provider': 'twilio', 'channel_sid': channel.sid}
        with patch.object(type(self.Settings), 'get_client', return_value=client), \
                patch.object(client.http_client, 'request', side_effect=[
                    response(active, 201), response({'recordings': [active]}),
                    response(dict(active, status='stopped'))]) as http:
            for _ in range(2):
                self.assertEqual(user.start_softphone_recording(payload)['state'], 'on')
            self.assertEqual(user.stop_softphone_recording(payload)['state'], 'off')
        start, find, stop = http.call_args_list
        root = 'https://api.twilio.com/2010-04-01/Accounts/%s/Calls/%s/Recordings' % (account, channel.sid)
        self.assertEqual(start.args, ('POST', root + '.json'))
        self.assertEqual(start.kwargs['data']['RecordingChannels'], 'dual')
        self.assertEqual(start.kwargs['data']['RecordingStatusCallbackEvent'], ['completed', 'absent'])
        self.assertEqual(find.args, ('GET', root + '.json'))
        self.assertEqual(stop.args, ('POST', root + '/' + active['sid'] + '.json'))
        self.assertEqual(stop.kwargs['data']['Status'], 'stopped')

    def test_stop_after_the_other_party_stopped_the_recording(self):
        account = 'AC' + '8' * 32
        self.Settings.set_param('account_sid', account)
        channel = self._channel('CA' + '7' * 32)
        channel.twilio_account_sid = account
        done = {'sid': 'RE' + '3' * 32, 'account_sid': account, 'call_sid': channel.sid, 'status': 'completed'}
        client = Client(account, 'fixture')
        user = self.env['connect.channel'].with_user(self.owner_user)
        payload = {'provider': 'twilio', 'channel_sid': channel.sid}
        for ref, reply, method in ((done['sid'], response(done), 'GET'),
                                   (done['sid'], response({'code': 20404, 'message': 'Not found'}, 404), 'GET'),
                                   (False, response({'code': 20404, 'message': 'Not found'}, 404), 'POST')):
            channel.write({'recording_state': 'on', 'recording_control_ref': ref})
            with self.subTest(ref=ref), patch.object(type(self.Settings), 'get_client', return_value=client), \
                    patch.object(client.http_client, 'request', side_effect=[
                        response({'recordings': [done]}), reply]) as http:
                self.assertEqual(user.stop_softphone_recording(payload)['state'], 'off')
            self.assertEqual(http.call_args.args[0], method)

    def test_no_remote_action_after_an_account_switch(self):
        self.Settings.set_param('account_sid', 'AC' + '1' * 32)
        channel = self._channel('CA' + '3' * 32)
        channel.twilio_account_sid = 'AC' + '2' * 32
        user = self.env['connect.channel'].with_user(self.owner_user)
        with patch.object(type(self.Settings), 'get_client') as get:
            for action in (user.start_softphone_recording, user.stop_softphone_recording,
                           user.get_softphone_recording_state, user.forward_softphone_call):
                with self.assertRaises(AccessError):
                    action({'provider': 'twilio', 'channel_sid': channel.sid, 'number': '100'})
            get.assert_not_called()

    def test_failed_or_mismatched_lookup_cannot_stop_another_recording(self):
        account = 'AC' + '8' * 32
        self.Settings.set_param('account_sid', account)
        channel = self._channel('CA' + '7' * 32)
        channel.twilio_account_sid = account
        active = {'sid': 'RE' + '3' * 32, 'account_sid': account,
                  'call_sid': channel.sid, 'status': 'in-progress'}
        client = Client(account, 'fixture')
        user = self.env['connect.channel'].with_user(self.owner_user)
        for reply in (response({'recordings': [active, dict(active, sid='RE' + '4' * 32)]}),
                      response({'recordings': [dict(active, account_sid='AC' + '9' * 32)]}),
                      response({'recordings': [dict(active, call_sid='CA' + '1' * 32)]}),
                      response({'message': 'sensitive data', 'code': 20429}, 429)):
            with patch.object(type(self.Settings), 'get_client', return_value=client), \
                    patch.object(client.http_client, 'request', return_value=reply) as http, \
                    self.assertRaises(UserError) as error:
                user.stop_softphone_recording({'provider': 'twilio', 'channel_sid': channel.sid})
            self.assertNotIn('sensitive', str(error.exception))
            http.assert_called_once()
            self.assertEqual(http.call_args.args[0], 'GET')

    def test_start_recording_creates_twilio_recording(self):
        channel = self._channel()
        client, recordings = self._mock_client()
        with patch.object(type(self.Settings), 'get_client',
                          return_value=client):
            result = self.env['connect.channel'].with_user(
                self.owner_user).start_softphone_recording({
                    'provider': 'twilio',
                    'channel_sid': channel.sid,
                })
        self.assertEqual(result['state'], 'on')
        self.assertEqual(channel.sudo().recording_control_ref, 'RE123')
        client.calls.assert_called_with(channel.sid)
        self.assertEqual(recordings.create.call_args.kwargs[
            'recording_channels'], 'dual')

    def test_stop_recording_uses_current_when_no_ref(self):
        channel = self._channel('CAREC2')
        client, recordings = self._mock_client()
        with patch.object(type(self.Settings), 'get_client',
                          return_value=client):
            result = self.env['connect.channel'].with_user(
                self.owner_user).stop_softphone_recording({
                    'provider': 'twilio',
                    'channel_sid': channel.sid,
                })
        self.assertEqual(result['state'], 'off')
        recordings.assert_called_with('Twilio.CURRENT')
        recordings.return_value.update.assert_called_with(status='stopped')

    def test_stop_recording_uses_stored_ref(self):
        channel = self._channel('CAREC3')
        channel.sudo().recording_control_ref = 'REABC'
        client, recordings = self._mock_client()
        with patch.object(type(self.Settings), 'get_client',
                          return_value=client):
            self.env['connect.channel'].with_user(
                self.owner_user).stop_softphone_recording({
                    'provider': 'twilio',
                    'channel_sid': channel.sid,
                })
        recordings.assert_called_with('REABC')

    def test_recording_state_follows_twilio_not_user_preference(self):
        """The per-user Record Calls flag must not drive the live state."""
        self.connect_user.record_calls = True
        channel = self._channel('CARECDEFAULT')
        client, recordings = self._mock_client()
        with patch.object(type(self.Settings), 'get_client',
                          return_value=client):
            state = self.env['connect.channel'].with_user(
                self.owner_user).get_softphone_recording_state({
                    'provider': 'twilio',
                    'channel_sid': channel.sid,
                })
        self.assertEqual(state['state'], 'off')
        # The API is asked for the call's recordings and the running one is
        # picked here; status= is not a parameter of that endpoint.
        self.assertNotIn('status', recordings.list.call_args.kwargs)

    def test_a_finished_recording_does_not_report_on(self):
        """Every call has completed recordings once it has been recorded."""
        channel = self._channel('CARECDONE')
        client, __ = self._mock_client()

        with patch.object(type(self.Settings), 'get_client',
                          return_value=client):
            state = self.env['connect.channel'].with_user(
                self.owner_user).get_softphone_recording_state({
                    'provider': 'twilio',
                    'channel_sid': channel.sid,
                })

        self.assertEqual(state['state'], 'off')
        self.assertEqual(state['recording_ref'], '')

    def test_recording_state_reports_on_for_this_leg(self):
        channel = self._channel('CARECLIVE')
        client, recordings = self._mock_client(
            active_calls={'CARECLIVE': 'RELIVE'})
        with patch.object(type(self.Settings), 'get_client',
                          return_value=client):
            state = self.env['connect.channel'].with_user(
                self.owner_user).get_softphone_recording_state({
                    'provider': 'twilio',
                    'channel_sid': channel.sid,
                })
        self.assertEqual(state['state'], 'on')
        self.assertEqual(state['recording_ref'], 'RELIVE')

    def test_callflow_recording_on_parent_leg_reports_on(self):
        """A callflow records on the leg running <Dial record=...>.

        That is the parent leg, while the softphone holds the client child
        leg, so the child must look up the chain before reporting 'off'.
        """
        parent = self._channel('CAFLOWPARENT')
        child = self._link_parent(self._channel('CAFLOWCHILD'), parent)
        client, recordings = self._mock_client(
            active_calls={'CAFLOWPARENT': 'REFLOW'})
        with patch.object(type(self.Settings), 'get_client',
                          return_value=client):
            state = self.env['connect.channel'].with_user(
                self.owner_user).get_softphone_recording_state({
                    'provider': 'twilio',
                    'channel_sid': child.sid,
                })
        self.assertEqual(state['state'], 'on')
        self.assertEqual(state['recording_ref'], 'REFLOW')

    def test_stop_targets_the_leg_that_carries_the_recording(self):
        parent = self._channel('CASTOPPARENT')
        child = self._link_parent(self._channel('CASTOPCHILD'), parent)
        client, recordings = self._mock_client(
            active_calls={'CASTOPPARENT': 'RESTOPFLOW'})
        with patch.object(type(self.Settings), 'get_client',
                          return_value=client):
            state = self.env['connect.channel'].with_user(
                self.owner_user).stop_softphone_recording({
                    'provider': 'twilio',
                    'channel_sid': child.sid,
                })
        self.assertEqual(state['state'], 'off')
        client.calls.assert_called_with('CASTOPPARENT')
        recordings.assert_called_with('RESTOPFLOW')
        recordings.return_value.update.assert_called_with(status='stopped')

    def test_recording_parent_requires_its_own_access_and_account(self):
        parent = self._channel('CAFOREIGN')
        child = self._link_parent(self._channel('CALOCAL'), parent)
        user = self.env['connect.channel'].with_user(self.owner_user)
        payload = {'provider': 'twilio', 'channel_sid': child.sid}
        with patch.object(type(self.Settings), 'get_client') as get:
            parent.twilio_account_sid = 'AC' + '0' * 32
            with self.assertRaises(AccessError):
                user.stop_softphone_recording(payload)
            parent.twilio_account_sid = False
            parent.caller_user = self.other_user
            parent.call.caller_user = self.other_user
            with self.assertRaises(AccessError):
                user.stop_softphone_recording(payload)
            get.return_value.calls.assert_not_called()

    def test_recording_state_stays_off_when_twilio_is_unreachable(self):
        channel = self._channel('CARECNOAUTO')
        client = MagicMock()
        client.calls.side_effect = Exception('boom')
        with patch.object(type(self.Settings), 'get_client',
                          return_value=client):
            state = self.env['connect.channel'].with_user(
                self.owner_user).get_softphone_recording_state({
                    'provider': 'twilio',
                    'channel_sid': channel.sid,
                })
        self.assertEqual(state['state'], 'off')

    def test_other_user_cannot_control_recording(self):
        channel = self._channel('CAREC4')
        with self.assertRaises(AccessError):
            self.env['connect.channel'].with_user(
                self.other_user).start_softphone_recording({
                    'provider': 'twilio',
                    'channel_sid': channel.sid,
                })

    def test_completed_call_cannot_start_recording(self):
        channel = self._channel('CAREC5', status='completed')
        with self.assertRaises(UserError):
            self.env['connect.channel'].with_user(
                self.owner_user).start_softphone_recording({
                    'provider': 'twilio',
                    'channel_sid': channel.sid,
                })

    def _audio(self):
        account = 'AC' + '1' * 32
        self.Settings.set_param('account_sid', account)
        channel = self._channel('CA' + 'a' * 32, 'completed')
        channel.twilio_account_sid = account
        sid = 'RE' + 'b' * 32
        url = 'https://api.twilio.com/2010-04-01/Accounts/%s/Recordings/%s' % (account, sid)
        row = dict(account_sid=account, sid=sid, call_sid=channel.sid, source='DialVerb',
                   media_url=url, duration='51', status='completed')
        form = dict(AccountSid=account, CallSid=channel.sid, RecordingSid=sid, RecordingStatus='completed',
                    RecordingUrl='https://invalid.example/untrusted', RecordingDuration='99')
        return Client(account, 'fixture'), channel, row, form

    def test_recording_and_voicemail_callbacks_are_private(self):
        records = self.env['connect.recording'].with_user(self.owner_user).sudo()
        calls = self.env['connect.call'].with_user(self.owner_user).sudo()
        with patch.object(type(self.Settings), 'get_client') as get:
            with self.assertRaises(AccessError):
                records.on_recording_status({})
            with self.assertRaises(AccessError):
                calls.on_vm_recording_status({})
            with self.assertRaises(AccessError):
                records.sync()
            get.assert_not_called()

    def test_recording_parent_duplicate_and_admin_refresh(self):
        client, channel, row, form = self._audio()
        child = self._link_parent(self._channel('CA' + 'c' * 32), channel)
        child.write({'twilio_account_sid': row['account_sid'], 'call': channel.call.id})
        form['CallSid'] = child.sid
        records = self.env['connect.recording']
        webhook = records.with_user(self.env.ref('connect.user_connect_webhook'))
        with patch.object(type(self.Settings), 'get_client', return_value=client), \
                patch.object(client.http_client, 'request', return_value=response(row)) as http:
            for _ in range(2):
                self.assertTrue(webhook.on_recording_status(form))
            self.assertEqual(http.call_count, 1)
            rec = records.search([('sid', '=', row['sid'])])
            self.assertEqual(rec.channel, channel)
            self.assertEqual(rec.call, channel.call)
            self.assertEqual(rec.duration, 51)
            self.assertEqual(rec.media_url, row['media_url'])
            self.assertEqual(rec.twilio_account_sid, row['account_sid'])
            rec.sync()
            self.assertEqual(http.call_count, 2)
            self.Settings.set_param('account_sid', 'AC' + 'e' * 32)
            with self.assertRaises(UserError):
                rec.sync()
            self.assertEqual(http.call_count, 2)

    def test_reject_other_audio_before_creating_a_record(self):
        client, channel, row, form = self._audio()
        records = self.env['connect.recording'].with_user(self.env.ref('connect.user_connect_webhook'))
        with patch.object(type(self.Settings), 'get_client', return_value=client), \
                patch.object(client.http_client, 'request') as http:
            for bad in [dict(AccountSid='ACother'), dict(RecordingSid='RE../../'),
                        dict(RecordingStatus='invalid'), dict(RecordingStatus='in-progress')]:
                self.assertFalse(records.on_recording_status(dict(form, **bad)))
            http.assert_not_called()
            for bad in [dict(account_sid='ACother'), dict(call_sid='CAother'), dict(sid='REother'),
                        dict(status='processing'), dict(conference_sid='CF' + 'f' * 32),
                        dict(media_url='https://api.twilio.com@untrusted.example/file')]:
                http.return_value = response(dict(row, **bad))
                with self.assertRaises(UserError):
                    records.on_recording_status(form)
            self.assertFalse(records.sudo().search([('sid', '=', row['sid'])]))
            self.assertFalse(channel.call.voicemail_url)
