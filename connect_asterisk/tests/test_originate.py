# -*- coding: utf-8 -*-
"""Click-to-call originate tests with a mocked agent."""
from odoo.addons.connect import compat
from contextlib import ExitStack
from datetime import timedelta
from unittest.mock import patch, MagicMock

import requests

from odoo import fields, release
from odoo.exceptions import UserError, ValidationError
from odoo.tests import tagged

from .common import AsteriskTestCommon


def _agent_response(payload, status=200):
    response = MagicMock()
    response.status_code = status
    response.json.return_value = payload
    response.text = str(payload)
    response.raise_for_status.return_value = None
    return response


@tagged('post_install', '-at_install', 'connect_asterisk')
class TestOriginate(AsteriskTestCommon):

    def _dispatch_after_commit(self):
        # The callback opens new cursors. Keep them on the test transaction
        # and reload changes made through those cursors before asserting.
        with ExitStack() as stack, patch('requests.post'):
            if release.version_info[0] >= 20:
                stack.enter_context(self.registry_test_mode())
            elif release.version_info[0] >= 19:
                stack.enter_context(self.enter_registry_test_mode())
            else:
                self.env['base'].flush()
                self.registry.enter_test_mode(self.env.cr)
                stack.callback(self.env['base'].invalidate_cache)
                stack.callback(self.registry.leave_test_mode)
            self.env.cr.postcommit.run()

    def _originate(self, agent_payload=None, number='+1 555 123-4567',
                   **kwargs):
        payload = agent_payload or {'response': {'Response': 'Success'}}
        target = ('odoo.addons.connect_asterisk.models.settings'
                  '.requests.request')
        with patch(target, return_value=_agent_response(payload)) as mock:
            self.Settings.with_user(self.odoo_user).originate_call(
                number, **kwargs)
            mock.assert_not_called()
            self._dispatch_after_commit()
        return mock

    def test_originate_creates_outbound_channel(self):
        mock = self._originate()
        self.assertEqual(mock.call_count, 1)
        action = mock.call_args.kwargs['json']['action']
        self.assertEqual(action['Action'], 'Originate')
        self.assertEqual(action['Channel'], 'PJSIP/101')
        self.assertEqual(action['Exten'], '15551234567')
        self.assertEqual(action['Async'], 'true')
        channel = self.Channel.search([('sid', '=', action['ChannelId'])])
        self.assertTrue(channel)
        self.assertEqual(channel.technical_direction, 'outbound-api')
        self.assertEqual(channel.status, 'queued')
        self.assertEqual(channel.caller_pbx_user, self.connect_user)
        self.assertEqual(channel.asterisk_channel, 'PJSIP/101')
        self.assertEqual(channel.call.direction, 'outgoing')

    def test_external_originate_waits_for_the_commit(self):
        self.env['connect.asterisk.endpoint'].create({
            'name': 'Second phone', 'connect_user_id': self.connect_user.id,
            'asterisk_channel': 'PJSIP/102'})
        mock = self._originate()
        self.assertEqual([c.kwargs['json']['action']['Channel'] for c in mock.call_args_list],
                         ['PJSIP/101', 'PJSIP/102'])
        with patch('odoo.addons.connect_asterisk.models.settings.requests.request') as send:
            self.Settings.with_user(self.odoo_user).originate_call('15551234567')
            self.env.cr.postcommit.clear()
            self.env.cr.postcommit.run()
            send.assert_not_called()

    def test_external_agent_failure_marks_the_call_failed(self):
        target = 'odoo.addons.connect_asterisk.models.settings.requests.request'
        with patch(target, side_effect=requests.ConnectionError()) as send:
            self.Settings.with_user(self.odoo_user).originate_call('15551234567')
            self._dispatch_after_commit()
        channel = self.Channel._asterisk_get(send.call_args.kwargs['json']['action']['ChannelId'])
        self.assertEqual(channel.status, 'failed')
        self.assertIn('Agent unreachable', channel.call.error_message)

    def test_originate_to_short_extension(self):
        mock = self._originate(number='10')
        action = mock.call_args.kwargs['json']['action']
        self.assertEqual(action['Exten'], '10')
        self.assertFalse(self.Channel._asterisk_get(action['ChannelId']).partner)

    def test_originate_uses_endpoint_context(self):
        self.endpoint.sudo().asterisk_originate_context = 'custom-ctx'
        mock = self._originate()
        action = mock.call_args.kwargs['json']['action']
        self.assertEqual(action['Context'], 'custom-ctx')

    def test_managed_originate_preserves_dial_string_and_requires_remote_answer(self):
        self._activate_phone()
        for raw, exact in [('+1 555 123-4567', '+15551234567'), ('00 (1555) 100', '001555100'),
                           ('01.23.45/67.89', '0123456789')]:
            mock = self._originate(number=raw)
            action = mock.call_args.kwargs['json']['action']
            self.assertEqual(action['Exten'], exact)
            sid = action['ChannelId']
            event = self._ami_event('Newchannel', sid, exten=exact, event_time=1700150000)
            self.Channel._on_ami_new_channel(event)
            self.Channel._on_ami_new_state(dict(event, ChannelStateDesc='Up'))
            self.Channel._on_ami_hangup(dict(event, Cause='21', EventTime=1700150010))
            root = self.Channel._asterisk_get(sid)
            self.assertEqual(root.call.status, 'failed')
            self.assertEqual(root.duration, 0)
        with self.assertRaises(ValidationError):
            self._originate(number='12+34')

    def test_managed_ami_error_after_commit_marks_only_queued_channels_failed(self):
        self._activate_phone()
        self.env.cr.postcommit.clear()
        mock = self._originate(agent_payload={'response': {'Response': 'Error', 'Message': 'Busy'}})
        sid = mock.call_args.kwargs['json']['action']['ChannelId']
        channel = self.Channel._asterisk_get(sid)
        self.assertEqual(channel.status, 'failed')
        self.assertIn('Busy', channel.call.error_message)
        channel.status = 'ringing'
        self.Settings._fail_asterisk_originate('Timeout', channel.id, self.odoo_user.id)
        self.assertEqual(channel.status, 'ringing')

    def test_managed_originate_is_cancelled_with_rolled_back_request(self):
        self._activate_phone()
        with patch('odoo.addons.connect_asterisk.models.settings.requests.request') as send:
            self.Settings.with_user(self.odoo_user).originate_call('00202001')
            self.assertEqual(self.Channel.search([('called', '=', '00202001')]).status, 'queued')
            self.env.cr.postcommit.clear()
            self.env.cr.postcommit.run()
            send.assert_not_called()

    def test_timeout_after_acceptance_keeps_the_call_for_delayed_ami_delivery(self):
        self._activate_phone()
        self.env.cr.postcommit.clear()
        target = 'odoo.addons.connect_asterisk.models.settings.requests.request'
        with patch(target, side_effect=requests.ReadTimeout()) as send:
            self.Settings.with_user(self.odoo_user).originate_call('+15551234567')
            self._dispatch_after_commit()
        send.assert_called_once()
        sid = send.call_args.kwargs['json']['action']['ChannelId']
        root = self.Channel._asterisk_get(sid)
        call = root.call
        self.assertEqual(root.status, 'queued')
        first = self._ami_event('Newchannel', sid, exten='+15551234567', event_time=1700150000)
        second = self._ami_event('Newchannel', 'carrier', channel='PJSIP/provider-3-001',
                                 linkedid=sid, event_time=1700150001)
        for leg, start in [(first, 1), (second, 3)]:
            self.Channel._on_ami_new_channel(leg)
            self.Channel._on_ami_new_state(dict(leg, ChannelStateDesc='Up', EventTime=1700150000 + start))
        for leg in (second, first):
            self.Channel._on_ami_hangup(dict(leg, Cause='16', EventTime=1700150033))
        self.assertEqual(self.Channel.search([('sid', '=', sid)]), root)
        self.assertEqual(call, root.call)
        self.assertEqual(call.status, 'completed')
        self.assertEqual(call.duration, 30)
        self.assertFalse(call.has_error)

    def test_unconfirmed_originate_requires_idle_connected_pbx_and_empty_outbox(self):
        settings = self._activate_phone()
        self.env.cr.postcommit.clear()
        mock = self._originate()
        root = self.Channel._asterisk_get(mock.call_args.kwargs['json']['action']['ChannelId'])
        idle = {'pending': 0, 'calls': '0 active channels\n0 active calls'}
        now = fields.Datetime.now()
        settings.write({'asterisk_last_heartbeat': now, 'asterisk_agent_status': 'UP — AMI connected'})
        settings._expire_asterisk_originates(idle)
        self.assertEqual(root.status, 'queued')
        root.flush()
        self.env.cr.execute('UPDATE connect_channel SET create_date = %s WHERE id = %s',
                            (now - timedelta(minutes=6), root.id))
        compat.invalidate_recordset(root, ['create_date'])
        for report in [dict(idle, pending=1), dict(idle, calls='10 active channels'), {'pending': 0}]:
            settings._expire_asterisk_originates(report)
            self.assertEqual(root.status, 'queued')
        settings.asterisk_last_heartbeat = now - timedelta(minutes=4)
        settings._expire_asterisk_originates(idle)
        self.assertEqual(root.status, 'queued')
        settings.asterisk_last_heartbeat = now
        settings._expire_asterisk_originates(idle)
        self.assertEqual(root.status, 'failed')
        self.assertIn('No call confirmation', root.call.error_message)

    def test_originate_bearer_header(self):
        mock = self._originate()
        headers = mock.call_args.kwargs['headers']
        self.assertTrue(headers['Authorization'].startswith('Bearer '))

    def test_newchannel_updates_pre_created_leg(self):
        mock = self._originate()
        action = mock.call_args.kwargs['json']['action']
        sid = action['ChannelId']
        self.Channel._on_ami_new_channel(self._ami_event(
            'Newchannel', sid, channel='PJSIP/101-000a',
            caller='101', exten='15551234567'))
        channels = self.Channel.search([('sid', '=', sid)])
        self.assertEqual(len(channels), 1)
        self.assertEqual(channels.technical_direction, 'outbound-api')
        self.assertEqual(channels.status, 'ringing')
        self.assertEqual(channels.call.direction, 'outgoing')

    def test_agent_error_marks_call_failed(self):
        mock = self._originate(agent_payload={
            'response': {'Response': 'Error',
                         'Message': 'Permission denied'}})
        action = mock.call_args.kwargs['json']['action']
        channel = self.Channel.search([('sid', '=', action['ChannelId'])])
        self.assertEqual(channel.status, 'failed')
        self.assertTrue(channel.call.has_error)
        self.assertIn('Permission denied', channel.call.error_message)

    def test_originate_response_failure_event(self):
        mock = self._originate()
        action = mock.call_args.kwargs['json']['action']
        sid = action['ChannelId']
        self.Channel._on_ami_originate_response_failure(self._ami_event(
            'OriginateResponse', sid, Response='Failure', Reason='0'))
        channel = self.Channel.search([('sid', '=', sid)])
        self.assertEqual(channel.status, 'failed')
        self.assertTrue(channel.call.has_error)
        # Success responses are ignored.
        self.assertFalse(self.Channel._on_ami_originate_response_failure(
            self._ami_event('OriginateResponse', 'x', Response='Success')))

    def test_record_name_stays_on_one_header_line(self):
        self.partner.name = 'Two\r\nlines'
        mock = self._originate(res_model='res.partner', res_id=self.partner.id)
        self.assertEqual(mock.call_args.kwargs['json']['action']['CallerID'],
                         'To: Two lines <15551234567>')

    def test_originate_without_pbx_user_raises(self):
        user = self.env['res.users'].create({
            'name': 'No PBX', 'login': 'ast_no_pbx'})
        with self.assertRaises(UserError):
            self.Settings.with_user(user).originate_call('15551234567')

    def test_originate_without_enabled_endpoint_raises(self):
        self.endpoint.sudo().asterisk_originate_enabled = False
        with self.assertRaises(ValidationError):
            self._originate()

    def test_disabled_provider_refuses_originate(self):
        self.Settings.set_param('asterisk_enabled', False)
        with self.assertRaisesRegex(ValidationError, 'Asterisk is disabled'):
            self._originate()

    def test_originate_empty_number_raises(self):
        with self.assertRaises(ValidationError):
            self.Settings.with_user(self.odoo_user).originate_call('')
