# -*- coding: utf-8 -*-
"""Single webhook endpoint for all Bird platform events.

Bird follows the Standard Webhooks specification: every delivery is
wrapped in a ``{"type", "timestamp", "data"}`` envelope and signed with
HMAC-SHA256 over ``"{webhook-id}.{webhook-timestamp}.{raw body}"``
(headers ``webhook-id`` / ``webhook-timestamp`` / ``webhook-signature``
with ``v1,<base64>`` values; the key is the base64 payload of the
``whsec_...`` secret issued once when the endpoint is registered).

Like the other providers, event processing dispatches under the core
webhook user (``connect.user_connect_webhook``). Handlers are idempotent
and the endpoint answers 200 even on processing errors: Bird retries
failed deliveries, and replaying a poison-pill payload would only spam
the log. Signature failures answer 401 so Bird keeps retrying while a
secret misconfiguration is being fixed.
"""
import base64
import hashlib
import hmac
import json
import logging
import time
from contextlib import contextmanager

from psycopg2.extensions import TransactionRollbackError

from odoo import http
from odoo.http import Response, request

logger = logging.getLogger(__name__)


class BirdWebhooksController(http.Controller):

    @staticmethod
    def _verify_signature(raw):
        settings = request.env['connect.settings'].sudo()
        if not settings.get_param('bird_verify_requests'):
            return True
        secret = settings.get_param('bird_webhook_signing_key') or ''
        headers = request.httprequest.headers
        webhook_id = headers.get('webhook-id', '')
        timestamp = headers.get('webhook-timestamp', '')
        signature_header = headers.get('webhook-signature', '')
        if not (secret and webhook_id and timestamp and timestamp.isdecimal()
                and signature_header):
            logger.error('Bird webhook without signature headers or secret.')
            return False
        tolerance = int(settings.get_param('bird_signature_tolerance') or 300)
        if abs(time.time() - int(timestamp)) > tolerance:
            logger.error('Bird webhook timestamp outside tolerance.')
            return False
        try:
            key = base64.b64decode(
                secret.split('_', 1)[1] if secret.startswith('whsec_')
                else secret)
        except Exception:
            key = b''
        if not key:
            # An empty HMAC key would let anyone sign a request.
            logger.error('Bird webhook signing secret is malformed.')
            return False
        signed = '{}.{}.'.format(webhook_id, timestamp).encode() + raw
        expected = base64.b64encode(
            hmac.new(key, signed, hashlib.sha256).digest())
        # The header may carry several space-separated versioned
        # signatures (e.g. during secret rotation).
        for candidate in signature_header.split(' '):
            version, _, value = candidate.partition(',')
            if version == 'v1' and value \
                    and hmac.compare_digest(expected, value.encode()):
                return True
        logger.error('Bird webhook signature mismatch.')
        return False

    @staticmethod
    @contextmanager
    def _event_lock(key):
        """Handle the events of one call or message one at a time.

        Two events of a new call can arrive together, and each would log its
        own call. Nothing is written yet, so commit after waiting: the new
        snapshot sees what the previous event stored. The session lock is
        released only after our own changes are visible.
        """
        if not key:
            yield
            return
        cr = request.env.cr
        params = ('connect_bird.webhook', str(key))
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
    def _dispatch_event(env, event_type, data):
        product = event_type.split('.')[0]
        action = event_type.split('.')[-1]
        if product in ('sms', 'whatsapp'):
            if action in ('received', 'inbound'):
                env['connect.message']._receive_bird(data, event_type)
            else:
                env['connect.message']._update_bird_status(data, event_type)
        elif event_type in ('voice_call.initiated', 'voice_call.answered',
                            'voice_call.ended'):
            # Other voice events carry the call id instead of a leg id.
            env['connect.call']._on_bird_call_event(data, event_type)
        else:
            logger.info('Unhandled Bird webhook event: %s', event_type)

    @http.route('/bird/webhook', type='http', auth='public',
                methods=['POST'], csrf=False, readonly=False)
    def bird_webhook(self, **kw):
        raw = request.httprequest.get_data()
        if not self._verify_signature(raw):
            return Response('invalid signature', status=401)
        try:
            envelope = json.loads(raw)
        except ValueError:
            return Response('bad json', status=400)
        if not isinstance(envelope, dict):
            return Response('bad payload', status=400)
        event_type = str(envelope.get('type') or '')
        data = envelope.get('data') or {}
        if not isinstance(data, dict):
            return Response('bad payload', status=400)
        webhook_user = request.env.ref('connect.user_connect_webhook')
        env = request.env(user=webhook_user.id)
        # The legs of one call share a session and update the same record.
        key = (data.get('session_id') or data.get('call_id') or data.get('sms_id')
               or data.get('whatsapp_id') or data.get('message_id')
               or data.get('id'))
        if event_type in ('sms.received', 'whatsapp.received'):
            # Two first messages of a new sender must not create two contacts.
            key = env['connect.message']._bird_address(data.get('from')) or key
        with self._event_lock(key):
            try:
                # A failed event must not leave half of its changes behind.
                with env.cr.savepoint():
                    self._dispatch_event(env, event_type, data)
            except TransactionRollbackError:
                # Odoo replays the request in a fresh transaction.
                raise
            except Exception:
                logger.exception('Error processing Bird webhook event %s:',
                                 event_type)
        return Response(
            json.dumps({'ok': True}), status=200,
            content_type='application/json')
