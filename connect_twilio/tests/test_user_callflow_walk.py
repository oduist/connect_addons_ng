# -*- coding: utf-8 -*-
"""Sequential ring walk of connect.user callflows.

Click-to-call renders the dialplan before the channel exists, so the walk
has to survive a render without a ledger call without ringing the same
device twice.
"""
from lxml import etree

from odoo.addons.connect import compat
from odoo.tests import tagged

from .common import TwilioTestCommon


@tagged('at_install', '-post_install')
class TestUserCallflowWalk(TwilioTestCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env['connect.settings'].sudo().set_param(
            'api_url', 'https://pbx.example.com/')
        cls.pbx_user = cls._create_connect_user('walk_user')
        cls.client_flow = cls.env['connect.twilio.user_callflow'].create({
            'user': cls.pbx_user.id,
            'prio': 1,
            'callflow_type': 'client',
            'method': 'render_client',
        })
        cls.sip_flow = cls.env['connect.twilio.user_callflow'].create({
            'user': cls.pbx_user.id,
            'prio': 2,
            'callflow_type': 'sip',
            'method': 'render_sip',
        })

    def test_render_without_call_uses_single_callflow(self):
        """A dialplan built before the channel exists dials one device only."""
        dialplan = self.pbx_user.render()

        self.assertEqual(dialplan.count('<Dial'), 1)
        self.assertIn('<Client', dialplan)
        self.assertNotIn('<Sip', dialplan)

    def test_render_without_call_marks_dialed_callflow(self):
        """The action URL carries the callflow that already rang."""
        dialplan = self.pbx_user.render()

        self.assertIn(
            'done_callflows={}'.format(self.client_flow.id), dialplan)

    def test_action_callback_advances_to_next_callflow(self):
        """An unanswered leg moves on to the next device, not back to the first."""
        dialplan = self.pbx_user.on_call_action(self.pbx_user.id, {
            'CallStatus': 'in-progress',
            'DialCallStatus': 'no-answer',
            'done_callflows': str(self.client_flow.id),
        })

        self.assertIn('<Sip', dialplan)
        self.assertNotIn('<Client', dialplan)
        self.assertIn('done_callflows={},{}'.format(
            self.client_flow.id, self.sip_flow.id), dialplan)

    def test_action_callback_stops_after_last_callflow(self):
        """The walk hangs up once every device has been tried."""
        dialplan = self.pbx_user.on_call_action(self.pbx_user.id, {
            'CallStatus': 'in-progress',
            'DialCallStatus': 'no-answer',
            'done_callflows': '{},{}'.format(
                self.client_flow.id, self.sip_flow.id),
        })

        self.assertIn('<Hangup', dialplan)
        self.assertNotIn('<Dial', dialplan)

    def test_answered_leg_ends_the_call(self):
        """Hanging up an answered leg must not ring the next device."""
        dialplan = self.pbx_user.on_call_action(self.pbx_user.id, {
            'CallStatus': 'in-progress',
            'DialCallStatus': 'completed',
            'done_callflows': str(self.client_flow.id),
        })

        self.assertIn('<Hangup', dialplan)
        self.assertNotIn('<Dial', dialplan)

    def test_caller_hangup_during_ring_ends_the_call(self):
        """A canceled leg means the caller gave up; stop the walk."""
        dialplan = self.pbx_user.on_call_action(self.pbx_user.id, {
            'CallStatus': 'completed',
            'DialCallStatus': 'canceled',
            'done_callflows': str(self.client_flow.id),
        })

        self.assertIn('<Hangup', dialplan)
        self.assertNotIn('<Dial', dialplan)

    def test_dialed_callflows_are_recorded_on_the_ledger(self):
        """Ids carried by the action URL land in the ledger bookkeeping."""
        call = self.env['connect.call'].create({})
        channel = self.env['connect.channel'].create({
            'sid': 'CAwalktest',
            'call': call.id,
        })

        self.pbx_user.on_call_action(self.pbx_user.id, {
            'CallSid': channel.sid,
            'CallStatus': 'in-progress',
            'DialCallStatus': 'no-answer',
            'done_callflows': str(self.client_flow.id),
        })

        done = self.env['connect.twilio.user_callflow_call'].search(
            [('call', '=', call.id)])
        self.assertIn(self.client_flow, done.mapped('callflow'))

    def test_voicemail_recording_returns_to_the_walk(self):
        """The finishing key must not reach the IVR that led to voicemail."""
        user = self._create_connect_user('walk_voicemail', voicemail_enabled=True, voicemail_prompt='Leave a message.')
        flow = self.env['connect.twilio.user_callflow'].search([('user', '=', user.id)])
        path = '/twilio/webhook/connect.user/call_action/%s' % user.id
        record = etree.fromstring(user.render().encode()).find('Record')
        self.assertIn('%s?done_callflows=%s#' % (path, flow.id), record.get('action'))

        call = self.env['connect.call'].create({})
        channel = self.env['connect.channel'].create({'sid': 'CAwalkvoicemail', 'call': call.id})
        data = {'CallSid': channel.sid, 'CallStatus': 'in-progress'}
        record = etree.fromstring(user.render(data).encode()).find('Record')
        self.assertIn(path + '#', record.get('action'))
        finished = user.on_call_action(user.id, dict(data, Digits='#', RecordingDuration='4'))
        self.assertIn('<Hangup', finished)
        self.assertNotIn('<Record', finished)

    def test_caller_without_a_name_is_labelled(self):
        company = self.env['res.partner'].create({'name': 'Walk Company', 'is_company': True})
        address = self.env['res.partner'].create({'parent_id': company.id, 'type': 'invoice'})
        call = self.env['connect.call'].create({'partner': address.id})
        channel = self.env['connect.channel'].create({'sid': 'CAwalknameless', 'call': call.id})
        client = etree.fromstring(self.pbx_user.render(
            {'CallSid': channel.sid, 'Caller': '+12025550128'}).encode()).find('Dial/Client')
        names = [row.get('value') for row in client.findall('Parameter') if row.get('name') == 'CallerName']
        self.assertEqual(names, [address.display_name])

    def test_username_completes_a_phone_enabled_during_installation(self):
        user = self._create_connect_user('walk_upgraded', voicemail_enabled=False)
        domain = self.env['connect.twilio.domain'].create({'friendly_name': 'Walk', 'subdomain': 'walkupgraded'})
        # Column initialization fills the switch in SQL, so no constraint runs.
        self.env.cr.execute('UPDATE connect_user SET client_enabled = true WHERE id = %s', (user.id,))
        compat.invalidate_recordset(user, ['client_enabled'])
        flows = self.env['connect.twilio.user_callflow'].search([('user', '=', user.id)])
        self.assertFalse(flows)
        user.write({'username': 'walkupgraded', 'domain': domain.id})
        self.assertEqual(flows.search([('user', '=', user.id)]).mapped('callflow_type'), ['client'])

    def test_batch_callflow_update(self):
        users = self.pbx_user | self._create_connect_user('walk_second')
        users.write({'voicemail_enabled': True, 'sip_enabled': False, 'client_enabled': False})
        flows = self.env['connect.twilio.user_callflow'].search([
            ('user', 'in', users.ids),
            ('callflow_type', 'in', ['voicemail', 'sip', 'client']),
        ])
        self.assertEqual(set(flows.mapped('user').ids), set(users.ids))
        self.assertEqual(set(flows.mapped('callflow_type')), {'voicemail'})
        users.write({'voicemail_enabled': False})
        self.assertFalse(flows.exists())
