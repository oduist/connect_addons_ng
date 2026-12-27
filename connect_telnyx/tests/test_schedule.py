from datetime import datetime
from unittest.mock import patch
from xml.etree import ElementTree

from odoo import fields
from odoo.exceptions import ValidationError
from odoo.tests import tagged

from ..models.queue_agent import SIGNED_DOMAIN
from .common import TelnyxTestCommon


@tagged('post_install', '-at_install')
class TestTelnyxSchedule(TelnyxTestCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # A Sunday night shift through Monday 08:00 in Zurich.
        cls.calendar = cls.env['resource.calendar'].create({
            'name': 'Night shift', 'tz': 'Europe/Zurich',
            'attendance_ids': [
                (0, 0, {'name': 'Evening', 'dayofweek': '6', 'day_period': 'afternoon',
                        'hour_from': 22, 'hour_to': 24}),
                (0, 0, {'name': 'Morning', 'dayofweek': '0', 'day_period': 'morning',
                        'hour_from': 0, 'hour_to': 8}),
            ],
        })
        cls.schedule = cls.env['connect.schedule'].create({
            'name': 'Night shift', 'calendar_id': cls.calendar.id,
        })
        cls.flow = cls.env['connect.telnyx.callflow'].create({
            'name': 'Office', 'gather_input': True, 'prompt_message': 'Open now',
        })
        cls.number = cls.env['connect.telnyx.number'].create({
            'phone_number': '+12025550180', 'destination': 'callflow',
            'callflow': cls.flow.id, 'schedule_id': cls.schedule.id,
            'closed_message': 'Closed & returning soon',
        })

    def _render(self, at, **params):
        request = {'To': self.number.phone_number, 'From': '+12025550181'}
        with patch.object(fields.Datetime, 'now', return_value=datetime.fromisoformat(at)):
            result = self.env['connect.telnyx.number']._render_inbound(request, params)
        return ElementTree.fromstring(str(result))

    def test_calendar_boundaries_and_dst(self):
        for at, is_open in [
            ('2026-03-22 20:59', False), ('2026-03-22 21:00', True),
            ('2026-03-22 23:00', True), ('2026-03-23 06:59', True),
            ('2026-03-23 07:00', False), ('2026-03-29 20:00', True),
            ('2026-03-30 06:00', False),
        ]:
            with self.subTest(at=at):
                xml = self._render(at)
                if is_open:
                    self.assertEqual(xml.findtext('Gather/Say'), 'Open now')
                else:
                    self.assertEqual(xml.findtext('Say'), self.number.closed_message)
                    self.assertEqual([x.tag for x in xml], ['Say', 'Hangup'])

    def test_holiday_and_special_day_override(self):
        self.env['resource.calendar.leaves'].create({
            'name': 'Spring break', 'calendar_id': self.calendar.id,
            'date_from': datetime(2026, 3, 29, 22), 'date_to': datetime(2026, 3, 30, 22),
            'prompt_message': 'Holiday hours',
        })
        self.assertEqual(self._render('2026-03-30 04:00').findtext('Say'), 'Holiday hours')
        self.schedule.write({'special_day_ids': [(0, 0, {
            'name': 'Emergency cover', 'date': '2026-03-30', 'work_from': 6, 'work_to': 7,
        })]})
        self.assertIsNotNone(self._render('2026-03-30 04:00').find('Gather'))
        self.assertEqual(self._render('2026-03-30 05:00').findtext('Say'),
                         self.number.closed_message)

    def test_month_and_day_limits_use_calendar_date(self):
        self.number.write({'month_from': 11, 'month_to': 2, 'day_from': 25, 'day_to': 2})
        # UTC February 1 is already February 2 locally.
        self.assertIsNotNone(self._render('2026-02-01 23:15').find('Gather'))
        self.assertIsNone(self._render('2026-02-09 02:00').find('Gather'))
        # UTC November 30 is locally still November. March is out of season.
        self.assertIsNotNone(self._render('2026-11-30 02:00').find('Gather'))
        self.assertIsNone(self._render('2026-03-01 23:15').find('Gather'))
        self.number.day_to = 1
        self.assertIsNone(self._render('2026-02-01 23:15').find('Gather'))

    def test_signed_exception_holiday_range_and_following_route(self):
        holiday = datetime(2026, 3, 30, 4)
        self.env['resource.calendar.leaves'].create({
            'name': 'Office holiday', 'calendar_id': self.calendar.id,
            'date_from': datetime(2026, 3, 29, 22), 'date_to': datetime(2026, 3, 30, 22)})
        signed = self.number.with_user(self.env.ref('connect.user_connect_webhook')).sudo().with_context(
            telnyx_signed_domain=SIGNED_DOMAIN)

        def _render(sid, when=holiday):
            call = self.env['connect.call'].create({'status': 'in-progress', 'telnyx_logged': True})
            self.env['connect.channel'].create({'sid': sid, 'call': call.id, 'status': 'in-progress'})
            args = {'To': self.number.phone_number, 'From': '+12025550181', 'CallSid': sid}
            with patch.object(fields.Datetime, 'now', return_value=when):
                self.number._render(args)
                self.assertFalse(call.telnyx_hours_state)
                signed._render(args)
            self.assertEqual(call.telnyx_hours_at, when)
            return call

        closed = _render('check-holiday')
        self.assertEqual(closed.telnyx_hours_state, 'holiday')
        self.schedule.write({'special_day_ids': [(0, 0, {
            'name': 'Emergency cover', 'date': '2026-03-30', 'work_from': 6, 'work_to': 7})]})
        self.assertEqual(_render('check-special').telnyx_hours_state, 'special_open')
        self.assertEqual(_render('check-end', datetime(2026, 3, 30, 5)).telnyx_hours_state, 'special_closed')
        self.number.month_from = 4
        self.assertEqual(_render('check-range').telnyx_hours_state, 'range')
        self.number.month_from = 1
        self.flow.write({'schedule_id': self.schedule.id, 'day_from': 1, 'day_to': 19})
        through = _render('check-flow')
        self.assertEqual((through.telnyx_hours_point, through.telnyx_hours_state), ('callflow', 'range'))
        self.assertEqual(closed.telnyx_hours_state, 'holiday')
        through.write({'telnyx_route_reason': 'busy', 'status': 'completed'})
        self.assertEqual(through.telnyx_result, 'busy')
        self.assertEqual(through.telnyx_hours_state, 'range')

    def test_busy_agent_can_still_reach_a_scheduled_fallback(self):
        call = self.env['connect.call'].create({
            'status': 'busy', 'telnyx_logged': True, 'telnyx_route_reason': 'busy'})
        parent = self.env['connect.channel'].create({
            'sid': 'office-root', 'call': call.id, 'status': 'in-progress'})
        self.env['connect.channel'].create({
            'sid': 'office-phone', 'parent_channel': parent.id, 'call': call.id, 'status': 'busy'})
        self.flow.write({'schedule_id': self.schedule.id, 'closed_message': 'Office is closed.'})
        signed = self.flow.with_user(self.env.ref('connect.user_connect_webhook')).sudo().with_context(
            telnyx_signed_domain=SIGNED_DOMAIN)
        with patch.object(fields.Datetime, 'now', return_value=datetime(2026, 3, 30, 12)):
            self.assertIn('Office is closed.', str(signed._render({'CallSid': parent.sid})))
            self.assertEqual(call.telnyx_result, 'busy')
            self.assertEqual(call.telnyx_hours_state, 'closed')
            self.assertEqual(call.telnyx_hours_point, 'callflow')
            parent.status = 'completed'
            call.write({'status': 'in-progress', 'telnyx_hours_state': 'open', 'telnyx_hours_point': 'number'})
            signed._render({'CallSid': parent.sid})
            self.assertEqual(call.telnyx_hours_state, 'open')
            self.assertEqual(call.telnyx_hours_point, 'number')

    def test_invalid_ranges(self):
        for route in (self.number, self.flow):
            for field, value in [('month_from', 0), ('month_to', 13),
                                 ('day_from', -1), ('day_to', 32)]:
                with self.subTest(field=field), self.assertRaises(ValidationError):
                    route.write({field: value})

    def test_closed_flow_skips_salesperson_and_preserves_retry(self):
        self.number.schedule_id = False
        self.flow.write({'schedule_id': self.schedule.id, 'route_to_salesperson': True})
        with patch.object(type(self.flow), '_get_assigned_salesperson',
                          side_effect=AssertionError('Tried a salesperson while closed')):
            self.assertEqual([x.tag for x in self._render('2026-03-30 12:00')], ['Hangup'])
            with patch.object(type(self.schedule), 'get_status',
                              side_effect=AssertionError('Rechecked hours during an IVR retry')):
                retry = self.flow._gather_action(self.flow.id, {'Digits': '9'})
                self.assertIn('<Gather', str(retry))

    def test_number_hours_protect_matching_extension(self):
        self.number.write({'destination': False})
        self.env['connect.telnyx.exten'].create({
            'number': self.number.phone_number, 'dst': 'connect.telnyx.callflow,%d' % self.flow.id,
        })
        self.assertIsNotNone(self._render('2026-03-30 04:00').find('Gather'))
        self.assertIsNone(self._render('2026-03-30 12:00').find('Gather'))

    def test_closed_extension_and_loop_guard(self):
        ext = self.env['connect.telnyx.exten'].create({
            'number': '7192', 'dst': 'connect.telnyx.callflow,%d' % self.flow.id,
        })
        self.number.closed_exten = ext
        self.assertIsNotNone(self._render('2026-03-30 12:00').find('Gather'))
        self.flow.schedule_id = self.schedule
        with self.assertRaises(ValidationError):
            self.flow.closed_exten = ext
        # A later destination edit can close a loop without writing the flow.
        spare = self.env['connect.telnyx.exten'].create({'number': '7193'})
        self.flow.closed_exten = spare
        self.number.write({'closed_exten': False, 'schedule_id': False})
        ext.unlink()
        spare.write({'model': self.flow._name, 'res_id': self.flow.id})
        self.assertEqual([x.tag for x in self._render('2026-03-30 12:00')], ['Hangup'])

    def test_schedule_edit_stays_local(self):
        self.env['connect.settings'].set_param('telnyx_auto_sync', True)
        with patch.object(type(self.number), '_update_telnyx_number',
                          side_effect=AssertionError('Unexpected provider update')):
            self.number.write({'schedule_id': False})
        self.assertIsNotNone(self._render('2026-03-30 12:00').find('Gather'))
