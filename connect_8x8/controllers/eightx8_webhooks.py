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
from contextlib import contextmanager

from psycopg2.extensions import TransactionRollbackError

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
        if not isinstance(value, dict) or not isinstance(value.get('payload') or {}, dict):
            return None
        return value

    @staticmethod
    @contextmanager
    def _event_lock(key):
        """Handle the events of one session or message one at a time.

        The call action and the call status of a new leg can arrive together,
        and each would log its own call. Nothing is written yet, so commit
        after waiting: the new snapshot sees what the previous event stored.
        The session lock is released only after our own changes are visible.
        """
        if not key:
            yield
            return
        cr = request.env.cr
        params = ('connect_8x8.webhook', str(key))
        cr.execute('SELECT pg_advisory_lock(hashtext(%s), hashtext(%s))', params)
        try:
            # This also clears the record cache.
            cr.commit()
            yield
            cr.commit()
        except BaseException:
            # A failed transaction refuses even the unlock.
            cr.rollback()
            raise
        finally:
            cr.execute('SELECT pg_advisory_unlock(hashtext(%s), hashtext(%s))', params)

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
        payload = event.get('payload') or {}
        with self._event_lock(payload.get('sessionId')):
            getattr(self._webhook_model(model), method)(payload)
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
        with self._event_lock(payload.get('sessionId')):
            try:
                flow = self._webhook_model('connect.call')._eightx8_on_call_action(
                    payload)
            except TransactionRollbackError:
                # Odoo replays the request in a fresh transaction.
                raise
            except Exception:
                logger.exception('8x8 call action failed:')
                flow = Callflow()
                flow.say('An application error occurred. Goodbye!')
                flow.hangup()
            return self._callflow_response(flow)

    @route('/8x8/webhook/voice/status', methods=['POST'], type='http',
           auth='public', csrf=False, readonly=False)
    def voice_status(self, **kw):
        return self._handle('connect.call', '_on_eightx8_call_status')

    @route('/8x8/webhook/voice/summary', methods=['POST'], type='http',
           auth='public', csrf=False, readonly=False)
    def voice_summary(self, **kw):
        return self._handle('connect.call', '_on_eightx8_session_summary')

    @route('/8x8/webhook/voice/recording', methods=['POST'], type='http',
           auth='public', csrf=False, readonly=False)
    def voice_recording(self, **kw):
        return self._handle('connect.recording', '_on_eightx8_recording_status')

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
        with self._event_lock((event.get('payload') or {}).get('umid')):
            self._webhook_model('connect.message')._eightx8_receive(event)
        return compat.json_response({})
