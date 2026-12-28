# -*- coding: utf-8 -*

import logging
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from werkzeug.exceptions import Unauthorized

from odoo import Command, fields, http
from .main import ConnectElevenlabsController

logger = logging.getLogger(__name__)


class CalendarController(http.Controller):

    @staticmethod
    def _booking_call(data):
        call = http.request.env['connect.call'].sudo()._elevenlabs_tool_call(data)
        if data.get('partner_id') and str(data['partner_id']) != str(call.partner.id):
            return call.browse()
        return call

    @staticmethod
    def _organizer(data, company):
        uid = ConnectElevenlabsController._tool_id(data.get('user_id'))
        organizer = http.request.env['res.users'].sudo().browse(uid).exists()
        if not organizer or not organizer.active or organizer.share or company not in organizer.company_ids:
            return False
        return organizer

    @staticmethod
    def _timezone(data):
        value = data.get('timezone')
        if isinstance(value, bool):
            raise ValueError('Invalid time zone')
        if value is None or value == '':
            user = http.request.env['res.users'].sudo().browse(data['user_id'])
            return ZoneInfo(user.partner_id.tz or 'UTC')
        try:
            return ZoneInfo(str(value))
        except (KeyError, ValueError, OSError):
            # A region without a city, such as "Europe", names a directory.
            return timezone(timedelta(hours=int(str(value))))

    @staticmethod
    def _now():
        return fields.Datetime.now()

    @staticmethod
    def _utc(local, tz):
        # A local timestamp at a DST gap or fold has no unique UTC instant.
        value = local.replace(tzinfo=tz)
        if value.utcoffset() != value.replace(fold=1).utcoffset():
            raise ValueError('Ambiguous local time')
        return value.astimezone(timezone.utc).replace(tzinfo=None)

    @http.route('/connect_elevenlabs/get_available_slots', methods=['POST'], type='http', auth='public',
                csrf=False)
    def get_available_slots(self):
        logger.info('Incoming request: /connect_elevenlabs/get_available_slots')
        kwargs = ConnectElevenlabsController._tool_payload()
        call = self._booking_call(kwargs)
        if not call and (kwargs.get('call_id') or kwargs.get('channel_sid')):
            return http.request.make_json_response({'status': 400, 'detail': 'Invalid call context.'})
        company = call.elevenlabs_agent.company_id if call else http.request.env.company
        organizer = self._organizer(kwargs, company)
        if not organizer:
            return http.request.make_json_response({'status': 400, 'detail': 'Unavailable organizer.'})
        kwargs['user_id'] = organizer.id
        try:
            tz = self._timezone(kwargs)
            day = (datetime.strptime(kwargs['start'], '%Y-%m-%d').date() if kwargs.get('start')
                   else datetime.now(tz).date() + timedelta(days=1))
            midnight = datetime.combine(day, datetime.min.time())
            start = self._utc(midnight + timedelta(hours=8), tz)
            stop = self._utc(midnight + timedelta(hours=18), tz)
        except (ValueError, KeyError, TypeError, OverflowError):
            return http.request.make_json_response({'status': 400, 'detail': 'Invalid date or time zone.'})
        busy = http.request.env['calendar.event'].sudo()._elevenlabs_busy(organizer, start, stop)

        def local(value):
            return value.replace(tzinfo=timezone.utc).astimezone(tz).strftime('%Y-%m-%d %H:%M:%S')

        free_intervals = []
        # Never offer the part of today that is already over.
        cursor = max(start, self._now())
        for busy_start, busy_stop in busy:
            if busy_start > cursor:
                free_intervals.append({'start': local(cursor), 'stop': local(busy_start)})
            cursor = max(cursor, busy_stop)
            if cursor >= stop:
                break
        if cursor < stop:
            free_intervals.append({'start': local(cursor), 'stop': local(stop)})
        return http.request.make_json_response(free_intervals)

    @http.route('/connect_elevenlabs/create_event', methods=['POST'], type='http', auth='public',
                csrf=False)
    def create_event(self):
        logger.info('Incoming request: /connect_elevenlabs/create_event')
        kwargs = ConnectElevenlabsController._tool_payload()
        call = self._booking_call(kwargs)
        partner = call.partner
        if not partner:
            return http.request.make_json_response(
                {'status': 400, 'detail': 'A call with a known contact is required.'})
        company = call.elevenlabs_agent.company_id
        organizer = self._organizer(kwargs, company)
        if not organizer:
            return http.request.make_json_response({'status': 400, 'detail': 'Unavailable organizer.'})
        kwargs['user_id'] = organizer.id
        try:
            tz = self._timezone(kwargs)
            start_date = self._utc(datetime.strptime(kwargs['start'], '%Y-%m-%d %H:%M:%S'), tz)
            stop_date = self._utc(datetime.strptime(kwargs['stop'], '%Y-%m-%d %H:%M:%S'), tz)
        except (ValueError, KeyError, TypeError, OverflowError):
            return http.request.make_json_response({'status': 400, 'detail': 'Invalid date or time zone.'})
        if stop_date <= start_date:
            return http.request.make_json_response({'status': 400, 'detail': 'Invalid meeting interval.'})
        events = http.request.env['calendar.event'].sudo()
        if events.search_count([
                ('user_id', '=', organizer.id), ('start', '=', start_date), ('stop', '=', stop_date),
                ('elevenlabs_booking_partner_id', '=', partner.id),
                ('elevenlabs_booking_company_id', '=', company.id), ('partner_ids', 'in', partner.ids)]):
            return http.request.make_json_response({'status': 200, 'detail': 'Event already exist!'})
        # An offered slot can start now. Leave the caller time to confirm it.
        if start_date < self._now() - timedelta(minutes=15):
            return http.request.make_json_response({'status': 400, 'detail': 'The meeting time is in the past.'})
        if events._elevenlabs_busy(organizer, start_date, stop_date):
            return http.request.make_json_response({'status': 409, 'detail': 'Time slot is busy.'})
        # Apply sudo last so the public route can flush the attendee relation.
        http.request.env['calendar.event'].with_user(organizer).sudo().with_company(company).create({
            'name': kwargs.get('name') or 'Customer appointment',
            'elevenlabs_booking_partner_id': partner.id,
            'elevenlabs_booking_company_id': company.id,
            'start': start_date,
            'stop': stop_date,
            'user_id': organizer.id,
            'partner_ids': [Command.set((organizer.partner_id | partner).ids)],
        })
        return http.request.make_json_response({'status': 201, 'detail': 'Event successfully created'})

    @http.route('/connect_elevenlabs/get_current_date', methods=['POST'], type='http', auth='public', csrf=False)
    def get_current_date(self):
        logger.info('Incoming request: /connect_elevenlabs/get_current_date')
        if not ConnectElevenlabsController.check_tool_token():
            raise Unauthorized()
        return http.request.make_json_response({'current_date': str(datetime.now())})

    @http.route('/connect_elevenlabs/get_meetings', methods=['POST'], type='http', auth='public',
                csrf=False)
    def get_meetings(self):
        logger.info('Incoming request: /connect_elevenlabs/get_meetings')
        kwargs = ConnectElevenlabsController._tool_payload()
        call = self._booking_call(kwargs)
        if not call.partner:
            return http.request.make_json_response({'status': 400, 'detail': 'Known caller required'})
        meetings = []
        for event in http.request.env['calendar.event'].sudo()._elevenlabs_bookings(call):
            # The agent reads these times to the caller. Name the zone they are in.
            tz = event.user_id.partner_id.tz or 'UTC'

            def local(value, zone=ZoneInfo('UTC' if event.allday else tz)):
                return value.replace(tzinfo=timezone.utc).astimezone(zone).strftime('%Y-%m-%d %H:%M:%S')

            meetings.append({
                'id': event.id, 'name': event.name, 'start': local(event.start), 'stop': local(event.stop),
                'timezone': tz, 'user_id': [event.user_id.id, event.user_id.display_name],
            })
        return http.request.make_json_response({'status': 200, 'meetings': meetings})

    @http.route('/connect_elevenlabs/remove_meeting', methods=['POST'], type='http', auth='public',
                csrf=False)
    def remove_meeting(self):
        logger.info('Incoming request: /connect_elevenlabs/remove_meeting')
        kwargs = ConnectElevenlabsController._tool_payload()
        call = self._booking_call(kwargs)
        event_id = ConnectElevenlabsController._tool_id(kwargs.get('event_id'))
        if not call.partner or not event_id:
            return http.request.make_json_response(
                {'status': 400, 'detail': 'Known caller and event ID required'})
        event = http.request.env['calendar.event'].sudo()._elevenlabs_bookings(call, event_id)
        if not event:
            return http.request.make_json_response({'status': 404, 'detail': 'Event not found'})
        event.with_company(call.elevenlabs_agent.company_id).unlink()
        return http.request.make_json_response({'status': 200, 'detail': 'Event successfully removed'})
