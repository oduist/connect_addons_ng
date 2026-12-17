from unittest.mock import patch

from odoo.tests import tagged
from odoo.tools.safe_eval import safe_eval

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
        self.call.invalidate_recordset()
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
        self.call.invalidate_recordset()
        self.assertIn('fa-envelope-o', self.call.voicemail_icon)

    def test_voicemail_widget_uses_internal_attachment_url_directly(self):
        """Internal voicemail attachment URLs should not be proxied."""
        self.env['connect.settings'].set_param('proxy_recordings', True)
        self.call.voicemail_url = (
            '/web/content?model=connect.recording&id=1'
            '&field=recording_attachment')
        self.call.invalidate_recordset()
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
        with self.mock_license_check(), self.mock_connect_reload_view():
            call_id = self.env['connect.call'].process_call_event(channel)
        self.assertTrue(call_id)
        self.assertTrue(channel.call)
        self.assertEqual(channel.call.direction, 'incoming')

    def test_process_call_event_no_channel(self):
        """Test process_call_event returns False with no channel."""
        with self.mock_license_check():
            result = self.env['connect.call'].process_call_event(None)
        self.assertFalse(result)

    def test_process_call_event_links_parent(self):
        """Test second-leg channel inherits call from parent."""
        parent = self._create_channel(
            'parent1',
            technical_direction='inbound',
            status='ringing',
        )
        with self.mock_license_check(), self.mock_connect_reload_view():
            self.env['connect.call'].process_call_event(parent)

        child = self._create_channel(
            'child1',
            technical_direction='outbound-dial',
            status='ringing',
            parent_channel=parent.id,
        )
        child.parent_channel = parent
        with self.mock_license_check(), self.mock_connect_reload_view():
            self.env['connect.call'].process_call_event(child)
        self.assertEqual(child.call.id, parent.call.id)

    def test_process_call_event_error_data(self):
        """Test error data is stored on the call."""
        channel = self._create_channel('err1', technical_direction='inbound', status='failed')
        error = {'error_code': '404', 'error_message': 'Not found'}
        with self.mock_license_check(), self.mock_connect_reload_view():
            self.env['connect.call'].process_call_event(channel, error_data=error)
        self.assertTrue(channel.call.has_error)
        self.assertEqual(channel.call.error_code, '404')

    def test_create_partner_button_action(self):
        """Test create_partner_button returns an action window."""
        result = self.call.create_partner_button()
        self.assertEqual(result['type'], 'ir.actions.act_window')
        self.assertEqual(result['res_model'], 'res.partner')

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
        with self.mock_license_check(), self.mock_connect_reload_view():
            for leg in (parent, child, canceled):
                self.env['connect.call'].process_call_event(leg)
        self.assertEqual(parent.call.status, 'completed')
        self.assertEqual(parent.call.answered_user, self.admin_user)

    def test_live_device_wins_over_a_failed_sibling(self):
        parent = self._create_channel('parallel-parent', status='in-progress')
        phone = self._create_channel('parallel-phone', status='ringing', parent_channel=parent.id)
        sibling = self._create_channel('parallel-sibling', status='busy', parent_channel=parent.id)
        with self.mock_license_check(), self.mock_connect_reload_view():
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

    def test_widget_identifies_current_recipient(self):
        self.call.called_users = self.admin_user | self.basic_user
        result = self.call.with_user(self.basic_user).sudo().get_widget_calls(
            [('id', '=', self.call.id)])
        self.assertEqual(result[0]['called_users'][0], self.basic_user.id)

    def test_analysis_uses_one_duration_per_call(self):
        second = self._create_call(duration=20)
        calls = self.call | second
        self.env['connect.channel'].create([
            {'call': second.id, 'sid': sid} for sid in ('parent-report', 'child-report')])
        def totals():
            return calls._read_group([('id', 'in', calls.ids)], [], [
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

    def test_analysis_company_domain_keeps_unmatched_calls(self):
        action = self.env.ref('connect.action_call_report')
        domain = safe_eval(action.domain, {'allowed_company_ids': self.env.companies.ids})
        shared = self._create_call(partner=self.partner.id)
        self.partner.company_id = False
        foreign = self.env['res.company'].create({'name': 'Other analysis company'})
        self.partner2.company_id = foreign
        excluded = self._create_call(partner=self.partner2.id)
        calls = shared | self.call | excluded
        self.assertEqual(calls.filtered_domain(domain), shared | self.call)
        self.assertEqual(calls.search(domain + [('id', 'in', calls.ids)]).sorted('id'),
                         self.call | shared)
