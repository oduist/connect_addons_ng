# -*- coding: utf-8 -*
import hashlib
import hmac
import json
import logging
import time

from psycopg2.extensions import TransactionRollbackError
from werkzeug.exceptions import BadRequest, Forbidden, RequestEntityTooLarge, Unauthorized

from odoo import fields, http
from odoo.exceptions import AccessError, ValidationError

from ..api.client import MAX_BYTES
from ..api.history import storable
from ..models.call import is_withheld_caller

logger = logging.getLogger(__name__)

# Reject post-call deliveries whose signed timestamp is older than this (anti-replay).
POST_CALL_MAX_SKEW_SECS = 30 * 60


class ConnectElevenlabsController(http.Controller):

    @staticmethod
    def check_tool_token():
        token = http.request.httprequest.headers.get('x-elevenlabs-agent-token')
        if not token:
            return False
        settings = http.request.env['connect.settings'].sudo()
        if not settings.get_param('elevenlabs_enabled'):
            return False
        current = settings.get_param('elevenlabs_agent_token')
        until = settings.get_param('elevenlabs_previous_until')
        previous = until and until > fields.Datetime.now() and settings.get_param('elevenlabs_previous_token')
        return any(hmac.compare_digest(token.encode(), key.encode()) for key in (current, previous) if key)

    @staticmethod
    def _tool_payload():
        if not ConnectElevenlabsController.check_tool_token():
            raise Unauthorized()
        try:
            data = json.loads(http.request.httprequest.get_data())
        except (ValueError, RecursionError) as exc:
            raise BadRequest('Expected a JSON object.') from exc
        if not isinstance(data, dict):
            raise BadRequest('Expected a JSON object.')
        return storable(data)

    @staticmethod
    def _tool_id(value):
        key = str(value)
        if key.isascii() and key.isdigit() and len(key) <= 10 and 0 < int(key) <= 2147483647:
            return int(key)
        return False

    def _verify_post_call_signature(self, raw_body):
        """Verify EL's ElevenLabs-Signature HMAC over the post-call body.

        Header format: ``t=<unix_ts>,v0=<hex_hmac_sha256>`` where the signed
        message is ``"<t>.<raw_body>"`` and the key is the webhook secret we
        stored when creating the webhook entity.
        """
        if not http.request.env['connect.settings'].sudo().get_param('elevenlabs_enabled'):
            return False
        secret = http.request.env['connect.settings'].sudo().get_param(
            'elevenlabs_post_call_webhook_secret')
        if not secret:
            logger.warning('Post call: configure an ElevenLabs post-call webhook secret')
            return False
        sig = http.request.httprequest.headers.get('ElevenLabs-Signature') or ''
        parts = dict(p.strip().split('=', 1) for p in sig.split(',') if '=' in p)
        ts, v0 = parts.get('t'), parts.get('v0')
        if not ts or not v0:
            logger.warning('Post call: missing ElevenLabs-Signature header')
            return False
        try:
            if abs(time.time() - int(ts)) > POST_CALL_MAX_SKEW_SECS:
                logger.warning('Post call: signature timestamp out of tolerance')
                return False
        except ValueError:
            return False
        expected = hmac.new(
            secret.encode(), ts.encode() + b'.' + raw_body, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected.encode(), v0.encode()):
            logger.warning('Post call: HMAC signature mismatch')
            return False
        return True

    @http.route('/connect_elevenlabs/create_partner', methods=['POST'], type='http',
                auth='public', csrf=False)
    def create_partner(self):
        logger.info('Incoming request: /connect_elevenlabs/create_partner')
        data = self._tool_payload()
        call = http.request.env['connect.call'].sudo()._elevenlabs_tool_call(data)
        name = data.get('name')
        if not call or call.partner or not isinstance(name, str) or not name.strip():
            raise BadRequest('An unassigned agent call and a contact name are required.')
        phone = call.called if call.direction == 'outgoing' else call.caller
        if is_withheld_caller(phone):
            # All hidden callers share this label. Saved as a phone, it would
            # identify every later one as this contact.
            phone = False
        partner = http.request.env['res.partner'].sudo().with_company(call.elevenlabs_agent.company_id).with_context(
            connect_call_id=call.id).create({
                'company_id': call.elevenlabs_agent.company_id.id,
                'name': name.strip(),
                'phone': phone,
            })
        # Now assign partner to the call.
        call.partner = partner.id
        return http.request.make_json_response({
            'partner_id': partner.id,
            'message': 'Partner created'
        })

    @http.route('/connect_elevenlabs/conversation_initiation', methods=['POST'],
                type='http', auth='public', csrf=False)
    def conversation_initiation_webhook(self):
        """EL fetches per-call context before opening the conversation.

        Always returns a valid JSON envelope — any internal error becomes an
        empty-vars response so EL doesn't kill the call.
        """
        logger.info('Incoming request: /connect_elevenlabs/conversation_initiation')
        if not self.check_tool_token():
            raise Unauthorized()
        try:
            data = json.loads(http.request.httprequest.get_data(as_text=True) or '{}')
        except ValueError:
            data = {}
        try:
            if not data.get('agent_id'):
                return http.request.make_json_response({
                    'type': 'conversation_initiation_client_data', 'dynamic_variables': {}})
            sip_headers = data.get('sip_headers') or {}
            # A failed query must not abort the transaction that logs the request.
            with http.request.env.cr.savepoint():
                payload = http.request.env['connect.elevenlabs_agent'].sudo().build_initiation_payload(
                    caller=data.get('caller_id') or '',
                    called=data.get('called_number') or '',
                    agent_uid=data.get('agent_id') or '',
                    call_sid=data.get('call_sid') or '',
                    call_ref=sip_headers.get('X-Connect-Call-Ref') or '',
                    parent_sid=sip_headers.get('X-Connect-Channel-Sid') or '',
                )
        except TransactionRollbackError:
            # Odoo replays the request in a fresh transaction.
            raise
        except Exception:
            logger.warning('Conversation initiation context unavailable')
            payload = {"type": "conversation_initiation_client_data",
                       "dynamic_variables": {}}
        return http.request.make_json_response(payload)

    @http.route('/connect_elevenlabs/post_call', methods=['POST'],
                type='http', auth='public', csrf=False)
    def post_call_webhook(self):
        """Store before acknowledging. Let Odoo roll back and return 5xx on database errors."""
        request = http.request
        limit = MAX_BYTES * 4 // 3 + 1024 * 1024
        if (request.httprequest.content_length or 0) > limit:
            raise RequestEntityTooLarge()
        raw = request.httprequest.get_data()
        if len(raw) > limit:
            raise RequestEntityTooLarge()
        if not self._verify_post_call_signature(raw):
            raise Unauthorized()
        try:
            request.env['connect.elevenlabs_event'].sudo()._accept(json.loads(raw))
        except AccessError:
            raise Forbidden() from None
        except (ValueError, RecursionError, ValidationError):
            raise BadRequest() from None
        return request.make_response('', status=200)
