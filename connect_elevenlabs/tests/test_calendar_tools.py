# -*- coding: utf-8 -*-
"""Calendar tool webhooks the ElevenLabs agent calls during a conversation.

These routes are `auth='public'`: the request runs as the public user, and a
failure surfaces to the caller as "I am not able to create the booking" — so
both the access path and the timezone arithmetic are worth pinning.
"""
import json
from unittest.mock import patch

from odoo import Command
from odoo.tests import HttpCase, tagged, new_test_user

from ..controllers import calendar

AGENT_TOKEN = 'calendar_tool_test_token'


@tagged('post_install', '-at_install')
class TestCalendarTools(HttpCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env['connect.settings'].sudo().set_param('elevenlabs_enabled', True)
        cls.env['connect.settings'].sudo().set_param(
            'elevenlabs_agent_token', AGENT_TOKEN)
        cls.organizer = new_test_user(
            cls.env, login='el_calendar_owner', groups='base.group_user')
        cls.caller = cls.env['res.partner'].create({'name': 'Calendar caller'})
        cls.agent = cls.env['connect.elevenlabs_agent'].sudo().create({
            'name': 'Customer tools', 'agent_uid': 'agent_calendar_tools'})
        cls.call = cls.env['connect.call'].sudo().create({
            'partner': cls.caller.id, 'elevenlabs_agent': cls.agent.id})
        cls.channel = cls.env['connect.channel'].sudo().create({'call': cls.call.id, 'sid': 'CAcalendartools'})

    def _post(self, path, payload, token=AGENT_TOKEN):
        headers = {'Content-Type': 'application/json'}
        payload = {'channel_sid': self.channel.sid, 'call_id': str(self.call.id), **payload}
        if token:
            headers['x-elevenlabs-agent-token'] = token
        return self.url_open(
            '/connect_elevenlabs/' + path,
            data=json.dumps(payload),
            headers=headers,
        )

    def test_create_event_books_for_the_target_user(self):
        """The event is created despite the route running as the public user.

        with_user() after sudo() drops the sudo flag; the deferred write of
        the computed partner_ids was then checked as the public user and the
        route answered 403.
        """
        response = self._post('create_event', {
            'user_id': self.organizer.id,
            'name': 'Meeting with Jack',
            'start': '2026-08-25 14:00:00',
            'stop': '2026-08-25 15:00:00',
            'timezone': '2',
        })

        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()['status'], 201)
        event = self.env['calendar.event'].sudo().search(
            [('name', '=', 'Meeting with Jack'),
             ('user_id', '=', self.organizer.id)])
        self.assertEqual(len(event), 1)
        # 14:00 at UTC+2 is 12:00 UTC, and the event belongs to the user the
        # agent booked for -- not to the public user the request ran as.
        self.assertEqual(str(event.start), '2026-08-25 12:00:00')
        self.assertEqual(event.create_uid, self.organizer)
        self.assertIn(self.caller, event.partner_ids)

    def test_calendar_tools_are_scoped_to_the_call_partner(self):
        appointment = {
            'user_id': self.organizer.id, 'name': 'Only my appointment',
            'start': '2026-08-31 13:00:00', 'stop': '2026-08-31 14:00:00',
            'timezone': 'UTC',
        }
        self.assertEqual(self._post('create_event', appointment).json()['status'], 201)
        conflict = dict(appointment, start='2026-08-31 13:30:00', stop='2026-08-31 14:30:00')
        self.assertEqual(self._post('create_event', conflict).json()['status'], 409)
        events = self._post('get_meetings', {}).json()['meetings']
        self.assertEqual(len(events), 1)
        event_id = events[0]['id']
        stranger = self.env['res.partner'].create({'name': 'Another caller'})
        other = self.env['connect.call'].create({'partner': stranger.id})
        foreign = {'call_id': other.id, 'partner_id': self.caller.id, 'event_id': event_id}
        self.assertEqual(self._post('get_meetings', foreign).json()['status'], 400)
        self.assertEqual(self._post('remove_meeting', foreign).json()['status'], 400)
        self.assertEqual(self._post('get_meetings', {'call_id': ''}).json()['status'], 400)
        self.assertEqual(self._post('remove_meeting', {'event_id': event_id}).json()['status'], 200)

    def test_busy_intervals_are_clipped_and_merged(self):
        for start, stop in [('01 22:00', '02 10:00'), ('02 09:00', '02 09:30'),
                            ('02 16:00', '02 19:00'), ('02 20:00', '02 21:00')]:
            self.env['calendar.event'].with_user(self.organizer).sudo().create({
                'name': 'Busy', 'user_id': self.organizer.id,
                'start': '2026-09-' + start + ':00', 'stop': '2026-09-' + stop + ':00',
            })
        slots = self._post('get_available_slots', {
            'user_id': self.organizer.id, 'start': '2026-09-02', 'timezone': 'UTC',
        }).json()
        self.assertEqual(slots, [{'start': '2026-09-02 10:00:00', 'stop': '2026-09-02 16:00:00'}])

    def test_create_event_is_idempotent(self):
        payload = {
            'user_id': self.organizer.id,
            'name': 'Repeat booking',
            'start': '2026-08-26 09:00:00',
            'stop': '2026-08-26 10:00:00',
            'timezone': '2',
        }
        self._post('create_event', payload)

        again = self._post('create_event', payload)

        self.assertEqual(again.json()['status'], 200)
        self.assertEqual(again.json()['detail'], 'Event already exist!')
        self.assertEqual(self.env['calendar.event'].sudo().search_count(
            [('name', '=', 'Repeat booking')]), 1)

    def test_invitations_and_group_bookings_remain_under_organizer_control(self):
        appointment = {
            'user_id': self.organizer.id, 'name': 'Customer booking',
            'start': '2026-08-31 13:00:00', 'stop': '2026-08-31 14:00:00', 'timezone': 'UTC',
        }
        self.assertEqual(self._post('create_event', appointment).json()['status'], 201)
        event_id = self._post('get_meetings', {}).json()['meetings'][0]['id']
        booking = self.env['calendar.event'].sudo().browse(event_id)
        self.assertEqual(booking.elevenlabs_booking_partner_id, self.caller)
        self.assertEqual(booking.elevenlabs_booking_company_id, self.agent.company_id)
        invitation = booking.copy({'name': 'Private invitation', 'partner_ids': [Command.set(self.caller.ids)]})
        self.assertFalse(invitation.elevenlabs_booking_partner_id)
        booking.partner_ids = [Command.link(self.env.company.partner_id.id)]
        self.assertEqual(self._post('get_meetings', {}).json()['meetings'], [])
        for event in (invitation, booking):
            self.assertEqual(self._post('remove_meeting', {'event_id': event.id}).json()['status'], 404)
            self.assertTrue(event.exists())
        booking.partner_ids = [Command.unlink(self.env.company.partner_id.id)]
        booking.elevenlabs_booking_company_id = self.env['res.company'].create({'name': 'Booking company'})
        self.assertEqual(self._post('remove_meeting', {'event_id': event_id}).json()['status'], 404)

    def test_rejects_bad_dates_and_expired_call(self):
        data = {'user_id': self.organizer.id, 'start': '2026-03-29 03:15:00',
                'stop': '2026-03-29 05:15:00', 'timezone': 'Europe/Chisinau'}
        for values in ({}, {'timezone': 'nowhere'}, {'timezone': 40}, {'start': []}, {'stop': None}):
            self.assertEqual(self._post('create_event', dict(data, **values)).json()['status'], 400)
        # With the tzdata package a region without a city names a directory.
        with patch.object(calendar, 'ZoneInfo', side_effect=IsADirectoryError(21, 'Is a directory')):
            self.assertEqual(self._post('create_event', dict(data, timezone='Europe')).json()['status'], 400)
        self.assertEqual(self._post('create_event', dict(data, timezone='Europe')).json()['status'], 400)
        self.assertEqual(self._post('get_available_slots', {'user_id': self.organizer.id,
                                                            'start': 'tomorrow'}).json()['status'], 400)
        self.assertEqual(self._post('remove_meeting', {'event_id': [234]}).json()['status'], 400)
        self.assertEqual(self.url_open('/connect_elevenlabs/create_event', data='[]',
                                      headers={'x-elevenlabs-agent-token': AGENT_TOKEN}).status_code, 400)
        self.call.status = 'completed'
        self.assertEqual(self._post('get_meetings', {}).json()['status'], 400)
        self.assertFalse(self.env['connect.call'].sudo()._elevenlabs_tool_call({
            'call_id': self.call.id, 'channel_sid': self.channel.sid}))

    def test_free_slots_are_labelled_in_the_caller_timezone(self):
        """East of UTC the day window used to come back as the day before."""
        response = self._post('get_available_slots', {
            'user_id': self.organizer.id,
            'start': '2026-08-27',
            'timezone': '2',
        })

        slots = response.json()
        self.assertEqual(slots, [{'start': '2026-08-27 08:00:00',
                                  'stop': '2026-08-27 18:00:00'}])

    def test_free_slots_split_around_a_booking(self):
        self._post('create_event', {
            'user_id': self.organizer.id,
            'name': 'Busy hour',
            'start': '2026-08-28 14:00:00',
            'stop': '2026-08-28 15:00:00',
            'timezone': '2',
        })

        slots = self._post('get_available_slots', {
            'user_id': self.organizer.id,
            'start': '2026-08-28',
            'timezone': '2',
        }).json()

        self.assertEqual([s['stop'] for s in slots][0], '2026-08-28 14:00:00')
        self.assertEqual([s['start'] for s in slots][1], '2026-08-28 15:00:00')

    def test_tools_reject_a_missing_token(self):
        response = self._post('create_event', {
            'user_id': self.organizer.id,
            'name': 'Unauthorized',
            'start': '2026-08-29 14:00:00',
            'stop': '2026-08-29 15:00:00',
        }, token=None)

        self.assertEqual(response.status_code, 401)
        self.assertFalse(self.env['calendar.event'].sudo().search_count(
            [('name', '=', 'Unauthorized')]))
