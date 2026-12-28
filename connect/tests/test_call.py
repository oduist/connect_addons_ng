from odoo.addons.connect import compat
from datetime import datetime
from unittest.mock import patch

from psycopg2.errors import SerializationFailure

from odoo.exceptions import AccessError
from odoo.tests import tagged
from odoo.tools import mute_logger

from .common import ConnectTestCommon


@tagged('at_install', '-post_install')
class TestCall(ConnectTestCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.call = cls._create_call(
            caller='+15551111111',
            called='+15552222222',
            duration=125,
            status='completed',
        )

    def test_create_call(self):
        """Test basic call creation."""
        self.assertTrue(self.call.id)
        self.assertEqual(self.call.caller, '+15551111111')
        self.assertEqual(self.call.called, '+15552222222')
        self.assertEqual(self.call.started_at, self.call.create_date)

    def test_event_time_is_first_leg_only(self):
        first = datetime(2025, 1, 25, 23, 59, 57)
        later = datetime(2025, 1, 26, 0, 0, 1)
        channel = self._create_channel('delayed-first')
        child = self._create_channel('delayed-second', parent_channel=channel.id)
        calls = self.env['connect.call']
        calls.process_call_event(channel, started_at=first)
        calls.process_call_event(child, started_at=later)
        calls.process_call_event(channel, started_at=later)
        self.assertEqual(channel.call, child.call)
        self.assertEqual(channel.call.started_at, first)
        self.assertNotEqual(channel.call.create_date, first)
        self.assertIn('2025-01-26 00:59:57', channel.call.with_context(tz='Europe/Warsaw').name)
        with self.assertRaises(AccessError):
            channel.call.with_user(self.basic_user).write({'started_at': later})

    def test_delayed_call_order_preserves_audit_time(self):
        recent = self._create_call(started_at='2025-01-26 00:00:01')
        late = self._create_call(started_at='2025-01-25 23:59:57')
        result = recent.get_widget_calls([('id', 'in', (recent | late).ids)])
        self.assertEqual([r['id'] for r in result], [recent.id, late.id])
        self.assertIn('create_date', result[0])
        self.assertIn('started_at', result[0])
        self.assertNotEqual(result[0]['create_date'], result[0]['started_at'])

    def test_duration_human(self):
        """Test duration_human computes HH:MM from seconds."""
        self.assertEqual(self.call.duration_human, '02:05')

    def test_duration_minutes(self):
        """Test duration_minutes computes float minutes."""
        self.assertAlmostEqual(self.call.duration_minutes, 125 / 60.0, places=2)

    def test_duration_zero(self):
        """Test duration_human for zero seconds."""
        call = self._create_call(duration=0)
        self.assertEqual(call.duration_human, '00:00')

    def test_duration_human_large(self):
        """Test duration_human for > 60 minutes."""
        call = self._create_call(duration=3661)
        self.assertEqual(call.duration_human, '61:01')

    def test_name_compute(self):
        """Test computed name includes status and direction."""
        name = self.call.name
        self.assertIn('Completed', name)

    def test_ref_with_partner(self):
        """Test ref points to partner when set."""
        self.call.partner = self.partner
        compat.invalidate_recordset(self.call)
        ref = self.call.ref
        self.assertTrue(ref)
        self.assertEqual(ref._name, 'res.partner')
        self.assertEqual(ref.id, self.partner.id)

    def test_ref_without_partner(self):
        """Test ref is False when no partner."""
        self.assertFalse(self.call.ref)

    def test_voicemail_icon_with_url(self):
        """Test voicemail icon shows when URL exists."""
        self.call.voicemail_url = 'https://example.com/vm.mp3'
        compat.invalidate_recordset(self.call)
        self.assertIn('fa-envelope-o', self.call.voicemail_icon)

    def test_voicemail_widget_uses_internal_attachment_url_directly(self):
        """Internal voicemail attachment URLs should not be proxied."""
        self.env['connect.settings'].set_param('proxy_recordings', True)
        self.call.voicemail_url = (
            '/web/content?model=connect.recording&id=1'
            '&field=recording_attachment')
        compat.invalidate_recordset(self.call)
        self.assertIn('/web/content?model=connect.recording', self.call.voicemail_widget)
        self.assertNotIn('/connect/voicemail/', self.call.voicemail_widget)

    def test_voicemail_icon_without_url(self):
        """Test voicemail icon is empty without URL."""
        self.assertEqual(self.call.voicemail_icon, '')

    def test_default_call_type(self):
        """Test default call_type is phone."""
        call = self._create_call()
        self.assertEqual(call.call_type, 'phone')

    def test_determine_direction_outbound_api(self):
        """Test outbound-api channels are outgoing."""
        channel = self._create_channel('ch1', technical_direction='outbound-api')
        direction = self.env['connect.call']._determine_direction(channel)
        self.assertEqual(direction, 'outgoing')

    def test_determine_direction_inbound_pbx_user(self):
        """Test inbound with caller PBX user is outgoing (click2call)."""
        connect_user = self._create_connect_user('diruser1')
        channel = self._create_channel(
            'ch2',
            technical_direction='inbound',
            caller_pbx_user=connect_user.id,
        )
        direction = self.env['connect.call']._determine_direction(channel)
        self.assertEqual(direction, 'outgoing')

    def test_determine_direction_inbound_no_user(self):
        """Test inbound without PBX user is incoming."""
        channel = self._create_channel('ch3', technical_direction='inbound')
        direction = self.env['connect.call']._determine_direction(channel)
        self.assertEqual(direction, 'incoming')

    def test_process_call_event_creates_call(self):
        """Test process_call_event creates a call from a first-leg channel."""
        channel = self._create_channel(
            'pce1',
            caller='+15550001111',
            called='+15550002222',
            technical_direction='inbound',
            status='ringing',
        )
        with self.mock_connect_reload_view():
            call_id = self.env['connect.call'].process_call_event(channel)
        self.assertTrue(call_id)
        self.assertTrue(channel.call)
        self.assertEqual(channel.call.direction, 'incoming')

    def test_process_call_event_no_channel(self):
        """Test process_call_event returns False with no channel."""
        result = self.env['connect.call'].process_call_event(None)
        self.assertFalse(result)

    def test_process_call_event_links_parent(self):
        """Test second-leg channel inherits call from parent."""
        parent = self._create_channel(
            'parent1',
            technical_direction='inbound',
            status='ringing',
        )
        with self.mock_connect_reload_view():
            self.env['connect.call'].process_call_event(parent)

        child = self._create_channel(
            'child1',
            technical_direction='outbound-dial',
            status='ringing',
            parent_channel=parent.id,
        )
        child.parent_channel = parent
        with self.mock_connect_reload_view():
            self.env['connect.call'].process_call_event(child)
        self.assertEqual(child.call.id, parent.call.id)

    def test_incomplete_root_keeps_ledger_without_business_side_effects(self):
        root = self._create_channel('incomplete-root', status='completed', duration=7)
        child = self._create_channel('incomplete-child', status='busy', parent_channel=root.id)
        calls = self.env['connect.call']
        with self.mock_connect_reload_view(), \
                patch.object(type(root), '_ready_for_registration', autospec=True,
                             side_effect=lambda leg: leg != root), \
                patch.object(type(calls), '_match_call_records') as match, \
                patch.object(type(calls), 'register_call') as register:
            calls.process_call_event(root)
            calls.process_call_event(child)
            self.assertTrue(root.call)
            self.assertEqual(root.call, child.call)
            self.assertEqual(root.call.duration, 7)
            match.assert_not_called()
            register.assert_not_called()

    def test_process_call_event_error_data(self):
        """Test error data is stored on the call."""
        channel = self._create_channel('err1', technical_direction='inbound', status='failed')
        error = {'error_code': '404', 'error_message': 'Not found'}
        with self.mock_connect_reload_view():
            self.env['connect.call'].process_call_event(channel, error_data=error)
        self.assertTrue(channel.call.has_error)
        self.assertEqual(channel.call.error_code, '404')

    def test_create_partner_button_action(self):
        """Test create_partner_button returns an action window."""
        result = self.call.create_partner_button()
        self.assertEqual(result['type'], 'ir.actions.act_window')
        self.assertEqual(result['res_model'], 'res.partner')

    def test_partner_action_uses_only_the_contact_number(self):
        for direction, number in [('incoming', self.call.caller), ('outgoing', self.call.called)]:
            self.call.direction = direction
            self.assertEqual(self.call._get_contact_number(), number)
            self.assertEqual(self.call.create_partner_button()['context']['default_phone'], number)
        with patch.object(type(self.call), '_get_contact_number', return_value=False), \
                patch.object(type(self.env['res.partner']), 'get_partner_by_number') as lookup:
            self.assertNotIn('default_phone', self.call.create_partner_button()['context'])
            lookup.assert_not_called()

    def test_partner_action_skips_a_contact_the_user_cannot_read(self):
        partners = type(self.env['res.partner'])
        with patch.object(partners, 'get_partner_by_number', return_value=self.partner.sudo()), \
                patch.object(compat, 'has_access', return_value=False):
            self.assertFalse(self.call.create_partner_button()['res_id'])
        self.assertFalse(self.call.partner)

    def test_redial_reaches_the_other_party(self):
        self.call.write({'caller': '101', 'called': '102', 'caller_user': self.admin_user.id,
                         'called_users': [(4, self.basic_user.id)]})
        with patch.object(type(self.env['connect.settings']), 'originate_call') as originate:
            for direction, user, number in [
                    ('outgoing', self.admin_user, '102'), ('incoming', self.basic_user, '101'),
                    ('internal', self.admin_user, '102'), ('internal', self.basic_user, '101')]:
                self.call.direction = direction
                self.call.with_user(user).sudo().redial()
                self.assertEqual(originate.call_args.kwargs['number'], number)

    def test_user_cannot_point_the_voicemail_proxy_elsewhere(self):
        agent = self._create_connect_user('voicemail-owner').user
        self.call.caller_user = agent
        with self.assertRaises(AccessError):
            self.call.with_user(agent).write({'voicemail_url': 'http://localhost/private'})
        created = self.call.with_user(agent).with_context(tracking_disable=True).create(
            {'caller_user': agent.id, 'voicemail_url': 'http://localhost/private'})
        self.assertFalse(created.voicemail_url)
        webhook = self.env.ref('connect.user_connect_webhook')
        self.call.with_user(webhook).write({'voicemail_url': 'https://example.com/vm.mp3'})
        self.assertEqual(self.call.voicemail_url, 'https://example.com/vm.mp3')

    def test_child_without_a_number_keeps_the_dialed_destination(self):
        parent = self._create_channel('dialed-root', technical_direction='outbound-api')
        child = self._create_channel('dialed-child', called='', parent_channel=parent.id)
        with self.mock_connect_reload_view():
            for leg in (parent, child):
                self.env['connect.call'].process_call_event(leg)
        self.assertEqual(parent.call.called, '+15552222222')

    def test_sip_name_of_a_child_keeps_the_dialed_extension(self):
        """Refreshing a call to an AI agent reports the leg to its SIP address."""
        parent = self._create_channel('agent-root', called='500', technical_direction='outbound-api')
        child = self._create_channel(
            'agent-child', called='sip:agent_01ab@sip.example.com:5060;transport=tcp', parent_channel=parent.id)
        number = self._create_channel('number-child', called='+15553333333', parent_channel=parent.id)
        with self.mock_connect_reload_view():
            for leg in (parent, child):
                self.env['connect.call'].process_call_event(leg)
            self.assertEqual(parent.call.called, '500')
            self.env['connect.call'].process_call_event(number)
        self.assertEqual(parent.call.called, '+15553333333')

    def test_registration_replays_conflicts_and_survives_failed_posts(self):
        partners = type(self.env['res.partner'])
        with patch.object(partners, 'message_post', side_effect=SerializationFailure()), \
                self.assertRaises(SerializationFailure):
            self.call.register_call_post_message(self.partner, body='Call')

        def broken_query(record, **kwargs):
            record.env.cr.execute('SELECT * FROM connect_missing_table')

        with patch.object(partners, 'message_post', broken_query), \
                mute_logger('odoo.sql_db', 'odoo.addons.connect.models.call'):
            self.call.register_call_post_message(self.partner, body='Call')
        self.env.cr.execute('SELECT 1')

    def test_transfer_button_action(self):
        """Test transfer_button returns an action window."""
        result = self.call.transfer_button()
        self.assertEqual(result['type'], 'ir.actions.act_window')
        self.assertEqual(result['res_model'], 'connect.transfer_wizard')

    def test_get_widget_fields(self):
        """Test get_widget_fields returns expected fields."""
        fields_list = self.call.get_widget_fields()
        self.assertIn('caller', fields_list)
        self.assertIn('called', fields_list)
        self.assertIn('direction', fields_list)
        self.assertIn('partner', fields_list)

    def test_recording_data_no_recording(self):
        """Test recording data is empty when no recordings."""
        self.assertFalse(self.call.recording)
        self.assertEqual(self.call.transcript, '')
        self.assertEqual(self.call.recording_widget, '')

    def test_answered_leg_wins_over_canceled_sibling(self):
        agent = self._create_connect_user('answered', self.admin_user)
        parent = self._create_channel('ring-parent', status='completed')
        child = self._create_channel('answered', status='completed',
                                     parent_channel=parent.id, called_pbx_user=agent.id)
        canceled = self._create_channel('canceled', status='canceled', parent_channel=parent.id)
        with self.mock_connect_reload_view():
            for leg in (parent, child, canceled):
                self.env['connect.call'].process_call_event(leg)
        self.assertEqual(parent.call.status, 'completed')
        self.assertEqual(parent.call.answered_user, self.admin_user)

    def test_live_device_wins_over_a_failed_sibling(self):
        parent = self._create_channel('parallel-parent', status='in-progress')
        phone = self._create_channel('parallel-phone', status='ringing', parent_channel=parent.id)
        sibling = self._create_channel('parallel-sibling', status='busy', parent_channel=parent.id)
        with self.mock_connect_reload_view():
            for leg in (parent, phone, sibling):
                self.env['connect.call'].process_call_event(leg)
            self.assertEqual(parent.call.status, 'ringing')
            phone.status = 'in-progress'
            self.env['connect.call'].process_call_event(phone)
            self.env['connect.call'].process_call_event(sibling)
            self.assertEqual(parent.call.status, 'in-progress')
            phone.status = 'completed'
            self.env['connect.call'].process_call_event(phone)
            self.assertEqual(parent.call.status, 'completed')

    def test_parent_duration_and_late_child_after_disconnect(self):
        phone = self._create_channel('early-child', status='in-progress', duration=1)
        parent = self._create_channel('later-parent', status='completed', duration=32)
        phone.parent_channel = parent
        with self.mock_connect_reload_view():
            calls = self.env['connect.call']
            calls.process_call_event(parent)
            for status in ('ringing', 'in-progress', 'completed'):
                phone.status = status
                calls.process_call_event(phone)
                self.assertEqual(parent.call.status, 'completed')
                self.assertEqual(parent.call.duration, 32)
        self.assertEqual(phone.call, parent.call)

    def test_widget_identifies_current_recipient(self):
        self.call.called_users = self.admin_user | self.basic_user
        result = self.call.with_user(self.basic_user).sudo().get_widget_calls(
            [('id', '=', self.call.id)])
        self.assertEqual(result[0]['called_users'][0], self.basic_user.id)
        self.assertTrue(result[0]['has_contact_number'])

    def test_analysis_uses_one_duration_per_call(self):
        second = self._create_call(duration=20)
        calls = self.call | second
        self.env['connect.channel'].create([
            {'call': second.id, 'sid': sid} for sid in ('parent-report', 'child-report')])
        def totals():
            return compat.read_group(calls, [('id', 'in', calls.ids)], [], [
                '__count', 'duration:sum', 'average_seconds:avg'])
        self.assertEqual(totals(), [(2, 145, 72.5)])
        second.duration = 25
        self.assertEqual(totals(), [(2, 150, 75.0)])

    def test_analysis_recording_filter_and_contact_country(self):
        self.partner.country_id = self.env.ref('base.pl')
        self.call.partner = self.partner
        self.assertEqual(self.call.contact_country, self.partner.country_id)
        domain = [('id', '=', self.call.id), ('recording_ids', '!=', False)]
        self.assertFalse(self.call.search(domain))
        self.env['connect.recording'].create({'call': self.call.id})
        self.assertEqual(self.call.search(domain), self.call)
