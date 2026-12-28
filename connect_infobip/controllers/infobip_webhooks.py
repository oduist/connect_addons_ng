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
        call = properties.get('call') or properties.get('callLog') or {}
        if not call and isinstance(event.get('call'), dict):
            call = event['call']
        dialog = properties.get('dialog') or {}
        return ((call.get('customData') or {}).get('parent_sid')
                or (dialog.get('parentCall') or {}).get('id')
                or dialog.get('parentCallId')
                or event.get('callId') or call.get('id') or call.get('callId')
                or event.get('dialogId') or properties.get('dialogId')
                or dialog.get('id'))

    @staticmethod
    def _message_lock_keys(event, name):
        """One key per result: the correspondent or the message."""
        results = event.get('results')
        return [
            result.get(name) or result.get('messageId')
            for result in (results if isinstance(results, list) else [])
            if isinstance(result, dict)]

    @staticmethod
    @contextmanager
    def _event_lock(*keys):
        """Handle the events of one conversation or message one at a time.

        Odoo reads one snapshot per transaction, so an event that waited for
        a lock would not see the leg stored meanwhile and log it again.
        Nothing is written yet: commit after waiting to get a new snapshot.
        Click-to-call takes the same lock for the agent leg, and sending a
        message takes it for the message ID.
        """
        # Requests with several keys must take them in one order.
        keys = sorted({str(key) for key in keys if key})
        if not keys:
            yield
            return
        cr = request.env.cr
        held = []
        try:
            for key in keys:
                cr.execute('SELECT pg_advisory_lock(hashtext(%s))', [key])
                held.append(key)
            # This also clears the record cache.
            cr.commit()
            yield
            cr.commit()
        except BaseException:
            # A failed transaction refuses even the unlock.
            cr.rollback()
            raise
        finally:
            for key in held:
                cr.execute('SELECT pg_advisory_unlock(hashtext(%s))', [key])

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

    def _handle_messages(self, method, lock_by):
        if not check_infobip_webhook_auth():
            return unauthorized_response()
        event = self._parse_event()
        if event is None:
            return compat.json_response({}, status=400)
        with self._event_lock(*self._message_lock_keys(event, lock_by)):
            getattr(self._webhook_model('connect.message'), method)(event)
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
        # Also covers two messages of a new sender: both would create a contact.
        return self._handle_messages('_infobip_receive', 'from')

    @route('/infobip/webhook/whatsapp', methods=['POST'], type='http',
           auth='public', csrf=False, readonly=False)
    def whatsapp(self, **kw):
        return self._handle_messages('_infobip_receive_whatsapp', 'from')

    @route('/infobip/webhook/message_status', methods=['POST'], type='http',
           auth='public', csrf=False, readonly=False)
    def message_status(self, **kw):
        return self._handle_messages(
            '_infobip_process_delivery_report', 'messageId')
