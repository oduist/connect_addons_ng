from datetime import datetime, time, timedelta
from unittest.mock import patch

from odoo import fields
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import TransactionCase, tagged
from odoo.tests.common import new_test_user


@tagged('post_install', '-at_install')
class TestTelnyxBooking(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.owner = new_test_user(cls.env, login='tnx_calendar_owner',
                                  groups='base.group_user,connect.group_user', tz='America/New_York')
        cls.peer = new_test_user(cls.env, login='tnx_calendar_peer',
                                 groups='base.group_user,connect.group_user')
        cls.staff = cls.env['connect.user'].with_context(
            no_telnyx_create=True, no_clear_cache=True).create({'user': cls.owner.id})
        cls.day = fields.Datetime.now().date() + timedelta(days=8)
        cls.calendar = cls.env['resource.calendar'].create({
            'name': 'Workshop', 'tz': 'Asia/Kolkata',
            'attendance_ids': [(0, 0, {
                'name': 'Service desk', 'dayofweek': str(cls.day.weekday()),
                'day_period': 'morning', 'hour_from': 9, 'hour_to': 12,
            })],
        })
        cls.schedule = cls.env['connect.schedule'].create({
            'name': 'Calendar booking slots', 'calendar_id': cls.calendar.id,
        })
        cls.assistant = cls.env['connect.telnyx.ai_assistant'].with_context(
            skip_telnyx_ai_sync=True).create({
                'name': 'Bookings', 'instructions': 'Confirm the appointment.',
                'sid': 'assistant-calendar-test', 'transfer_enabled': False,
                'booking_enabled': True, 'booking_schedule': cls.schedule.id,
                'booking_company': cls.env.company.id, 'booking_employee': cls.staff.id,
            })
        cls.call = cls.env['connect.call'].create({
            'caller': '+12025550129', 'called': '+12025550111',
            'routing_company_id': cls.env.company.id, 'telnyx_ai_assistant': cls.assistant.id,
            'direction': 'incoming', 'status': 'in-progress',
        })
        cls.sid = 'calendar-test-call'
        cls.env['connect.channel'].create({'sid': cls.sid, 'call': cls.call.id})
        cls.Booking = cls.env['connect.telnyx.booking']
        cls.start = datetime.combine(cls.day, time(3, 30))
        cls.stamp = cls.day.isoformat() + 'T09:00:00+05:30'
        cls.data = {'service': 'Brake inspection', 'start': cls.stamp, 'confirmed': True}

    def _act(self, name, **kwargs):
        return self.assistant._execute_tool(name, kwargs, self.sid)

    def _book(self):
        result = self._act('book_appointment', **self.data)
        self.assertTrue(result['ok'], result)
        return self.Booking.search([('reference', '=', result['reference'])])

    def _slots(self, **kw):
        return self._act('find_booking_slots', date=self.day.isoformat(), **kw)['slots']

    def _busy(self, **kwargs):
        return self.env['calendar.event'].with_context(dont_notify=True, skip_attendee_notification=True).create(dict({
            'name': 'Private meeting title', 'user_id': self.owner.id, 'privacy': 'private',
            'start': self.start, 'stop': self.start + timedelta(minutes=45),
            'partner_ids': [(6, 0, [self.owner.partner_id.id])],
        }, **kwargs))

    def test_calendar_tools_are_opt_in_and_time_aware(self):
        def names():
            return [t['webhook']['name'] for t in self.assistant._tool_payload() if 'webhook' in t]
        self.assertIn('move_appointment', names())
        self.assertIn('Asia/Kolkata', self.assistant._effective_instructions())
        self.assertIn('odoo_now_utc', self.assistant._partner_values(self.env['res.partner']))
        self.assertEqual(self._slots()[0], self.stamp)
        self.assistant.booking_enabled = False
        self.assertNotIn('book_appointment', names())
        self.assertFalse(self._act('book_appointment', **self.data)['ok'])
        with self.assertRaises(AccessError):
            self.assistant.with_user(self.owner).read(['booking_enabled'])

    def test_booking_and_replay_create_one_private_meeting_and_no_invitation(self):
        before = self.env['mail.mail'].search_count([])
        with patch('odoo.addons.connect_calendar_telnyx.models.booking.secrets.randbelow', return_value=31):
            row = self._book()
        self.assertEqual(row.reference, '00000031')
        self.assertEqual(self._book(), row)
        self.assertEqual(row.start_at, self.start)
        self.assertEqual(row.event_id.stop, self.start + timedelta(minutes=30))
        self.assertEqual(row.event_id.partner_ids, self.owner.partner_id)
        self.assertEqual(row.event_id.privacy, 'private')
        self.assertNotIn(row.phone, row.event_id.name)
        self.assertEqual(self.env['mail.mail'].search_count([]), before)
        self.assertEqual(self._slots()[0], self.day.isoformat() + 'T09:30:00+05:30')
        self.assertNotIn(self.stamp, self._slots())
        with self.assertRaises(UserError):
            row.event_id.write({'show_as': 'free'})
        with self.assertRaises(UserError):
            row.event_id.unlink()

    def test_private_attendee_conflict_is_rechecked_before_confirming(self):
        self.assertIn(self.stamp, self._slots())
        self._busy(user_id=self.peer.id, partner_ids=[(6, 0, [self.peer.partner_id.id, self.owner.partner_id.id])])
        slots = self._slots()
        self.assertEqual(slots[0], self.day.isoformat() + 'T09:45:00+05:30')
        self.assertNotIn('Private meeting title', str(slots))
        self.assertFalse(self._act('book_appointment', **self.data)['ok'])
        self.assertFalse(self.Booking.search([('source_call_id', '=', self.call.id)]))

    def test_holiday_and_special_window_override(self):
        self.env['resource.calendar.leaves'].create({
            'name': 'Closed', 'calendar_id': self.calendar.id, 'date_from': self.start - timedelta(days=1),
            'date_to': self.start + timedelta(days=1),
        })
        self.assertFalse(self._slots())
        self.env['connect.schedule.special_day'].create({
            'name': 'Special opening', 'date': self.day, 'work_from': 15, 'work_to': 15.5,
            'schedule_ids': [(4, self.schedule.id)],
        })
        self.assertEqual(self._slots(), [self.day.isoformat() + 'T15:00:00+05:30'])
        self.assertFalse(self._slots(after='15:15'))

    def test_free_events_do_not_block_but_all_day_events_do(self):
        self._busy(show_as='free')
        self.assertIn(self.stamp, self._slots())
        self._busy(allday=True, start_date=self.day, stop_date=self.day)
        self.assertFalse(self._slots())

    def test_explicit_confirmation_and_routed_identity_required(self):
        self.assertFalse(self._act('book_appointment', **dict(self.data, confirmed='yes'))['ok'])
        self.assertFalse(self._act('book_appointment', **dict(self.data, start=self.stamp[:-6]))['ok'])
        self.assertFalse(self._act('book_appointment', **dict(self.data, start=self.stamp[:-6] + '+02:00'))['ok'])
        self.assertFalse(self.assistant._execute_tool('book_appointment', self.data, 'unknown')['ok'])
        self.call.direction = 'outgoing'
        self.assertFalse(self._act('book_appointment', **self.data)['ok'])
        self.call.direction = 'incoming'
        self.call.status = 'completed'
        self.assertFalse(self._act('book_appointment', **self.data)['ok'])

    def test_move_cancel_same_phone_reference_and_confirmation(self):
        row = self._book()
        parameters = {'reference': row.reference, 'confirmed': True}
        later = self.day.isoformat() + 'T11:00:00+05:30'
        self.call.caller = '+12025550189'
        self.assertFalse(self._act('cancel_appointment', **parameters)['ok'])
        self.call.caller = row.phone
        self.assertFalse(self._act('cancel_appointment', reference='incorrect', confirmed=True)['ok'])
        self.assertFalse(self._act('cancel_appointment', reference=row.reference, confirmed=False)['ok'])
        self.assertTrue(self._act('move_appointment', start=later, **parameters)['ok'])
        self.assertEqual(row.event_id.start, self.start + timedelta(hours=2))
        self.assertIn(self.stamp, self._slots())
        self.assertTrue(self._act('cancel_appointment', **parameters)['ok'])
        self.assertFalse(row.event_id.active)
        self.assertEqual(row.state, 'canceled')
        self.assertIn(later, self._slots(after='11:00'))

    def test_employee_only_moves_own_booking_without_delete(self):
        row = self._book()
        own = row.with_user(self.owner)
        self.assertEqual(own.name, 'Brake inspection')
        self.assertFalse(self.Booking.with_user(self.peer).search([('id', '=', row.id)]))
        with self.assertRaises(AccessError):
            row.with_user(self.peer).action_cancel()
        with self.assertRaises(AccessError):
            own.unlink()
        with self.assertRaises(AccessError):
            own.user_id = self.peer
        with self.assertRaises(AccessError):
            own.phone = '+12025550111'
        own.proposed_at = self.start + timedelta(hours=1)
        own.action_move()
        self.assertEqual(row.start_at, self.start + timedelta(hours=1))
        own.action_cancel()
        self.assertEqual(row.state, 'canceled')

    def test_database_enforces_exclusivity_and_atomic_rollback(self):
        row = self._book()
        with patch('odoo.addons.connect_calendar_telnyx.models.booking.free_times', return_value=[self.start]):
            with self.assertRaises(ValidationError):
                self.Booking.create({
                    'name': 'Second caller', 'phone': '+12025550177', 'assistant_id': self.assistant.id,
                    'start_at': self.start,
                })
        self.assertTrue(row.event_id.active)
        self.assertEqual(self.Booking.search_count([('user_id', '=', self.owner.id)]), 1)
