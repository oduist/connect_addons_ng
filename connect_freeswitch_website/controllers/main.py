# -*- coding: utf-8 -*-
from odoo.addons.connect import compat
import logging
from datetime import datetime, timedelta

import pytz
from werkzeug.exceptions import NotFound

from odoo import _ as translate
from odoo import http
from odoo.http import request
from odoo.tools import format_date, format_time

logger = logging.getLogger(__name__)

MAX_DAYS = 60


class ConnectFreeswitchWebsite(http.Controller):
    """Public read-only JSON endpoints backing the phone status and
    opening hours website snippets. Only numbers with an enabled working
    schedule are exposed; everything else is a 404."""

    def _get_number(self, number_id):
        number = request.env['connect.freeswitch.number'].sudo().browse(
            number_id).exists()
        if not number or not number.schedule_enabled or not number.schedule_id:
            raise NotFound()
        return number

    def _get_closing_time(self, schedule, until):
        """Local end of the current opening, joined across adjacent windows
        such as consecutive shifts and midnight. None without a closing time
        in the coming week.

        A calendar day ends at 23:59:59.999999 or 23:59, hence the tolerance.
        """
        until = pytz.utc.localize(until).astimezone(
            pytz.timezone(schedule.calendar_id.tz or 'UTC'))
        horizon = until + timedelta(days=7)
        for day in schedule.get_day_data(until.date(), 9):
            for start, stop in day['windows']:
                if start - timedelta(minutes=1) <= until < stop:
                    until = stop
        return until if until < horizon else None

    @http.route('/freeswitch/schedule/status/<int:number_id>',
                type='http', auth='public', website=True, methods=['GET'])
    def schedule_status(self, number_id, **kwargs):
        number = self._get_number(number_id)
        schedule = number.schedule_id
        status = schedule.get_status()
        env = request.env
        tz = pytz.timezone(schedule.calendar_id.tz or 'UTC')
        today = datetime.now(tz).date()

        def local(dt_utc):
            return pytz.utc.localize(dt_utc).astimezone(tz)

        def day_label(date):
            pattern = 'EEEE, MMM d' if (date - today).days >= 7 else 'EEEE'
            return format_date(env, date, date_format=pattern)

        status_text = ''
        until = status['available'] and status['until'] and \
            self._get_closing_time(schedule, status['until'])
        if until:
            time_str = format_time(env, until.time(), time_format='short')
            if until.date() == today:
                status_text = translate('available until %s', time_str)
            else:
                status_text = translate(
                    'available until %(day)s %(time)s',
                    day=day_label(until.date()),
                    time=time_str)
        elif not status['available'] and status['next_open']:
            next_open = local(status['next_open'])
            time_str = format_time(env, next_open.time(), time_format='short')
            if next_open.date() == today:
                status_text = translate('opens at %s', time_str)
            elif next_open.date() == today + timedelta(days=1):
                status_text = translate('opens tomorrow %s', time_str)
            else:
                status_text = translate(
                    'opens %(day)s %(time)s',
                    day=day_label(next_open.date()),
                    time=time_str)
        return compat.json_response({
            'available': status['available'],
            'phone_number': number.phone_number,
            'status_text': status_text,
        })

    @http.route('/freeswitch/schedule/opening_hours/<int:number_id>',
                type='http', auth='public', website=True, methods=['GET'])
    def schedule_opening_hours(self, number_id, days=10, **kwargs):
        number = self._get_number(number_id)
        schedule = number.schedule_id
        env = request.env
        try:
            days = max(1, min(int(days), MAX_DAYS))
        except (TypeError, ValueError):
            days = 10
        tz = pytz.timezone(schedule.calendar_id.tz or 'UTC')
        today = datetime.now(tz).date()
        day_list = []
        for day in schedule.get_day_data(today, days):
            if day['windows']:
                hours = ', '.join(
                    '{} – {}'.format(
                        format_time(env, s.time(), time_format='short'),
                        format_time(env, e.time(), time_format='short'))
                    for s, e in day['windows'])
            else:
                hours = translate('Closed')
            day_list.append({
                'date_short': format_date(
                    env, day['date'], date_format='dd.MM.yyyy'),
                'date_long': format_date(
                    env, day['date'], date_format='EEEE, dd.MM.yyyy'),
                'hours': hours,
                'label': day['label'] or '',
                'closed': not day['windows'],
            })
        return compat.json_response({
            'phone_number': number.phone_number,
            'days': day_list,
        })
