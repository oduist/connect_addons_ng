# -*- coding: utf-8 -*-
"""Public JSON endpoints backing the phone status / opening hours snippets."""
import json
from datetime import datetime, timedelta

from odoo.exceptions import AccessError
from odoo.tests import HttpCase, new_test_user, tagged

from ..controllers.main import ConnectFreeswitchWebsite


@tagged('post_install', '-at_install', 'connect_freeswitch_website')
class TestScheduleEndpoints(HttpCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.open_calendar = cls.env['resource.calendar'].create({
            'name': 'Always Open',
            'tz': 'UTC',
            'attendance_ids': [
                (0, 0, {
                    'name': 'All day', 'dayofweek': str(day),
                    'hour_from': 0.0, 'hour_to': 24.0,
                }) for day in range(7)
            ],
        })
        cls.closed_calendar = cls.env['resource.calendar'].create({
            'name': 'Always Closed',
            'tz': 'UTC',
            'attendance_ids': [],
        })
        cls.open_schedule = cls.env['connect.schedule'].create({
            'name': 'Open Schedule', 'calendar_id': cls.open_calendar.id})
        cls.closed_schedule = cls.env['connect.schedule'].create({
            'name': 'Closed Schedule', 'calendar_id': cls.closed_calendar.id})
        cls.number = cls.env['connect.freeswitch.number'].create({
            'phone_number': '+41215121140',
            'schedule_enabled': True,
            'schedule_id': cls.open_schedule.id,
        })
        cls.closed_number = cls.env['connect.freeswitch.number'].create({
            'phone_number': '+41215121141',
            'schedule_enabled': True,
            'schedule_id': cls.closed_schedule.id,
        })
        cls.plain_number = cls.env['connect.freeswitch.number'].create({
            'phone_number': '+41215121142',
        })

    def test_status_available(self):
        resp = self.url_open(
            '/freeswitch/schedule/status/%d' % self.number.id)
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertTrue(data['available'])
        self.assertEqual(data['phone_number'], '+41215121140')

    def test_status_without_closing_time(self):
        data = self.url_open(
            '/freeswitch/schedule/status/%d' % self.number.id).json()
        self.assertTrue(data['available'])
        self.assertEqual(data['status_text'], '')

    def test_closing_time_joins_adjacent_windows(self):
        self.closed_calendar.attendance_ids = [(0, 0, {
            'name': 'Shift', 'dayofweek': dayofweek,
            'hour_from': hour_from, 'hour_to': hour_to,
        }) for dayofweek, hour_from, hour_to in (
            ('0', 8, 12), ('0', 12, 17), ('0', 20, 24), ('1', 0, 6))]
        closing_time = ConnectFreeswitchWebsite()._get_closing_time
        for until, expected in (
                # Monday: consecutive shifts, then a night shift.
                (datetime(2026, 8, 3, 12), datetime(2026, 8, 3, 17)),
                (datetime(2026, 8, 3, 23, 59, 59, 999999), datetime(2026, 8, 4, 6))):
            self.assertEqual(
                closing_time(self.closed_schedule, until).replace(tzinfo=None),
                expected)

    def test_status_unavailable(self):
        resp = self.url_open(
            '/freeswitch/schedule/status/%d' % self.closed_number.id)
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertFalse(data['available'])

    def test_status_no_schedule_404(self):
        resp = self.url_open(
            '/freeswitch/schedule/status/%d' % self.plain_number.id)
        self.assertEqual(resp.status_code, 404)

    def test_status_unknown_404(self):
        resp = self.url_open('/freeswitch/schedule/status/99999999')
        self.assertEqual(resp.status_code, 404)

    def test_opening_hours_days(self):
        resp = self.url_open(
            '/freeswitch/schedule/opening_hours/%d?days=5' % self.number.id)
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(len(data['days']), 5)
        day = data['days'][0]
        self.assertFalse(day['closed'])
        self.assertIn('–', day['hours'])
        self.assertTrue(day['date_short'])
        self.assertTrue(day['date_long'])

    def test_opening_hours_days_clamped(self):
        resp = self.url_open(
            '/freeswitch/schedule/opening_hours/%d?days=500' % self.number.id)
        self.assertEqual(len(resp.json()['days']), 60)
        resp = self.url_open(
            '/freeswitch/schedule/opening_hours/%d?days=bogus' % self.number.id)
        self.assertEqual(len(resp.json()['days']), 10)

    def test_opening_hours_closed_calendar(self):
        resp = self.url_open(
            '/freeswitch/schedule/opening_hours/%d?days=3'
            % self.closed_number.id)
        data = resp.json()
        self.assertTrue(all(day['closed'] for day in data['days']))

    def test_opening_hours_holiday_label(self):
        now = datetime.utcnow()
        self.env['resource.calendar.leaves'].create({
            'name': 'Company Day',
            'calendar_id': self.open_calendar.id,
            'date_from': now - timedelta(days=1),
            'date_to': now + timedelta(days=1),
        })
        resp = self.url_open(
            '/freeswitch/schedule/opening_hours/%d?days=1' % self.number.id)
        day = resp.json()['days'][0]
        self.assertIn('Company Day', day['label'])

    def test_designer_picker_only_exposes_scheduled_numbers(self):
        editor = new_test_user(self.env, login='phone_editor', groups='website.group_website_designer')
        model = self.env['connect.freeswitch.number'].with_user(editor)
        choices = model.website_schedule_numbers()
        self.assertIn({'id': self.number.id, 'phone_number': self.number.phone_number}, choices)
        self.assertNotIn(self.plain_number.id, [row['id'] for row in choices])
        with self.assertRaises(AccessError):
            model.browse(self.number.id).read(['phone_number'])
        with self.assertRaises(AccessError):
            self.open_schedule.with_user(editor).read(['name'])
        with self.assertRaises(AccessError):
            model.with_user(self.env.ref('base.public_user')).website_schedule_numbers()

    def test_restricted_editor_gets_no_number_picker(self):
        # website_schedule_numbers() refuses restricted editors, so evaluating
        # the picker for them would fail the whole request.
        for group, visible in (('website.group_website_designer', True),
                               ('website.group_website_publisher', False)):
            login = 'phone_options_%s' % visible
            new_test_user(self.env, login=login, password=login, groups='base.group_user,' + group)
            self.authenticate(login, login)
            response = self.url_open(
                '/web/dataset/call_kw/ir.ui.view/render_public_asset',
                data=json.dumps({'jsonrpc': '2.0', 'method': 'call', 'params': {
                    'model': 'ir.ui.view', 'method': 'render_public_asset',
                    'args': ['website.snippets', {}], 'kwargs': {}}}),
                headers={'Content-Type': 'application/json'}, timeout=60).json()
            self.assertNotIn('error', response)
            html = response['result']
            self.assertIn('data-selector', html)
            self.assertEqual(self.number.phone_number in html, visible)
            for snippet in ('s_connect_phone_status', 's_connect_phone_opening_hours'):
                self.assertEqual('data-selector=".%s"' % snippet in html, visible)

    def test_website_builder_registers_both_inner_snippets(self):
        arch = self.env.ref('website.snippets')._get_combined_arch()
        snippets = arch.xpath("//*[@id='snippet_content']//t/@t-snippet")
        for name in ('s_phone_status', 's_phone_opening_hours'):
            self.assertIn('connect_freeswitch_website.' + name, snippets)
