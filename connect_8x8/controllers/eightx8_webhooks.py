# -*- coding: utf-8 -*-
"""8x8 webhook endpoints (ADR-170).

All routes are public POST JSON endpoints authenticated by the shared
webhook token, executed as the special webhook user, and declared
readonly=False explicitly: every handler writes ledger records. The
Voice Call Action route answers with the next callflow as JSON; the
other routes acknowledge with 200. Handlers are idempotent because 8x8
may deliver an event more than once.
"""
from odoo.addons.connect import compat
import json
import logging

from odoo.http import Controller, request, route

from odoo.addons.connect_8x8.models.callflow_response import Callflow, as_callflow

from .token_auth import check_eightx8_webhook_auth, unauthorized_response

logger = logging.getLogger(__name__)

MAX_WEBHOOK_BYTES = 256 * 1024


class ConnectEightX8Controller(Controller):

    @staticmethod
    def _parse_event():
        raw = request.httprequest.get_data() or b'{}'
        if len(raw) > MAX_WEBHOOK_BYTES:
            return None
        try:
            value = json.loads(raw)
        except ValueError:
            logger.error('8x8 webhook: invalid JSON body.')
            return None
        return value if isinstance(value, dict) else None

    @staticmethod
    def _webhook_model(model):
        return request.env[model].with_user(
            request.env.ref('connect.user_connect_webhook'))

    @staticmethod
    def _callflow_response(content):
        flow = as_callflow(content)
        body = request.env['connect.settings'].sudo(
        ).eightx8_apply_system_voice(flow.to_dict())
        return compat.json_response(body)

    def _handle(self, model, method):
        if not check_eightx8_webhook_auth():
            return unauthorized_response()
        event = self._parse_event()
        if event is None:
            return compat.json_response({}, status=400)
        getattr(self._webhook_model(model), method)(event.get('payload') or {})
        return compat.json_response({})

    @route('/8x8/webhook/voice/action', methods=['POST'], type='http',
           auth='public', csrf=False, readonly=False)
    def voice_action(self, **kw):
        if not check_eightx8_webhook_auth():
            return unauthorized_response()
        event = self._parse_event()
        if event is None:
            return compat.json_response({}, status=400)
        payload = event.get('payload') or {}
        try:
            flow = self._webhook_model('connect.call').eightx8_on_call_action(
                payload)
        except Exception:
            logger.exception('8x8 call action failed:')
            flow = Callflow()
            flow.say('An application error occurred. Goodbye!')
            flow.hangup()
        return self._callflow_response(flow)

    @route('/8x8/webhook/voice/status', methods=['POST'], type='http',
           auth='public', csrf=False, readonly=False)
    def voice_status(self, **kw):
        return self._handle('connect.call', 'on_eightx8_call_status')

    @route('/8x8/webhook/voice/summary', methods=['POST'], type='http',
           auth='public', csrf=False, readonly=False)
    def voice_summary(self, **kw):
        return self._handle('connect.call', 'on_eightx8_session_summary')

    @route('/8x8/webhook/voice/recording', methods=['POST'], type='http',
           auth='public', csrf=False, readonly=False)
    def voice_recording(self, **kw):
        return self._handle('connect.recording', 'on_eightx8_recording_status')

    @route('/8x8/webhook/sms/inbound', methods=['POST'], type='http',
           auth='public', csrf=False, readonly=False)
    def sms_inbound(self, **kw):
        return self._sms_event()

    @route('/8x8/webhook/sms/status', methods=['POST'], type='http',
           auth='public', csrf=False, readonly=False)
    def sms_status(self, **kw):
        return self._sms_event()

    def _sms_event(self):
        # Inbound messages and delivery receipts share one envelope shape;
        # connect.message dispatches on eventType.
        if not check_eightx8_webhook_auth():
            return unauthorized_response()
        event = self._parse_event()
        if event is None:
            return compat.json_response({}, status=400)
        self._webhook_model('connect.message').eightx8_receive(event)
        return compat.json_response({})
