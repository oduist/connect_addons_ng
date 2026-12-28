# -*- coding: utf-8 -*-
from datetime import datetime, date, timedelta

import pytz

from odoo.exceptions import AccessError, ValidationError
from odoo.tests import tagged, new_test_user

from .common import ConnectTestCommon


@tagged('at_install', '-post_install')
class TestSchedule(ConnectTestCommon):
    """Working schedule evaluation engine.

    The calendar works Mon-Fri 08:00-12:00 and 13:00-17:00 in
    Europe/Zurich. All test dates are in August 2026 (CEST, UTC+2):
    local 08:00 == 06:00 UTC. 2026-08-10 is a Monday.
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        attendances = []
        for dayofweek in range(5):
            attendances.extend([
                (0, 0, {
                    'name': 'Morning', 'dayofweek': str(dayofweek),
                    'hour_from': 8.0, 'hour_to': 12.0,
                    'day_period': 'morning',
                }),
                (0, 0, {
                    'name': 'Afternoon', 'dayofweek': str(dayofweek),
                    'hour_from': 13.0, 'hour_to': 17.0,
                    'day_period': 'afternoon',
                }),
            ])
        cls.calendar = cls.env['resource.calendar'].create({
            'name': 'Office Hours',
            'tz': 'Europe/Zurich',
            'attendance_ids': attendances,
        })
        cls.schedule = cls.env['connect.schedule'].create({
            'name': 'Office',
            'calendar_id': cls.calendar.id,
        })

    def _status(self, at_dt):
        return self.schedule.get_status(at_dt=at_dt)

    def test_open_during_working_hours(self):
        # Wednesday 2026-08-12 09:00 local == 07:00 UTC.
        status = self._status(datetime(2026, 8, 12, 7, 0))
        self.assertTrue(status['available'])
        self.assertEqual(status['source'], 'schedule')
        # Open until 12:00 local == 10:00 UTC.
        self.assertEqual(status['until'], datetime(2026, 8, 12, 10, 0))

    def test_closed_lunch_and_evening(self):
        # Lunch break 12:30 local == 10:30 UTC.
        status = self._status(datetime(2026, 8, 12, 10, 30))
        self.assertFalse(status['available'])
        # Next open 13:00 local == 11:00 UTC same day.
        self.assertEqual(status['next_open'], datetime(2026, 8, 12, 11, 0))
        # Evening 20:00 local == 18:00 UTC -> next open Thursday 08:00.
        status = self._status(datetime(2026, 8, 12, 18, 0))
        self.assertFalse(status['available'])
        self.assertEqual(status['next_open'], datetime(2026, 8, 13, 6, 0))

    def test_closed_weekend_next_open_monday(self):
        # Saturday 2026-08-15 10:00 local.
        status = self._status(datetime(2026, 8, 15, 8, 0))
        self.assertFalse(status['available'])
        self.assertEqual(status['source'], 'schedule')
        # Next open Monday 2026-08-17 08:00 local == 06:00 UTC.
        self.assertEqual(status['next_open'], datetime(2026, 8, 17, 6, 0))

    def test_holiday_closes_day_with_prompt(self):
        # Friday 2026-08-14, full local day.
        self.env['resource.calendar.leaves'].create({
            'name': 'Swiss National Holiday',
            'calendar_id': self.calendar.id,
            'date_from': datetime(2026, 8, 13, 22, 0),
            'date_to': datetime(2026, 8, 14, 22, 0),
            'prompt_message': 'We are closed today.',
        })
        status = self._status(datetime(2026, 8, 14, 7, 0))
        self.assertFalse(status['available'])
        self.assertEqual(status['source'], 'holiday')
        self.assertEqual(status['label'], 'Swiss National Holiday')
        self.assertEqual(status['prompt_message'], 'We are closed today.')
        # Next open Monday.
        self.assertEqual(status['next_open'], datetime(2026, 8, 17, 6, 0))

    def test_partial_day_leave_shortens_hours(self):
        # Thursday 2026-08-13, leave 15:00-17:00 local == 13:00-15:00 UTC.
        self.env['resource.calendar.leaves'].create({
            'name': 'Team event',
            'calendar_id': self.calendar.id,
            'date_from': datetime(2026, 8, 13, 13, 0),
            'date_to': datetime(2026, 8, 13, 15, 0),
        })
        day = self.schedule.get_day_data(date(2026, 8, 13), 1)[0]
        # 08:00-12:00 and 13:00-15:00 remain.
        self.assertEqual(len(day['windows']), 2)
        self.assertEqual(day['windows'][1][1].hour, 15)
        self.assertEqual(day['label'], 'Team event')
        self.assertEqual(day['source'], 'schedule')
        # Open at 14:00 local, closed at 16:00 local.
        self.assertTrue(self._status(datetime(2026, 8, 13, 12, 0))['available'])
        status = self._status(datetime(2026, 8, 13, 14, 0))
        self.assertFalse(status['available'])
        self.assertEqual(status['source'], 'holiday')

    def test_overlapping_leaves_keep_their_own_hours(self):
        """Odoo returns overlapping leaves as one interval with both records."""
        # Friday 2026-08-14: 09:00-11:00 and 10:00-15:00 local.
        Leaves = self.env['resource.calendar.leaves']
        Leaves.create({
            'name': 'Training', 'calendar_id': self.calendar.id, 'prompt_message': 'Training.',
            'date_from': datetime(2026, 8, 14, 7, 0), 'date_to': datetime(2026, 8, 14, 9, 0)})
        Leaves.create({
            'name': 'Moving', 'calendar_id': self.calendar.id, 'prompt_message': 'Moving.',
            'date_from': datetime(2026, 8, 14, 8, 0), 'date_to': datetime(2026, 8, 14, 13, 0)})
        day = self.schedule.get_day_data(date(2026, 8, 14), 1)[0]
        self.assertEqual([leave.name for _s, _e, leave in day['leaves']], ['Training', 'Moving'])
        self.assertEqual([(s.hour, e.hour) for s, e in day['windows']], [(8, 9), (15, 17)])
        status = self._status(datetime(2026, 8, 14, 12, 0))
        self.assertEqual(status['label'], 'Moving')
        self.assertEqual(status['prompt_message'], 'Moving.')
        self.assertEqual(status['next_open'], datetime(2026, 8, 14, 13, 0))

    def test_special_day_overrides_holiday(self):
        self.env['resource.calendar.leaves'].create({
            'name': 'Swiss National Holiday',
            'calendar_id': self.calendar.id,
            'date_from': datetime(2026, 8, 13, 22, 0),
            'date_to': datetime(2026, 8, 14, 22, 0),
            'prompt_message': 'We are closed today.',
        })
        self.env['connect.schedule.special_day'].create({
            'name': 'Emergency line open',
            'date': date(2026, 8, 14),
            'work_from': 10.0,
            'work_to': 14.0,
            'schedule_ids': [(4, self.schedule.id)],
        })
        # 11:00 local == 09:00 UTC -> open despite the holiday.
        status = self._status(datetime(2026, 8, 14, 9, 0))
        self.assertTrue(status['available'])
        self.assertEqual(status['source'], 'special')
        # 09:00 local -> closed, but no holiday prompt: the special day
        # fully defines the date.
        status = self._status(datetime(2026, 8, 14, 7, 0))
        self.assertFalse(status['available'])
        self.assertEqual(status['source'], 'special')
        self.assertFalse(status['prompt_message'])
        # Next open is the special window at 10:00 local == 08:00 UTC.
        self.assertEqual(status['next_open'], datetime(2026, 8, 14, 8, 0))

    def test_special_day_extends_hours_on_weekend(self):
        self.env['connect.schedule.special_day'].create({
            'name': 'Saturday sale',
            'date': date(2026, 8, 15),
            'work_from': 9.0,
            'work_to': 11.0,
            'schedule_ids': [(4, self.schedule.id)],
        })
        # Saturday 10:00 local == 08:00 UTC -> open.
        status = self._status(datetime(2026, 8, 15, 8, 0))
        self.assertTrue(status['available'])
        self.assertEqual(status['source'], 'special')
        self.assertEqual(status['until'], datetime(2026, 8, 15, 9, 0))

    def test_multiple_special_windows_same_date(self):
        for hours in [(8.0, 12.0), (13.0, 16.0)]:
            self.env['connect.schedule.special_day'].create({
                'name': 'Window %s' % hours[0],
                'date': date(2026, 8, 15),
                'work_from': hours[0],
                'work_to': hours[1],
                'schedule_ids': [(4, self.schedule.id)],
            })
        day = self.schedule.get_day_data(date(2026, 8, 15), 1)[0]
        self.assertEqual(len(day['windows']), 2)
        self.assertEqual(day['source'], 'special')

    def test_special_day_overlap_rejected(self):
        self.env['connect.schedule.special_day'].create({
            'name': 'First',
            'date': date(2026, 8, 15),
            'work_from': 8.0,
            'work_to': 12.0,
            'schedule_ids': [(4, self.schedule.id)],
        })
        with self.assertRaises(ValidationError):
            self.env['connect.schedule.special_day'].create({
                'name': 'Second',
                'date': date(2026, 8, 15),
                'work_from': 11.0,
                'work_to': 14.0,
                'schedule_ids': [(4, self.schedule.id)],
            })

    def test_special_day_invalid_times_rejected(self):
        with self.assertRaises(ValidationError):
            self.env['connect.schedule.special_day'].create({
                'name': 'Backwards',
                'date': date(2026, 8, 15),
                'work_from': 14.0,
                'work_to': 10.0,
            })

    def test_slots_generated(self):
        slots = self.schedule.slot_ids
        self.assertTrue(slots)
        types = set(slots.mapped('slot_type'))
        # Working days produce available+schedule, weekends produce closed.
        self.assertIn('available', types)
        self.assertIn('schedule', types)
        self.assertIn('closed', types)
        # Weekend all-day closed markers exist.
        self.assertTrue(slots.filtered(
            lambda s: s.slot_type == 'closed' and s.allday))

    def test_slots_regenerated_on_special_day(self):
        # A date safely inside the slot horizon, in the calendar timezone
        # (the slots' UTC start may fall on the previous local date).
        target = datetime.now(pytz.timezone('Europe/Zurich')).date() + \
            timedelta(days=7)
        special = self.env['connect.schedule.special_day'].create({
            'name': 'Extra day',
            'date': target,
            'work_from': 20.0,
            'work_to': 22.0,
            'schedule_ids': [(4, self.schedule.id)],
        })
        self.assertTrue(self.schedule.slot_ids.filtered(
            lambda s: s.slot_type == 'special'))
        special.unlink()
        self.assertFalse(self.schedule.slot_ids.filtered(
            lambda s: s.slot_type == 'special'))

    def test_overlap_rejected_when_linked_from_schedule(self):
        days = self.env['connect.schedule.special_day'].create([
            {'name': 'First', 'date': date(2026, 8, 15), 'work_from': 8.0, 'work_to': 12.0},
            {'name': 'Second', 'date': date(2026, 8, 15), 'work_from': 11.0, 'work_to': 14.0},
        ])
        with self.assertRaises(ValidationError):
            self.schedule.write({'special_day_ids': [(6, 0, days.ids)]})

    def test_window_rounding_up_to_midnight(self):
        self.env['connect.schedule.special_day'].create({
            'name': 'Late', 'date': date(2026, 8, 15), 'work_from': 20.0, 'work_to': 23.995,
            'schedule_ids': [(4, self.schedule.id)],
        })
        day = self.schedule.get_day_data(date(2026, 8, 15), 1)[0]
        self.assertEqual(day['windows'][0][1].date(), date(2026, 8, 16))

    def test_slots_follow_schedule_name(self):
        self.schedule.name = 'Renamed'
        self.assertTrue(all(
            slot.name.startswith('Renamed: ') for slot in self.schedule.slot_ids))

    def test_slots_regenerated_on_working_hours_change(self):
        def regular_slots():
            return self.schedule.slot_ids.filtered(lambda s: s.slot_type == 'schedule')

        self.assertTrue(regular_slots())
        before = regular_slots().mapped('start')
        self.calendar.attendance_ids.filtered(
            lambda a: a.hour_from == 8.0).write({'hour_from': 9.0})
        after = regular_slots().mapped('start')
        self.assertNotEqual(before, after)
        self.calendar.tz = 'UTC'
        self.assertNotEqual(after, regular_slots().mapped('start'))
        self.calendar.write({'attendance_ids': [(5, 0, 0)]})
        self.assertFalse(regular_slots())

    def test_slots_follow_leave_without_calendar(self):
        """Odoo applies a global leave without a calendar to every calendar."""
        target = datetime.now(pytz.utc).date() + timedelta(days=7)
        leave = self.env['resource.calendar.leaves'].create({
            'name': 'Company day', 'calendar_id': False,
            'date_from': datetime.combine(target, datetime.min.time()),
            'date_to': datetime.combine(target, datetime.min.time()) + timedelta(hours=12),
        })
        self.assertIn('Office: Company day', self.schedule.slot_ids.mapped('name'))
        leave.unlink()
        self.assertNotIn('Office: Company day', self.schedule.slot_ids.mapped('name'))

    def test_overlapping_leaves_stay_separate(self):
        """Odoo 18 merges overlapping leaves into one interval."""
        self.env['resource.calendar.leaves'].create([
            {'name': 'Company day', 'calendar_id': False, 'prompt_message': 'Closed all day',
             'date_from': datetime(2026, 8, 11, 22, 0), 'date_to': datetime(2026, 8, 12, 21, 59, 59)},
            {'name': 'Inventory', 'calendar_id': self.calendar.id,
             'date_from': datetime(2026, 8, 12, 8, 0), 'date_to': datetime(2026, 8, 12, 10, 0)},
        ])
        day = self.schedule.get_day_data(date(2026, 8, 12), 1)[0]
        self.assertEqual([leave.name for _s, _e, leave in day['leaves']], ['Company day', 'Inventory'])
        self.assertEqual(day['leaves'][1][0].hour, 10)
        self.assertFalse(day['windows'])
        # 14:00 local, after the shorter leave.
        status = self._status(datetime(2026, 8, 12, 12, 0))
        self.assertEqual((status['label'], status['prompt_message']), ('Company day', 'Closed all day'))

    def test_full_day_leave_closes_round_the_clock_schedule(self):
        """A leave ending at 23:59:59 leaves no opening before midnight."""
        self.calendar.write({'attendance_ids': [(5, 0, 0)] + [
            (0, 0, {'name': 'Day', 'dayofweek': str(day), 'hour_from': 0.0, 'hour_to': 24.0})
            for day in range(7)]})
        # Friday 2026-08-14 00:00:00-23:59:59 local.
        self.env['resource.calendar.leaves'].create({
            'name': 'Holiday', 'calendar_id': self.calendar.id,
            'date_from': datetime(2026, 8, 13, 22, 0),
            'date_to': datetime(2026, 8, 14, 21, 59, 59),
        })
        day = self.schedule.get_day_data(date(2026, 8, 14), 1)[0]
        self.assertFalse(day['windows'])
        self.assertEqual(day['source'], 'holiday')
        status = self._status(datetime(2026, 8, 14, 7, 0))
        self.assertEqual(status['next_open'], datetime(2026, 8, 14, 22, 0))

    def test_all_day_slots_store_the_local_date(self):
        """The calendar view shows an all-day slot on its stored date."""
        self.calendar.tz = 'America/New_York'
        closed = self.schedule.slot_ids.filtered(lambda s: s.slot_type == 'closed')
        self.assertTrue(closed)
        for slot in closed:
            self.assertEqual(slot.start.time().isoformat(), '00:00:00')
            self.assertEqual(slot.start.date(), slot.stop.date())
            self.assertIn(slot.start.weekday(), (5, 6))

    def test_day_data_accepts_unfinished_special_day(self):
        """The form preview sees a new line before its name is entered."""
        draft = self.env['connect.schedule'].new({
            'name': 'Draft', 'calendar_id': self.calendar.id,
            'special_day_ids': [(0, 0, {
                'date': date(2026, 8, 15), 'work_from': -1.0, 'work_to': 2.0})],
        })
        day = draft.get_day_data(date(2026, 8, 15), 1)[0]
        self.assertEqual(day['source'], 'special')
        self.assertFalse(day['label'])
        self.assertEqual(day['windows'][0][0].hour, 0)

    def test_preview_html(self):
        self.assertIn('table', self.schedule.preview_html)

    def test_user_access(self):
        connect_user = new_test_user(
            self.env, login='connect_schedule_user',
            groups='base.group_user,connect.group_user')
        schedule = self.env['connect.schedule'].with_user(connect_user)
        self.assertTrue(schedule.search([], limit=1))
        with self.assertRaises(AccessError):
            schedule.create({
                'name': 'Nope', 'calendar_id': self.calendar.id})
        with self.assertRaises(AccessError):
            self.schedule.with_user(connect_user).write({'name': 'Nope'})
        with self.assertRaises(AccessError):
            self.schedule.with_user(connect_user).generate_slots()
