# -*- coding: utf-8 -*-
"""Public meeting page.

Guests authenticate purely by the unguessable guest_token in the URL
(ADR-148); logged-in internal users join under their real identity so
their ledger channels resolve to connect.user.
"""
from odoo.addons.connect import compat
import json
import logging
import secrets

from odoo import http
from odoo.http import request
from werkzeug.exceptions import NotFound

logger = logging.getLogger(__name__)


class LivekitMeetController(http.Controller):

    @staticmethod
    def _get_room(guest_token):
        return request.env['connect.livekit.room'].sudo(
        )._get_room_by_guest_token(guest_token)

    @http.route('/livekit/meet/<string:guest_token>', methods=['GET'],
                type='http', auth='public', csrf=False)
    def meet_page(self, guest_token, **kw):
        room = self._get_room(guest_token)
        if not room:
            raise NotFound()
        return request.render('connect_livekit.meet_page', {
            'room_title': room.name,
            'guest_token': guest_token,
            # Browsers cache static files for days. Load the new ones at once
            # after an upgrade.
            'version': request.env['ir.module.module'].sudo().search(
                [('name', '=', 'connect_livekit')]).latest_version,
        })

    @http.route('/livekit/meet/<string:guest_token>/join',
                methods=['POST'], type='http', auth='public', csrf=False)
    def meet_join(self, guest_token, **kw):
        room = self._get_room(guest_token)
        if not room:
            return compat.json_response(
                {'error': 'not found'}, status=404)
        try:
            payload = json.loads(
                request.httprequest.get_data(as_text=True) or '{}')
        except ValueError:
            payload = {}
        display_name = (payload.get('display_name') or '').strip()[:64]
        settings = request.env['connect.settings'].sudo()
        user = request.env.user
        if not user._is_public() and user.connect_user:
            identity = 'user-{}'.format(user.connect_user.id)
            display_name = display_name or user.name
        else:
            identity = 'guest-{}'.format(secrets.token_hex(4))
            display_name = display_name or 'Guest'
        room._ensure_livekit_room()
        if room.record and not room.egress_sid:
            # Outside the try: a serialization failure must reach Odoo,
            # which retries the request.
            room._lock_recording()
            try:
                room.action_start_recording()
            except Exception as e:
                # Recording must not block joining the meeting.
                logger.error('LiveKit auto-record failed for %s: %s',
                             room.room_name, e)
        token = settings._livekit_create_token(
            identity=identity, name=display_name,
            room_name=room.room_name, ttl=3600)
        return compat.json_response({
            'token': token,
            'ws_url': settings.get_param('livekit_ws_url'),
            'room_name': room.room_name,
            'display_name': display_name,
        })
