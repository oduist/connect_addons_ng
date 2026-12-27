from odoo.addons.connect import compat
import ast
import base64
from datetime import datetime, time, timedelta
from unittest.mock import patch

from lxml import etree
from psycopg2.errors import DeadlockDetected, SerializationFailure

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
        cls.env['connect.channel'].create({'sid': cls.sid, 'call': cls.call.id, 'status': 'in-progress'})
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
        local = self.assistant._local_voice_writes()
        self.assertTrue({'book_appointment', 'move_appointment', 'cancel_appointment'} <= local)
        self.assertFalse({'find_booking_slots', 'send_service_images', 'check_order_status'} & local)
        self.assertIn('Asia/Kolkata', self.assistant._effective_instructions())
        self.assertIn('odoo_now_utc', self.assistant._partner_values(self.env['res.partner']))
        self.assertEqual(self._slots()[0], self.stamp)
        self.assistant.booking_enabled = False
        self.assertNotIn('book_appointment', names())
        self.assertFalse(self._act('book_appointment', **self.data)['ok'])
        with self.assertRaises(AccessError):
            self.assistant.with_user(self.owner).read(['booking_enabled'])

    def test_empty_earliest_time_lists_the_whole_day(self):
        slots = self._slots()
        self.assertTrue(slots)
        for placeholder in ('', None):
            self.assertEqual(self._slots(after=placeholder), slots)
        for invalid in ('noon', 0, False):
            result = self._act('find_booking_slots', date=self.day.isoformat(), after=invalid)
            self.assertEqual(result['error'], 'invalid_date_or_time')

    def test_manual_booking_accepts_the_empty_proposal_from_the_form(self):
        vals = {'name': 'Brake inspection', 'phone': '+12025550129', 'start_at': self.start,
                'assistant_id': self.assistant.id, 'note': False}
        with self.assertRaises(AccessError):
            self.Booking.create(dict(vals, proposed_at=self.start + timedelta(hours=1)))
        row = self.Booking.create(dict(vals, proposed_at=False))
        self.assertEqual((row.state, row.start_at, row.event_id.start), ('booked', self.start, self.start))
        self.assertFalse(row.proposed_at)

    def test_employee_mode_and_appointments_are_mutually_exclusive(self):
        config = {'receptionist_mode': 'employee', 'employee_company_id': self.env.company.id,
                  'employee_profile': '4945ff81-d9f1-44ed-a20d-ecaf7e743a3a'}
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            self.assistant.write(config)
        self.assistant.write(dict(config, booking_enabled=False))
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            self.assistant.booking_enabled = True
        self.assertFalse(self.assistant.booking_enabled)

    def _night_calendar(self):
        self.calendar.write({
            'tz': 'Europe/Warsaw',
            'attendance_ids': [(5, 0, 0), (0, 0, {
                'name': 'Late shift', 'dayofweek': '5', 'day_period': 'afternoon',
                'hour_from': 22, 'hour_to': 24,
            }), (0, 0, {
                'name': 'Early shift', 'dayofweek': '6', 'day_period': 'morning',
                'hour_from': 0, 'hour_to': 4,
            })],
        })

    def test_midnight_and_missing_hour_on_spring_change(self):
        self._night_calendar()
        with patch.object(fields.Datetime, 'now', return_value=datetime(2027, 3, 26)):
            previous = self._act('find_booking_slots', date='2027-03-27', after='23:45')
            self.assertEqual(previous['slots'], ['2027-03-27T23:45:00+01:00'])
            slots = self._act('find_booking_slots', date='2027-03-28', after='01:45')
            self.assertEqual(slots['slots'][:2], ['2027-03-28T01:45:00+01:00', '2027-03-28T03:00:00+02:00'])
            self.assertNotIn('repeated_times', slots)
            for offset in ('+01:00', '+02:00'):
                data = dict(self.data, start='2027-03-28T02:30:00' + offset)
                self.assertEqual(self._act('book_appointment', **data)['error'], 'invalid_date_or_time')

    def test_special_hours_inside_spring_gap_do_not_move_into_open_time(self):
        self._night_calendar()
        with patch.object(fields.Datetime, 'now', return_value=datetime(2027, 3, 26)):
            special = self.env['connect.schedule.special_day'].create({
                'name': 'Spring opening', 'date': '2027-03-28', 'work_from': 2, 'work_to': 2.5,
                'schedule_ids': [(4, self.schedule.id)],
            })
            start = '2027-03-28T03:00:00+02:00'
            self.assertFalse(self._act('find_booking_slots', date='2027-03-28')['slots'])
            self.assertFalse(self._act('book_appointment', **dict(self.data, start=start))['ok'])
            special.write({'work_from': 2.5, 'work_to': 4})
            self.assertEqual(self._act('find_booking_slots', date='2027-03-28')['slots'][0], start)

    def test_repeated_hour_remains_explicit_when_one_occurrence_is_taken(self):
        self._night_calendar()
        first = '2027-10-31T02:30:00+02:00'
        second = '2027-10-31T02:30:00+01:00'
        with patch.object(fields.Datetime, 'now', return_value=datetime(2027, 10, 26)):
            def search():
                return self._act('find_booking_slots', date='2027-10-31', after='02:30')
            result = search()
            self.assertIn('repeated_times', self.assistant._effective_instructions())
            self.assertEqual(result['repeated_times'][first], 'before')
            self.assertEqual(result['repeated_times'][second], 'after')
            self.assertTrue(set(result['repeated_times']) <= set(result['slots']))
            receipt = self._act('book_appointment', **dict(self.data, start=first))
            self.assertEqual(receipt['start'], first)
            result = search()
            self.assertNotIn(first, result['slots'])
            self.assertNotIn(first, result['repeated_times'])
            self.assertEqual(result['repeated_times'][second], 'after')
            row = self.Booking.search([('source_call_id', '=', self.call.id)]).with_user(self.owner)
            self.assertIn('02:30 · Europe/Warsaw (UTC+02:00) · Before', row.service_start)
            self.assertNotIn('schedule_id', row.fields_get())
            self.assertFalse(row.clock_span)
            span = row.with_context(tz='Europe/Bucharest').clock_span
            self.assertIn('03:30 (UTC+03:00)', span)
            self.assertIn('03:00 (UTC+02:00)', span)
            with self.assertRaises(AccessError):
                row.with_user(self.peer).action_propose_after()
            self.assertEqual(row.service_occurrence, 'before')
            row.action_propose_after()
            row.action_propose_before()
            self.assertFalse(row.proposed_at)
            row.action_propose_after()
            row.action_propose_after()
            self.assertEqual(row.service_occurrence, 'after')
            self.assertEqual(row.proposed_at, row.start_at + timedelta(hours=1))
            self.assertEqual(row.event_id.start, row.start_at)
            self.assertIn('02:30 · Europe/Warsaw (UTC+01:00) · After', row.service_proposal)
            row.action_move()
            self.assertFalse(row.service_proposal)
            self.assertIn('After', row.service_start)
            self.assertIn(first, search()['slots'])
            self.assertNotIn(second, search()['slots'])
            row.action_propose_before()
            self.assertEqual(row.proposed_at, row.start_at - timedelta(hours=1))

    def test_staff_cannot_choose_a_second_occurrence_on_an_ordinary_day(self):
        row = self._book().with_user(self.owner)
        with self.assertRaises(UserError):
            row.action_propose_after()
        self.assertFalse(row.proposed_at)
        self.assertFalse(row.service_occurrence)
        row.proposed_at = row.start_at
        with patch.object(type(row), '_move_sms', side_effect=AssertionError):
            row.action_move()
        self.assertFalse(row.proposed_at)

    def test_quality_tracks_visible_appointment_without_changing_provider_result(self):
        self.call.sudo().write({
            'telnyx_quality_at': fields.Datetime.now(), 'telnyx_ai_task': 'failure',
            'called_users': [(4, self.owner.id), (4, self.peer.id)],
        })
        owner = self.call.with_user(self.owner)
        peer = self.call.with_user(self.peer)
        self.assertFalse(owner.telnyx_quality_booking)
        appointment = self._book()
        # The assistant must book before the employee takes over the call.
        self.call.sudo().answered_user = self.owner
        self.assertEqual(owner.telnyx_quality_booking, 'booked')
        self.assertFalse(owner.telnyx_quality_callback)
        self.assertNotIn('telnyx_report_booking_ids', owner.fields_get())
        self.assertTrue(compat.has_access(peer, 'read'))
        self.assertFalse(peer.telnyx_quality_booking)
        with self.assertRaises(AccessError):
            peer.action_telnyx_quality_booking()
        action = owner.action_telnyx_quality_booking()
        self.assertEqual((action['res_model'], action['res_id']), (appointment._name, appointment.id))
        appointment.with_user(self.owner).action_cancel()
        self.assertEqual(owner.telnyx_quality_booking, 'canceled')
        self.assertEqual(owner.telnyx_ai_task, 'failure')
        self.call.sudo().telnyx_quality_at = False
        self.assertFalse(owner.telnyx_quality_booking)
        with self.assertRaises(AccessError):
            owner.action_telnyx_quality_booking()

    def test_appointment_tools_require_an_unprotected_assistant(self):
        assistant = self.assistant.with_context(skip_telnyx_ai_sync=True)
        protected = {'recording_redaction': 'pci', 'record_calls': True,
                     'language_mode': 'fixed', 'transcription_language': 'en',
                     'default_lang': self.env['res.lang'].search([('code', '=', 'en_US')], limit=1).id,
                     'dialogue_policy': 'clear', 'delegation_policy': 'disabled'}
        with self.assertRaisesRegex(ValidationError, 'Disable appointments'), self.env.cr.savepoint():
            assistant.write(protected)
        assistant.write(dict(protected, booking_enabled=False))
        with self.assertRaisesRegex(ValidationError, 'Disable appointments'), self.env.cr.savepoint():
            assistant.booking_enabled = True

    def test_booking_and_replay_create_one_private_meeting_and_no_invitation(self):
        before = self.env['mail.mail'].search_count([])
        with patch('odoo.addons.connect_telnyx_calendar.models.booking.secrets.randbelow', return_value=31):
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

    def test_replay_requires_original_caller_and_assistant(self):
        row = self._book()
        self.call.caller = '+12025550189'
        denied = {'ok': False, 'error': 'already_requested'}
        self.assertEqual(self._act('book_appointment', **self.data), denied)
        self.call.caller = row.phone
        other = self.assistant.copy({'name': 'Other desk', 'sid': 'other-desk', 'booking_enabled': True})
        self.call.telnyx_ai_assistant = other
        self.assertEqual(other._execute_tool('book_appointment', self.data, self.sid), denied)

    def test_calendar_context_uses_booking_company(self):
        row = self._book()
        other = self.env['res.company'].create({'name': 'Other appointment office'})
        self.owner.write({'company_ids': [(4, other.id)], 'company_id': other.id})
        calendar = row.with_company(other)._calendar()
        self.assertEqual(calendar.env.user, self.owner)
        self.assertEqual(calendar.env.companies, row.company_id)

    def test_declined_invitation_releases_only_the_invitees_slot(self):
        meeting = self._busy(user_id=self.peer.id, partner_ids=[
            (6, 0, [self.peer.partner_id.id, self.owner.partner_id.id])])
        attendee = meeting.attendee_ids.filtered(lambda row: row.partner_id == self.owner.partner_id)
        self.assertNotIn(self.stamp, self._slots())
        attendee.with_context(dont_notify=True).do_decline()
        self.assertIn(self.owner.partner_id, meeting.partner_ids)
        self.assertIn(self.stamp, self._slots())
        attendee.with_context(dont_notify=True).do_accept()
        self.assertNotIn(self.stamp, self._slots())
        self.assertFalse(self._act('book_appointment', **self.data)['ok'])
        attendee.with_context(dont_notify=True).do_decline()
        self.assertEqual(self._book().start_at, self.start)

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

    def test_booking_after_unanswered_dial_requires_live_original_line(self):
        self.call.telnyx_call_sid = self.sid
        root = self.call.channels
        root.write({'technical_direction': 'inbound', 'caller': self.call.caller, 'called': self.call.called})
        self.call._on_telnyx_call_status({
            'CallSid': 'calendar-unanswered', 'ParentCallSid': self.sid,
            'Direction': 'outbound-dial', 'CallStatus': 'no-answer',
            'From': self.call.caller, 'To': 'sip:employee@example.test'})
        self.assertEqual(self.call.status, 'no-answer')
        self.assertIn(self.stamp, self._slots())
        row = self._book()
        data = {'reference': row.reference, 'confirmed': True}
        other = self.env['connect.channel'].create({
            'sid': 'calendar-other', 'call': self.call.id, 'status': 'in-progress'})
        for sid in (other.sid, 'calendar-unanswered'):
            self.assertFalse(self.assistant._execute_tool('cancel_appointment', data, sid)['ok'])
        root.status = 'completed'
        self.assertFalse(self._act('cancel_appointment', **data)['ok'])
        self.assertEqual(row.state, 'booked')
        self.assertTrue(row.event_id.active)

    def test_answered_child_blocks_late_move_and_cancel(self):
        self.call.telnyx_call_sid = self.sid
        row = self._book()
        self.call._on_telnyx_call_status({
            'CallSid': 'calendar-transfer', 'ParentCallSid': self.sid,
            'Direction': 'outbound-dial', 'CallStatus': 'in-progress',
            'From': self.call.caller, 'To': 'sip:employee@example.test'})
        data = {'reference': row.reference, 'confirmed': True}
        later = self.day.isoformat() + 'T11:00:00+05:30'
        self.assertFalse(self._act('move_appointment', start=later, **data)['ok'])
        self.assertFalse(self._act('cancel_appointment', **data)['ok'])
        self.assertEqual(row.state, 'booked')
        self.assertEqual(row.event_id.start, self.start)
        self.assertTrue(row.event_id.active)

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
        proposed = self.start + timedelta(minutes=45)
        row.with_user(self.owner).proposed_at = proposed
        self.assertTrue(self._act('move_appointment', start=later, **parameters)['ok'])
        self.assertEqual(row.proposed_at, proposed)
        self.assertIn(self.stamp, self._slots())
        canceled = self._act('cancel_appointment', **parameters)
        self.assertTrue(canceled['ok'])
        self.assertEqual(row.cancel_call_id, self.call)
        self.assertEqual(self._act('cancel_appointment', **parameters), canceled)
        with self.assertRaises(AccessError):
            row.with_user(self.owner).read(['cancel_call_id'])
        self.assertFalse(self._act('move_appointment', start=later, **parameters)['ok'])
        self.assertFalse(row.event_id.active)
        self.assertEqual(row.state, 'canceled')
        self.assertIn(later, self._slots(after='11:00'))

    def test_cancel_replay_is_limited_to_the_canceling_call(self):
        row = self._book()
        second = self.env['connect.call'].create({
            'caller': self.call.caller, 'called': self.call.called,
            'routing_company_id': self.env.company.id, 'telnyx_ai_assistant': self.assistant.id,
            'direction': 'incoming', 'status': 'in-progress'})
        sid = 'calendar-second-call'
        self.env['connect.channel'].create({'sid': sid, 'call': second.id, 'status': 'in-progress'})
        data = {'reference': row.reference, 'confirmed': True}
        answer = self.assistant._execute_tool('cancel_appointment', data, sid)
        self.assertTrue(answer['ok'])
        self.assertEqual(row.cancel_call_id, second)
        self.assertEqual(row.source_call_id, self.call)
        self.assertEqual(self.assistant._execute_tool('cancel_appointment', data, sid), answer)
        self.assertEqual(self._act('cancel_appointment', **data), {'ok': False, 'error': 'booking_not_found'})

    def test_staff_cancel_does_not_authorize_later_disclosure(self):
        row = self._book()
        row.with_user(self.owner).action_cancel()
        self.assertFalse(row.cancel_call_id)
        result = self._act('cancel_appointment', reference=row.reference, confirmed=True)
        self.assertEqual(result, {'ok': False, 'error': 'booking_not_found'})

    def test_competing_confirmation_can_request_new_times(self):
        for error in (DeadlockDetected, SerializationFailure):
            with patch.object(type(self.Booking), '_lock_staff_time', side_effect=error('private detail')):
                result = self._act('book_appointment', **self.data)
            self.assertEqual(result, {'ok': False, 'error': 'booking_unavailable'})
            self.assertFalse(self.Booking.search([('source_call_id', '=', self.call.id)]))
        self.assertIn(self.stamp, self._slots())

    def test_staff_lock_precedes_dispatch_for_confirmed_slot_claims_only(self):
        employee_date = self.staff.write_date
        prepare = self.assistant.sudo()._prepare_voice_tool
        with patch.object(type(self.Booking), '_lock_staff_time', autospec=True) as lock:
            for name in ('find_booking_slots', 'cancel_appointment'):
                self.assertTrue(prepare(self.call, name, {'confirmed': True}))
            self.assertTrue(prepare(self.call, 'book_appointment', {'confirmed': 'yes'}))
            lock.assert_not_called()
            for name in ('book_appointment', 'move_appointment'):
                self.assertTrue(prepare(self.call, name, self.data))
            self.assertEqual([args[0][1] for args in lock.call_args_list], [self.owner, self.owner])
        self._book()
        compat.invalidate_recordset(self.staff, ['write_date'])
        self.assertEqual(self.staff.write_date, employee_date)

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
        with patch('odoo.addons.connect_telnyx_calendar.models.booking.free_times', return_value=[self.start]):
            with self.assertRaises(ValidationError):
                self.Booking.create({
                    'name': 'Second caller', 'phone': '+12025550177', 'assistant_id': self.assistant.id,
                    'start_at': self.start,
                })
        self.assertTrue(row.event_id.active)
        self.assertEqual(self.Booking.search_count([('user_id', '=', self.owner.id)]), 1)

    def _sms_enabled(self):
        settings = self.env['connect.settings'].sudo()
        settings.set_param('telnyx_auto_sync', False)
        settings.set_param('telnyx_verify_requests', True)
        settings.set_param('telnyx_messaging_profile_id', 'ordinary-booking')
        number = self.env['connect.telnyx.number'].with_context(no_telnyx_create=True).create({
            'phone_number': '+12025550183', 'sid': 'sms-booking-number', 'routing_company_id': self.env.company.id})
        self.assistant.with_context(skip_telnyx_ai_sync=True).write({
            'booking_sms_sender': number.id, 'booking_sms_minutes': 90})
        return number

    def _sms_booking(self):
        self._sms_enabled()
        result = self._act('book_appointment', **self.data, sms_confirmed=True, phone='+12025550131')
        self.assertTrue(result['ok'], result)
        self.assertEqual(result['sms_reminder'], 'scheduled')
        return self.Booking.search([('reference', '=', result['reference'])]).sudo()

    def _mock_sms(self):
        settings = type(self.env['connect.settings'])
        calls = []
        for model, method, result in [
                (settings, '_telnyx_check_binding', True),
                (settings, '_telnyx_api_request', {'data': {'id': 'calendar-message'}})]:
            obj = patch.object(model, method, return_value=result)
            calls.append(obj.start())
            self.addCleanup(obj.stop)
        return calls[-1]

    def _keyword(self, word='STOP', time='2026-03-10T12:15:00Z'):
        from odoo.addons.connect_telnyx.models.queue_agent import SIGNED_DOMAIN
        self.env['connect.telnyx.sms.consent'].with_user(self.env.ref('connect.user_connect_webhook')).with_context(
            telnyx_signed_domain=SIGNED_DOMAIN)._receive({
                'event_type': 'message.received', 'occurred_at': time,
                'payload': {'id': 'booking-' + word, 'type': 'SMS', 'text': word,
                            'from': {'phone_number': self.call.caller}, 'to': [{'phone_number': '+12025550183'}],
                            'messaging_profile_id': 'ordinary-booking'}})

    def test_account_switch_rechecks_booking_history_before_reset(self):
        sender = self._sms_enabled()
        settings = self.env['connect.settings'].sudo().search([], limit=1)
        settings.with_context(skip_protected_fields=True).write({
            'telnyx_account_sid': 'original', 'telnyx_outbound_voice_profile_id': False})
        self.env['ir.config_parameter'].sudo().set_param('connect.api_url', 'https://calendar.example.test/')
        admin = new_test_user(self.env, login='tnx_calendar_switch', groups='base.group_user,connect.group_admin')
        change = settings.with_user(admin).telnyx_change_account
        keys = ('replacement-key', base64.b64encode(bytes(range(32))).decode())
        with patch.object(type(settings), '_candidate_identity', return_value='replacement') as identity, \
                patch.object(type(settings), '_telnyx_inventory', return_value={}), \
                patch.object(type(settings), '_telnyx_api_request', side_effect=AssertionError), \
                patch.object(type(settings), '_telnyx_reset_bindings') as reset:
            preview = change(*keys)
            self.assertTrue(preview['switching'])
            row = self._book()
            with self.assertRaisesRegex(ValidationError, 'Appointment history'):
                change(*keys, preview, confirmed=True)
            self.assertTrue(row.event_id.active)
            row.action_cancel()
            with self.assertRaisesRegex(ValidationError, 'Appointment history'):
                change(*keys)
            identity.return_value = 'original'
            self.assertFalse(change(*keys)['switching'])
            reset.assert_not_called()
        with self.assertRaisesRegex(ValidationError, 'Appointment history'):
            settings._telnyx_reset_bindings()
        self.assertEqual(row.state, 'canceled')
        self.assertEqual(row.assistant_id, self.assistant)
        self.assertEqual(self.assistant.booking_sms_sender, sender)
        self.assertEqual(settings.telnyx_account_sid, 'original')

    def test_reminder_sender_must_be_replaced_before_number_release(self):
        number = self._sms_enabled()
        self.assistant.with_context(skip_telnyx_ai_sync=True).active = False
        with patch('odoo.addons.connect_telnyx.models.number_lifecycle._messaging_route',
                   return_value=(False, False)):
            number.action_pause_inbound()
            remote = {'id': number.sid, 'phone_number': number.phone_number, 'deletion_lock_enabled': False}
            with self.assertRaisesRegex(UserError, 'reminder sender'):
                number._check_unused(remote, 'account')
            self.assistant.with_context(skip_telnyx_ai_sync=True).write({'booking_sms_sender': False})
            number._check_unused(remote, 'account')

    def test_account_reset_detaches_unused_calendar_sender_locally(self):
        sender = self._sms_enabled()
        self.assistant.with_context(skip_telnyx_ai_sync=True).active = False
        self.staff.active = False
        settings = self.env['connect.settings'].sudo().search([], limit=1)
        settings.set_param('telnyx_auto_sync', True)
        # A bare MagicMock advertises _ondelete when Odoo first discovers unlink hooks.
        with patch.object(type(settings), '_telnyx_api_request', autospec=True, side_effect=AssertionError), \
                patch.object(type(settings), '_get_telnyx_client', autospec=True, side_effect=AssertionError), \
                patch.object(type(self.assistant), '_update_remote', autospec=True, side_effect=AssertionError):
            settings._telnyx_reset_bindings()
        self.assertFalse(sender.exists())
        self.assertFalse(self.assistant.exists())
        self.assertTrue(self.staff.exists())
        self.assertTrue(self.schedule.exists())

    def test_admin_can_create_booking_without_technical_features(self):
        self._sms_enabled()
        admin = new_test_user(self.env, login='tnx_calendar_admin',
                              groups='base.group_user,connect.group_admin')
        row = self.Booking.with_user(admin).with_context(default_sms_state='scheduled').create({
            'name': 'Customer service', 'assistant_id': self.assistant.id,
            'phone': self.call.caller, 'start_at': self.start,
        })
        self.assertEqual(row.sms_state, 'off')
        row.action_plan_sms()
        self.assertEqual(row.sms_state, 'scheduled')
        with self.assertRaises(AccessError):
            row.read(['sms_token'])

    def test_schedule_moved_to_other_company_blocks_staff_move_and_sms(self):
        row = self._sms_booking()
        company = self.env['res.company'].create({'name': 'Different workshop'})
        other = self.calendar.with_company(company).copy({'company_id': company.id})
        self.schedule.calendar_id = other
        staff = row.with_user(self.owner)
        staff.proposed_at = self.start + timedelta(minutes=45)
        with self.assertRaises(ValidationError):
            staff.action_move()
        self.assertEqual(row.event_id.start, self.start)
        self.assertEqual(self.Booking.sudo()._claim_sms(row.sms_due), (row.id, False))
        self.assertEqual(row.sms_state, 'blocked')

    def test_archived_employee_cannot_take_new_time_but_visit_can_be_canceled(self):
        row = self._sms_booking()
        due = row.sms_due
        staff = row.with_user(self.owner)
        staff.proposed_at = self.start + timedelta(minutes=45)
        self.staff.active = False
        self.assertTrue(self.owner.active)
        with self.assertRaises(ValidationError):
            staff.action_move()
        self.assertEqual(row.start_at, self.start)
        self.assertEqual(row.event_id.start, self.start)
        self.assertEqual(row.sms_due, due)
        staff.action_cancel()
        self.assertFalse(row.event_id.active)
        self.assertEqual(row.sms_state, 'canceled')

    def test_caller_can_cancel_after_employee_archived(self):
        row = self._sms_booking()
        self.staff.active = False
        data = {'reference': row.reference, 'confirmed': True}
        self.assertFalse(self._act('move_appointment', start=self.day.isoformat() + 'T10:00:00+05:30', **data)['ok'])
        self.assertFalse(self._act('cancel_appointment', reference=row.reference, confirmed=False)['ok'])
        self.call.caller = '+12025550189'
        self.assertFalse(self._act('cancel_appointment', **data)['ok'])
        self.assertEqual(row.state, 'booked')
        self.call.caller = row.phone
        result = self._act('cancel_appointment', **data)
        self.assertTrue(result['ok'], result)
        self.assertEqual(self._act('cancel_appointment', **data), result)
        self.assertEqual(row.cancel_call_id, self.call)
        self.assertEqual(row.state, 'canceled')
        self.assertFalse(row.event_id.active)
        self.assertEqual(row.sms_state, 'canceled')

    def test_archived_employee_blocks_slots_and_pending_reminder(self):
        row = self._sms_booking()
        self.staff.active = False
        self.assertTrue(self.owner.active)
        self.assertFalse(self._act('find_booking_slots', date=self.day.isoformat())['ok'])
        self.assertEqual(self.Booking.sudo()._claim_sms(row.sms_due), (row.id, False))
        self.assertEqual(row.sms_state, 'blocked')

    def test_reminder_permission_is_separate_and_assignee_can_only_stop(self):
        self._sms_enabled()
        self.assertIn('sms_confirmed', str(self.assistant._tool_payload()))
        self.assertIn('Ask separately', self.assistant._effective_instructions())
        row = self._book()
        self.assertEqual(row.sms_state, 'off')
        self._act('book_appointment', **self.data, sms_confirmed=True)
        self.assertEqual(row.sms_state, 'off')
        with self.assertRaises(AccessError):
            row.with_user(self.owner).action_plan_sms()
        with self.assertRaises(AccessError):
            row.with_user(self.owner).write({'sms_state': 'scheduled'})
        row.action_plan_sms()
        self.assertEqual(row.sms_source, 'admin')
        with self.assertRaises(AccessError):
            row.with_user(self.peer).action_stop_sms()
        row.with_user(self.owner).action_stop_sms()
        self.assertEqual(row.sms_state, 'canceled')
        self.assertEqual(row.state, 'booked')

    def test_reminder_cron_checks_access_and_binding_before_claiming_and_sends_once(self):
        api = self._mock_sms()
        row = self._sms_booking()
        self._enable_sms_workers()
        self._check_worker_dispatch(api, row)

    def _enable_sms_workers(self):
        # Worker cursors must see the uncommitted fixture and roll back with it.
        self.env['base'].flush()
        if hasattr(self, 'registry_enter_test_mode'):
            self.registry_enter_test_mode()
        else:
            self.registry.enter_test_mode(self.env.cr)
            self.addCleanup(self.registry.leave_test_mode)

    def _check_worker_dispatch(self, api, row):
        with patch.object(fields.Datetime, 'now', return_value=row.sms_due), patch.object(
                type(self.env['connect.settings']), '_telnyx_binding_state', return_value='ready') as binding:
            self.Booking.with_user(self.owner)._cron_booking_sms()
            binding.assert_not_called()
            binding.return_value = 'moved'
            self.Booking.sudo()._cron_booking_sms()
            compat.invalidate_recordset(row)
            self.assertEqual(row.sms_state, 'scheduled')
            api.assert_not_called()
            binding.return_value = 'ready'
            self.Booking.sudo()._cron_booking_sms()
            self.Booking.sudo()._cron_booking_sms()
        compat.invalidate_recordset(row)
        api.assert_called_once()
        self.assertEqual(api.call_args.args, ('POST', 'messages'))
        self.assertTrue(api.call_args.kwargs['idempotency_key'])
        self.assertEqual(row.sms_state, 'submitted')
        self.assertEqual(row.sms_sid, 'calendar-message')
        self.assertFalse(row.sms_token)

    def test_move_replaces_due_time_cancel_removes_reminder(self):
        row = self._sms_booking()
        first_due = self.start - timedelta(minutes=90)
        self.assertEqual(row.sms_due, first_due)
        row.with_user(self.owner).proposed_at = self.start + timedelta(minutes=45)
        row.with_user(self.owner).action_move()
        self.assertEqual(row.sms_due, first_due + timedelta(minutes=45))
        self.assertFalse(self.Booking._claim_sms(first_due))
        row.action_cancel()
        self.assertFalse(row.sms_due)
        self.assertEqual(row.sms_state, 'canceled')
        self.assertFalse(self.Booking._claim_sms(self.start))

    def test_recovered_carrier_stop_withdraws_only_the_reminder(self):
        provider = self._mock_sms()
        row = self._sms_booking()
        profile = row.sms_profile
        provider.return_value = {
            'data': [{'from': '+12025550183', 'to': row.phone, 'messaging_profile_id': profile,
                      'created_at': '2026-03-10T12:15:00Z'}],
            'meta': {'page_size': 250, 'page_number': 1, 'total_pages': 1, 'total_results': 1}}
        self.env['connect.telnyx.sms.consent']._import_profile_blocks(self.env['connect.settings'], {'id': profile})
        self.assertEqual(row.sms_state, 'canceled')
        self.assertEqual(row.state, 'booked')
        self.assertEqual([x.args[0] for x in provider.call_args_list], ['GET'])
        self.assertFalse(self.Booking._claim_sms(self.start))

    def test_late_stop_during_profile_switch_with_only_a_calendar_reminder(self):
        row = self._sms_booking()
        settings = self.env['connect.settings'].sudo()
        settings.set_param('telnyx_messaging_profile_id', 'replacement-profile')
        self._keyword()
        self.assertEqual(row.sms_state, 'canceled')
        self.assertEqual(row.state, 'booked')
        consent = self.env['connect.telnyx.sms.consent']
        self.assertTrue(consent._latest(row.phone, row.sms_profile).blocked)
        self.assertFalse(consent._latest(row.phone, 'replacement-profile'))
        settings.set_param('telnyx_messaging_profile_id', row.sms_profile)
        self.assertFalse(self.Booking._claim_sms(self.start))

    def test_stop_then_start_does_not_revive_claim_or_cancel_meeting(self):
        api = self._mock_sms()
        row = self._sms_booking()
        due = row.sms_due
        claim = self.Booking.sudo()._claim_sms(due)
        self._keyword()
        self._keyword('START', '2026-03-10T12:16:00Z')
        self._dispatch_sms(row, claim[1], due)
        api.assert_not_called()
        self.assertEqual(row.sms_state, 'canceled')
        self.assertEqual(row.state, 'booked')

    def test_recovered_stop_before_newer_start(self):
        provider = self._mock_sms()
        row = self._sms_booking()
        stop = row.sms_planned_at + timedelta(seconds=1)
        provider.return_value = {
            'data': [{'from': row.sms_sender, 'to': row.phone, 'messaging_profile_id': row.sms_profile,
                      'created_at': stop.isoformat() + 'Z'}],
            'meta': {'page_size': 250, 'page_number': 1, 'total_pages': 1, 'total_results': 1}}
        with patch.object(fields.Datetime, 'now', return_value=stop + timedelta(seconds=10)):
            self._keyword('START', (stop + timedelta(seconds=3)).isoformat() + 'Z')
            for _ in range(2):
                self.env['connect.telnyx.sms.consent']._import_profile_blocks(
                    self.env['connect.settings'], {'id': row.sms_profile})
                self.assertEqual((row.sms_state, row.state), ('canceled', 'booked'))
        self.assertFalse(self.Booking._claim_sms(self.start))
        self.assertEqual([x.args[0] for x in provider.call_args_list], ['GET', 'GET'])

    def test_readback_disables_reminders_before_submission(self):
        provider = self._mock_sms()
        row = self._sms_booking()
        profiles = self.env['connect.telnyx.sms.profile']
        profile = profiles.new({'profile_sid': row.sms_profile, 'enabled': False,
                                'snapshot': {'attached': [{'number': row.sms_sender,
                                                           'company': self.env.company.id}]}})
        with patch.object(type(profiles), '_current', return_value=profile):
            self.assertEqual(row._sms_check(row.sms_due), 'blocked')
            profile.update({'enabled': True, 'snapshot': {'attached': []}})
            self.assertFalse(self.Booking.sudo()._claim_sms(row.sms_due)[1])
        self.assertEqual((row.sms_state, row.state), ('blocked', 'booked'))
        provider.assert_not_called()

    def test_delayed_stop_withdraws_old_reminder_only(self):
        api = self._mock_sms()
        row = self._sms_booking()
        stop = row.sms_planned_at + timedelta(seconds=1)
        with patch.object(fields.Datetime, 'now', return_value=stop + timedelta(seconds=10)):
            self._keyword('START', (stop + timedelta(seconds=3)).isoformat() + 'Z')
            self._keyword('STOP', stop.isoformat() + 'Z')
        self.assertEqual((row.sms_state, row.state), ('canceled', 'booked'))
        self.assertFalse(self.env['connect.telnyx.sms.consent']._latest(row.phone, row.sms_profile).blocked)
        self.assertFalse(self.Booking._claim_sms(self.start))
        api.assert_not_called()

    def test_historical_stop_before_new_permission(self):
        row = self._sms_booking()
        self._keyword('START', (row.sms_planned_at - timedelta(minutes=1)).isoformat() + 'Z')
        self._keyword('STOP', (row.sms_planned_at - timedelta(minutes=2)).isoformat() + 'Z')
        self.assertEqual(row.sms_state, 'scheduled')

    def test_stop_after_dispatch_commit_cannot_be_reversed_by_start(self):
        api = self._mock_sms()
        row = self._sms_booking()
        due = row.sms_due
        _, token = self.Booking.sudo()._claim_sms(due)
        self.assertTrue(row._begin_sms_dispatch(token))
        self._keyword()
        self._keyword('START', '2026-03-10T12:16:00Z')
        row._submit_sms(token, due)
        self.assertEqual((row.state, row.sms_state), ('booked', 'canceled'))
        self.assertFalse(self.Booking.sudo()._claim_sms(due))
        api.assert_not_called()

    def test_cron_reports_backlog_for_immediate_continuation(self):
        api = self._mock_sms()
        row = self._sms_booking()
        self._enable_sms_workers()
        cron = type(self.env['ir.cron'])
        with patch.object(fields.Datetime, 'now', return_value=row.sms_due), \
                patch.object(cron, '_trigger') as trigger, \
                patch.object(type(self.env['connect.settings']), '_telnyx_binding_state', return_value='ready'), \
                patch.object(type(self.Booking), 'search_count', return_value=88):
            self.Booking.sudo()._cron_booking_sms(limit=1)
        trigger.assert_called_once_with()
        api.assert_called_once()

    def test_send_once_local_time_no_service_reference_or_shared_ledger(self):
        from odoo.addons.connect_telnyx.models.queue_agent import SIGNED_DOMAIN

        api = self._mock_sms()
        row = self._sms_booking()
        due = row.sms_due
        claim = self.Booking.sudo()._claim_sms(due)
        self.assertFalse(self.Booking.sudo()._claim_sms(due))
        self._dispatch_sms(row, claim[1], due)
        self._dispatch_sms(row, claim[1], due)
        api.assert_called_once()
        data = api.call_args.kwargs['payload']
        self.assertEqual(data['to'], self.call.caller)
        self.assertEqual(data['from'], '+12025550183')
        self.assertIn('09:00', data['text'])
        self.assertIn('UTC+0530', data['text'])
        self.assertNotIn(row.reference, data['text'])
        self.assertNotIn(row.name, data['text'])
        self.assertEqual(row.sms_state, 'submitted')
        self.assertFalse(self.env['connect.message'].search([('message_sid', '=', row.sms_sid)]))
        event = {'data': {'event_type': 'message.finalized',
                          'payload': {'id': row.sms_sid, 'to': [{'status': 'delivered'}]}}}
        messaging = self.env['connect.message'].with_user(self.env.ref('connect.user_connect_webhook'))
        self.assertFalse(self.Booking._delivery_event(event['data']))
        messaging.with_context(telnyx_signed_domain=SIGNED_DOMAIN)._telnyx_receive(event)
        self.assertEqual(row.sms_state, 'delivered')
        row._change_time(self.start + timedelta(minutes=45))
        self.assertEqual(row.sms_for_start, self.start)
        self.assertEqual(row.sms_state, 'delivered')

    def _dispatch_sms(self, row, token, due):
        if row._begin_sms_dispatch(token):
            row._submit_sms(token, due)

    def test_rollback_after_post_and_move_cannot_repeat_sms(self):
        api = self._mock_sms()
        row = self._sms_booking()
        due = row.sms_due
        _, token = self.Booking.sudo()._claim_sms(due)
        self.assertTrue(row._begin_sms_dispatch(token))
        with self.assertRaises(RuntimeError), self.env.cr.savepoint():
            row._submit_sms(token, due)
            self.assertEqual(row.sms_state, 'submitted')
            raise RuntimeError('Failed to persist the accepted message')
        row._change_time(self.start + timedelta(minutes=45))
        self.assertEqual(row.sms_state, 'review')
        self.assertFalse(self.Booking.sudo()._claim_sms(due + timedelta(minutes=45)))
        self._dispatch_sms(row, token, due)
        api.assert_called_once()

    def test_move_before_dispatch_replaces_claim_without_sending_twice(self):
        api = self._mock_sms()
        row = self._sms_booking()
        due = row.sms_due
        _, old = self.Booking.sudo()._claim_sms(due)
        row._change_time(self.start + timedelta(minutes=45))
        self.assertEqual(row.sms_state, 'scheduled')
        self.assertEqual(row.sms_due, due + timedelta(minutes=45))
        self._dispatch_sms(row, old, due)
        api.assert_not_called()
        _, new = self.Booking.sudo()._claim_sms(row.sms_due)
        self._dispatch_sms(row, new, row.sms_due)
        api.assert_called_once()
        self.assertEqual(row.sms_state, 'submitted')

    def test_submission_with_extra_recipient_stays_in_review(self):
        api = self._mock_sms()
        row = self._sms_booking()
        _, token = self.Booking.sudo()._claim_sms(row.sms_due)
        api.return_value = {'data': {'id': 'ambiguous', 'cc': [{'phone_number': '+12025550142'}]}}
        self._dispatch_sms(row, token, row.sms_due)
        self.assertEqual(row.sms_state, 'review')
        self.assertFalse(row.sms_sid)

    def test_reminder_with_singular_error_needs_review(self):
        self._check_reminder_error({'data': {'id': 'ambiguous'}, 'error': 'refused'})

    def test_reminder_with_nested_error_needs_review(self):
        self._check_reminder_error({'data': {'id': 'ambiguous', 'error': 'refused'}})

    def _check_reminder_error(self, response):
        api = self._mock_sms()
        row = self._sms_booking()
        _, token = self.Booking.sudo()._claim_sms(row.sms_due)
        api.return_value = response
        self._dispatch_sms(row, token, row.sms_due)
        self.assertEqual(row.sms_state, 'review')
        self.assertFalse(row.sms_sid)

    def test_confirm_only_the_displayed_time(self):
        row = self._sms_booking()
        start, due = row.start_at, row.sms_due
        row.proposed_at = start + timedelta(hours=1)
        form = etree.fromstring(self.env.ref('connect_telnyx_calendar.view_telnyx_booking_form').arch)
        self.assertIn('telnyx_proposed_at', form.xpath("//button[@name='action_move']/@context")[0])
        first = row.with_context(telnyx_proposed_at=fields.Datetime.to_string(row.proposed_at))
        row.proposed_at = start + timedelta(hours=2)
        with self.assertRaisesRegex(ValidationError, 'Reload'):
            first.action_move()
        self.assertEqual((row.start_at, row.event_id.start, row.sms_due), (start, start, due))
        row.with_context(telnyx_proposed_at=fields.Datetime.to_string(row.proposed_at)).action_move()
        self.assertEqual(row.event_id.start, start + timedelta(hours=2))

    def test_late_reminder_and_started_appointment_controls(self):
        row = self._sms_booking()
        self.Booking.sudo()._claim_sms(row.sms_due + timedelta(minutes=11))
        self.assertEqual(row.sms_state, 'missed')
        view = self.env.ref('connect_telnyx_calendar.view_telnyx_booking_search')
        domain = ast.literal_eval(etree.fromstring(view.arch).xpath("//filter[@name='sms_review']/@domain")[0])
        self.assertTrue(row.filtered_domain(domain))
        self.assertNotIn('delivered', domain[0][2])
        form = etree.fromstring(self.env.ref('connect_telnyx_calendar.view_telnyx_booking_form').arch)
        for element in ("button[@name='action_move']", "field[@name='proposed_at']", "field[@name='service_proposal']"):
            self.assertIn("('connect_matches_start_at', '=', True)", form.xpath('//' + element + '/@attrs')[0])
        row.proposed_at = row.start_at + timedelta(minutes=30)
        with patch.object(fields.Datetime, 'now', return_value=row.start_at), self.assertRaises(ValidationError):
            row.action_move()

        with patch.object(fields.Datetime, 'now', return_value=row.start_at):
            with self.assertRaises(ValidationError):
                row.proposed_at = row.start_at + timedelta(hours=1)
            row.note = 'Arrived'
            self.assertEqual(row.note, 'Arrived')

    def test_submission_with_top_level_errors_stays_in_review(self):
        api = self._mock_sms()
        row = self._sms_booking()
        due = row.sms_due
        claim = self.Booking.sudo()._claim_sms(due)
        api.return_value = {'data': {'id': 'ambiguous'}, 'errors': [{'code': '40300'}]}
        self._dispatch_sms(row, claim[1], due)
        self.assertEqual(row.sms_state, 'review')
        self.assertFalse(row.sms_sid)
        row._change_time(self.start + timedelta(minutes=45))
        self.assertEqual(row.sms_state, 'review')

    def test_mismatched_submission_stays_in_review_without_another_attempt(self):
        api = self._mock_sms()
        row = self._sms_booking()
        due = row.sms_due
        claim = self.Booking.sudo()._claim_sms(due)
        api.return_value = {'data': {'id': 'wrong-number', 'to': [{'phone_number': '+12025550142'}]}}
        self._dispatch_sms(row, claim[1], due)
        self._dispatch_sms(row, claim[1], due)
        api.assert_called_once()
        self.assertEqual(row.sms_state, 'review')
        self.assertFalse(row.sms_sid)

    def _submitted_reminder(self):
        from odoo.addons.connect_telnyx.models.queue_agent import SIGNED_DOMAIN

        api = self._mock_sms()
        row = self._sms_booking()
        due = row.sms_due
        claim = self.Booking.sudo()._claim_sms(due)
        self._dispatch_sms(row, claim[1], due)
        webhook = self.Booking.with_user(self.env.ref('connect.user_connect_webhook')).with_context(
            telnyx_signed_domain=SIGNED_DOMAIN)
        target = {'phone_number': row.phone, 'status': 'delivery_unconfirmed'}
        payload = {'id': row.sms_sid, 'type': 'SMS', 'to': [target],
                   'from': {'phone_number': row.sms_sender}, 'messaging_profile_id': row.sms_profile}
        return api, row, webhook, payload

    def test_duplicate_submission_id_leaves_the_original_delivery_owner(self):
        from odoo.addons.connect_telnyx.models.queue_agent import SIGNED_DOMAIN

        self._mock_sms()
        row = self._sms_booking()
        original = self.env['connect.message'].sudo().create({
            'message_sid': 'calendar-message', 'message_type': 'sms', 'status': 'sent',
            'from_number': row.sms_sender, 'to_number': '+12025550142', 'sender_user': self.env.uid})
        _, token = self.Booking.sudo()._claim_sms(row.sms_due)
        self._dispatch_sms(row, token, row.sms_due)
        self.assertEqual(row.sms_state, 'review')
        self.assertFalse(row.sms_sid)
        signed = self.env['connect.message'].with_user(self.env.ref('connect.user_connect_webhook')).with_context(
            telnyx_signed_domain=SIGNED_DOMAIN)
        signed._telnyx_receive({'data': {'event_type': 'message.finalized', 'payload': {
            'id': original.message_sid, 'to': [{'phone_number': original.to_number, 'status': 'delivered'}]}}})
        self.assertEqual(original.status, 'delivered')

    def test_sms_cannot_take_an_existing_reminder_id(self):
        from types import SimpleNamespace
        from odoo.addons.connect_telnyx.models.message import MASS_SMS

        api, row, webhook, payload = self._submitted_reminder()
        messages = self.env['connect.message']
        with patch.object(type(self.env['connect.settings']), '_get_message_provider', return_value='telnyx'), patch.object(
                type(messages), '_telnyx_client_send', return_value=SimpleNamespace(id=row.sms_sid, media=[])):
            for batch in (None, MASS_SMS):
                with self.assertRaisesRegex(ValidationError, 'already used'):
                    messages.with_context(telnyx_batch=batch).send(
                        '+12025550142', 'Other SMS', outgoing_callerid=row.sms_sender)
        self.assertFalse(messages.search([('message_sid', '=', row.sms_sid)]))
        payload['to'][0]['status'] = 'delivered'
        webhook.env['connect.message']._telnyx_receive({
            'data': {'event_type': 'message.finalized', 'payload': payload}})
        self.assertEqual(row.sms_state, 'delivered')

    def test_offer_cannot_take_an_existing_reminder_id(self):
        messages = self.env['connect.message'].sudo()
        if 'telnyx_offer_mode' not in messages._fields:
            self.skipTest('Requires the optional CRM product offers bridge')
        api, row, webhook, payload = self._submitted_reminder()
        offer = messages.create({
            'message_type': 'sms', 'status': 'unconfirmed', 'body': 'New offer',
            'from_number': row.sms_sender, 'to_number': '+12025550142', 'sender_user': self.env.uid,
            'telnyx_offer_mode': 'sms', 'telnyx_offer_key': 'f' * 32, 'telnyx_sms_profile_sid': row.sms_profile})
        api.return_value = {'data': {'id': row.sms_sid, 'to': [{'phone_number': offer.to_number}]}}
        with self.assertRaises(ValidationError):
            offer._post_telnyx_offer(None, offer.body, None)
        self.assertFalse(offer.message_sid)
        self.assertEqual(offer.status, 'unconfirmed')
        payload['to'][0]['status'] = 'delivered'
        webhook.env['connect.message']._telnyx_receive({
            'data': {'event_type': 'message.finalized', 'payload': payload}})
        self.assertEqual(row.sms_state, 'delivered')
        self.assertEqual(api.call_count, 2)

    def test_early_delivery_reconciles_after_submission(self):
        from odoo.addons.connect_telnyx.models.queue_agent import SIGNED_DOMAIN

        signed = self.env['connect.message'].with_user(self.env.ref('connect.user_connect_webhook')).with_context(
            telnyx_signed_domain=SIGNED_DOMAIN)
        signed._telnyx_receive({'data': {'event_type': 'message.finalized', 'payload': {
            'id': 'calendar-message', 'type': 'SMS', 'messaging_profile_id': 'ordinary-booking',
            'to': [{'phone_number': self.call.caller, 'status': 'delivered'}]}}})
        api, row, _, _ = self._submitted_reminder()
        self.env['connect.telnyx.delivery']._reconcile()
        self.assertEqual(row.sms_state, 'delivered')
        api.assert_called_once()

    def test_contradictory_delivery_does_not_prevent_later_expiry(self):
        api, row, webhook, payload = self._submitted_reminder()
        target = payload['to'][0]
        event = {'event_type': 'message.finalized', 'payload': payload}
        for status in ('delivery_unconfirmed', 'delivered'):
            target['status'] = status
            for source in (payload, target):
                for field in ('error', 'errors'):
                    source[field] = [{'code': '40001'}]
                    self.assertTrue(webhook._delivery_event(event))
                    self.assertEqual(row.sms_state, 'submitted')
                    del source[field]
        target['status'] = 'delivery_unconfirmed'
        webhook._delivery_event(event)
        self.assertEqual(row.sms_state, 'unconfirmed')
        target.update(status='expired', errors=[{'code': '40001'}])
        webhook._delivery_event(event)
        self.assertEqual(row.sms_state, 'failed')
        target.update(status='delivered', errors=[])
        webhook._delivery_event(event)
        self.assertEqual(row.sms_state, 'failed')
        api.assert_called_once()

    def test_delivery_checks_reminder_addresses_and_can_resolve_uncertainty(self):
        api, row, webhook, payload = self._submitted_reminder()
        target = payload['to'][0]
        due = row.sms_due
        for wrong in ({'from': {'phone_number': '+12025550142'}}, {'type': 'MMS'},
                      {'direction': 'inbound'}, {'messaging_profile_id': 'other'},
                      {'to': [dict(target, phone_number='+12025550142')]}, {'to': [target, target]},
                      {'cc': [{'phone_number': '+12025550142'}]}):
            webhook._delivery_event({'event_type': 'message.finalized', 'payload': dict(payload, **wrong)})
            self.assertEqual(row.sms_state, 'submitted')
        event = {'event_type': 'message.finalized', 'payload': payload}
        webhook._delivery_event(event)
        self.assertEqual(row.sms_state, 'unconfirmed')
        profile = self.env['connect.telnyx.sms.profile'].new({'profile_sid': row.sms_profile})
        with self.assertRaisesRegex(UserError, 'appointment reminders'):
            profile._check_strict()
        self.assertFalse(self.Booking.sudo()._claim_sms(due))
        target['status'] = 'delivered'
        webhook._delivery_event(event)
        target['status'] = 'delivery_failed'
        webhook._delivery_event(event)
        self.assertEqual(row.sms_state, 'delivered')
        api.assert_called_once()

    def test_no_retry_after_ambiguous_dispatch(self):
        api = self._mock_sms()
        api.side_effect = UserError('Timeout')
        row = self._sms_booking()
        due = row.sms_due
        claim = self.Booking.sudo()._claim_sms(due)
        self._dispatch_sms(row, claim[1], due)
        self._dispatch_sms(row, claim[1], due)
        self.assertEqual(row.sms_state, 'review')
        self.assertFalse(self.Booking.sudo()._claim_sms(due))
        api.assert_called_once()

    def test_stop_does_not_prevent_booking_and_profile_changes_block_dispatch(self):
        self._sms_enabled()
        self._keyword()
        result = self._act('book_appointment', **self.data, sms_confirmed=True)
        self.assertTrue(result['ok'], result)
        self.assertEqual(result['sms_reminder'], 'blocked')
        self.assertIn('reference', result)

    def test_late_dispatch_and_unexpected_profile_are_skipped(self):
        row = self._sms_booking()
        self.assertEqual(row._sms_check(row.sms_due + timedelta(minutes=11)), 'missed')
        self.env['connect.settings'].sudo().set_param('telnyx_messaging_profile_id', 'new-profile')
        self.assertFalse(self.Booking.sudo()._claim_sms(row.sms_due)[1])
        self.assertEqual(row.sms_state, 'blocked')
