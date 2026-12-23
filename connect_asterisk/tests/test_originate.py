# -*- coding: utf-8 -*-
"""Click-to-call originate tests with a mocked agent."""
from unittest.mock import patch, MagicMock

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

    def _originate(self, agent_payload=None, number='+1 555 123-4567',
                   **kwargs):
        payload = agent_payload or {'response': {'Response': 'Success'}}
        target = ('odoo.addons.connect_asterisk.models.settings'
                  '.requests.request')
        with patch(target, return_value=_agent_response(payload)) as mock:
            self.Settings.with_user(self.odoo_user).originate_call(
                number, **kwargs)
            if self.Settings.get_param('asterisk_managed'):
                mock.assert_not_called()
                # The registry cursors used by the postcommit callback must
                # share this test's uncommitted fixtures and savepoint.
                with self.enter_registry_test_mode(), patch('requests.post'):
                    self.env.cr.postcommit.run()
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

    def test_originate_uses_endpoint_context(self):
        self.endpoint.sudo().asterisk_originate_context = 'custom-ctx'
        mock = self._originate()
        action = mock.call_args.kwargs['json']['action']
        self.assertEqual(action['Context'], 'custom-ctx')

    def test_managed_originate_preserves_dial_string_and_requires_remote_answer(self):
        self.Settings.set_param('asterisk_managed', True)
        for raw, exact in [('+1 555 123-4567', '+15551234567'), ('00 (1555) 100', '001555100')]:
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
        self.Settings.set_param('asterisk_managed', True)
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
        self.Settings.set_param('asterisk_managed', True)
        with patch('odoo.addons.connect_asterisk.models.settings.requests.request') as send:
            self.Settings.with_user(self.odoo_user).originate_call('00202001')
            self.assertEqual(self.Channel.search([('called', '=', '00202001')]).status, 'queued')
            self.env.cr.postcommit.clear()
            self.env.cr.postcommit.run()
            send.assert_not_called()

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
