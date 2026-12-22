# -*- coding: utf-8 -*

import json
import logging
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from werkzeug.exceptions import Unauthorized

from odoo import Command, http
from .main import ConnectElevenlabsController

logger = logging.getLogger(__name__)


class CalendarController(http.Controller):

    @staticmethod
    def _caller_partner(data):
        # The call reference is supplied by the tool's dynamic variable.
        # Never use a contact ID selected by the language model.
        call = http.request.env['connect.call'].sudo()._elevenlabs_tool_call(data)
        if call and data.get('partner_id') and str(data['partner_id']) != str(call.partner.id):
            return False
        return call.partner if call and call.elevenlabs_agent.company_id == http.request.env.company else False

    @staticmethod
    def _organizer(data):
        uid = str(data.get('user_id', ''))
        if not (uid.isascii() and uid.isdigit() and len(uid) <= 10 and 0 < int(uid) <= 2147483647):
            return False
        organizer = http.request.env['res.users'].sudo().browse(int(uid)).exists()
        if (not organizer or not organizer.active or organizer.share or
                http.request.env.company not in organizer.company_ids):
            return False
        return organizer.id

    @staticmethod
    def _timezone(data):
        value = data.get('timezone')
        if value is None or value == '':
            user = http.request.env['res.users'].sudo().browse(data['user_id'])
            return ZoneInfo(user.partner_id.tz or 'UTC')
        try:
            return ZoneInfo(str(value))
        except (KeyError, ValueError):
            return timezone(timedelta(hours=int(value)))

    @staticmethod
    def _utc(local, tz):
        return local.replace(tzinfo=tz).astimezone(timezone.utc).replace(tzinfo=None)

    @http.route('/connect_elevenlabs/get_available_slots', methods=['POST'], type='http', auth='public',
                csrf=False)
    def get_available_slots(self):
        logger.info('Incoming request: /connect_elevenlabs/get_available_slots')
        if not ConnectElevenlabsController.check_tool_token():
            raise Unauthorized()
        kwargs = json.loads(http.request.httprequest.get_data(as_text=True))
        user_id = self._organizer(kwargs)
        if not user_id:
            return http.request.make_json_response({'status': 400, 'detail': 'Unavailable organizer.'})
        kwargs['user_id'] = user_id
        tz = self._timezone(kwargs)
        if kwargs.get('start'):
            day = datetime.strptime(kwargs['start'], '%Y-%m-%d').date()
        else:
            day = datetime.now(tz).date() + timedelta(days=1)
        midnight = datetime.combine(day, datetime.min.time())
        start = self._utc(midnight + timedelta(hours=8), tz)
        stop = self._utc(midnight + timedelta(hours=18), tz)
        events = http.request.env['calendar.event'].sudo().search([
            ('user_id', '=', user_id), ('start', '<', stop), ('stop', '>', start)
        ], order='start asc')

        def local(value):
            return value.replace(tzinfo=timezone.utc).astimezone(tz).strftime('%Y-%m-%d %H:%M:%S')

        free_intervals = []
        cursor = start
        for event in events:
            if event.start > cursor:
                free_intervals.append({'start': local(cursor), 'stop': local(event.start)})
            cursor = max(cursor, event.stop)
            if cursor >= stop:
                break
        if cursor < stop:
            free_intervals.append({'start': local(cursor), 'stop': local(stop)})
        return http.request.make_json_response(free_intervals)

    @http.route('/connect_elevenlabs/create_event', methods=['POST'], type='http', auth='public',
                csrf=False)
    def create_event(self):
        logger.info('Incoming request: /connect_elevenlabs/create_event')
        if not ConnectElevenlabsController.check_tool_token():
            raise Unauthorized()
        kwargs = json.loads(http.request.httprequest.get_data(as_text=True))
        user_id = self._organizer(kwargs)
        if not user_id:
            return http.request.make_json_response({'status': 400, 'detail': 'Unavailable organizer.'})
        kwargs['user_id'] = user_id
        partner = self._caller_partner(kwargs)
        if not partner:
            return http.request.make_json_response(
                {'status': 400, 'detail': 'A call with a known contact is required.'})
        tz = self._timezone(kwargs)
        start_date = self._utc(datetime.strptime(kwargs['start'], "%Y-%m-%d %H:%M:%S"), tz)
        stop_date = self._utc(datetime.strptime(kwargs['stop'], "%Y-%m-%d %H:%M:%S"), tz)
        if stop_date <= start_date:
            return http.request.make_json_response({'status': 400, 'detail': 'Invalid meeting interval.'})
        events = http.request.env['calendar.event'].sudo().search([
            ('user_id', '=', user_id), ('start', '<', stop_date), ('stop', '>', start_date)])
        if any(event.start == start_date and event.stop == stop_date
               and partner in event.partner_ids for event in events):
            return http.request.make_json_response({'status': 200, 'detail': 'Event already exist!'})
        if events:
            return http.request.make_json_response({'status': 409, 'detail': 'Time slot is busy.'})
        organizer = http.request.env['res.users'].sudo().browse(user_id)
        # with_user() after sudo() drops the sudo flag, so the event was
        # created as the target user *without* elevated rights. The deferred
        # write of the computed partner_ids is then checked at the end of the
        # request -- in the public env this route runs under -- and answers
        # 403 "Public user doesn't have 'read' access to res.partner", which
        # reaches the agent as a failed tool call. Take the user first, then
        # sudo, so the event still belongs to the target user.
        http.request.env['calendar.event'].with_user(user_id).sudo().create({
            'name': kwargs.get('name', 'Unknowns'),
            'start': start_date,
            'stop': stop_date,
            'user_id': user_id,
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
        if not ConnectElevenlabsController.check_tool_token():
            raise Unauthorized()
        kwargs = json.loads(http.request.httprequest.get_data(as_text=True))
        partner = self._caller_partner(kwargs)
        if not partner:
            return http.request.make_json_response({'status': 400, 'detail': 'Known caller required'})
        events = http.request.env['calendar.event'].sudo().search(
            [('partner_ids', 'in', [partner.id])],
            order='start desc'
        ).read(['id', 'name', 'start', 'stop', 'user_id', 'location', 'description'])
        return http.request.make_json_response({'status': 200, 'meetings': events})

    @http.route('/connect_elevenlabs/remove_meeting', methods=['POST'], type='http', auth='public',
                csrf=False)
    def remove_meeting(self):
        logger.info('Incoming request: /connect_elevenlabs/remove_meeting')
        if not ConnectElevenlabsController.check_tool_token():
            raise Unauthorized()
        kwargs = json.loads(http.request.httprequest.get_data(as_text=True))
        partner = self._caller_partner(kwargs)
        if not partner or not kwargs.get('event_id'):
            return http.request.make_json_response(
                {'status': 400, 'detail': 'Known caller and event ID required'})
        event = http.request.env['calendar.event'].sudo().search([
            ('id', '=', kwargs['event_id']), ('partner_ids', 'in', [partner.id])], limit=1)
        if not event:
            return http.request.make_json_response({'status': 404, 'detail': 'Event not found'})
        event.unlink()
        return http.request.make_json_response({'status': 200, 'detail': 'Event successfully removed'})
