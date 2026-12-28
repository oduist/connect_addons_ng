# -*- coding: utf-8 -*-
from odoo.addons.connect import compat
import json
import logging
from contextlib import contextmanager

from odoo.http import Controller, request, route

from .token_auth import check_infobip_webhook_auth, unauthorized_response

logger = logging.getLogger(__name__)


class ConnectInfobipController(Controller):
    """Infobip webhook endpoints (ADR-036).

    All routes are public POST JSON endpoints authenticated by the shared
    webhook token, executed as the special webhook user, and declared
    readonly=False explicitly — every handler writes ledger records and
    issues REST call-control actions.
    """

    def _parse_event(self):
        try:
            event = json.loads(request.httprequest.get_data() or b'{}')
        except ValueError:
            event = None
        if not isinstance(event, dict):
            logger.error('Infobip webhook: invalid JSON body.')
            return None
        return event

    @staticmethod
    def _voice_lock_key(event):
        """The first leg of the conversation this event belongs to."""
        properties = event.get('properties') or {}
        call = properties.get('call') or properties.get('callLog') or event.get('call') or {}
        dialog = properties.get('dialog') or {}
        return ((call.get('customData') or {}).get('parent_sid')
                or (dialog.get('parentCall') or {}).get('id')
                or event.get('callId') or call.get('id')
                or event.get('dialogId') or properties.get('dialogId')
                or dialog.get('id'))

    @staticmethod
    @contextmanager
    def _event_lock(key):
        """Handle the events of one conversation one at a time.

        Odoo reads one snapshot per transaction, so an event that waited for
        a lock would not see the leg stored meanwhile and log it again.
        Nothing is written yet: commit after waiting to get a new snapshot.
        Click-to-call takes the same lock for the agent leg.
        """
        if not key:
            yield
            return
        cr = request.env.cr
        params = [str(key)]
        cr.execute('SELECT pg_advisory_lock(hashtext(%s))', params)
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
            cr.execute('SELECT pg_advisory_unlock(hashtext(%s))', params)

    def _handle_voice(self, kind):
        if not check_infobip_webhook_auth():
            return unauthorized_response()
        event = self._parse_event()
        if event is None:
            return compat.json_response({}, status=400)
        with self._event_lock(self._voice_lock_key(event)):
            self._webhook_model('connect.call')._on_infobip_voice_event(
                event, kind)
        return compat.json_response({})

    def _webhook_model(self, model):
        return request.env[model].with_user(
            request.env.ref('connect.user_connect_webhook'))

    def _handle(self, model, method):
        if not check_infobip_webhook_auth():
            return unauthorized_response()
        event = self._parse_event()
        if event is None:
            return compat.json_response({}, status=400)
        getattr(self._webhook_model(model), method)(event)
        return compat.json_response({})

    @route('/infobip/webhook/voice/received', methods=['POST'], type='http',
           auth='public', csrf=False, readonly=False)
    def voice_received(self, **kw):
        return self._handle_voice('received')

    @route('/infobip/webhook/voice/event', methods=['POST'], type='http',
           auth='public', csrf=False, readonly=False)
    def voice_event(self, **kw):
        return self._handle_voice('event')

    @route('/infobip/webhook/message', methods=['POST'], type='http',
           auth='public', csrf=False, readonly=False)
    def message(self, **kw):
        return self._handle('connect.message', '_infobip_receive')

    @route('/infobip/webhook/whatsapp', methods=['POST'], type='http',
           auth='public', csrf=False, readonly=False)
    def whatsapp(self, **kw):
        return self._handle('connect.message', '_infobip_receive_whatsapp')

    @route('/infobip/webhook/message_status', methods=['POST'], type='http',
           auth='public', csrf=False, readonly=False)
    def message_status(self, **kw):
        return self._handle(
            'connect.message', '_infobip_process_delivery_report')
