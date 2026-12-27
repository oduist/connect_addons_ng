# -*- coding: utf-8 -*-
import json
import logging
import hmac
from urllib.parse import quote

from odoo.exceptions import ValidationError
from odoo.http import request, Controller, route
from telnyx.lib.webhook_verification import (
    verify_webhook_signature,
    WebhookVerificationError,
)

from ..models.ai_briefing import MESSAGE_EVENTS
from ..models.ai_results import IDENTIFIER
from ..models.queue_agent import SIGNED_DOMAIN
from ..models.utils import dial_outcome, payment_form
from ..models.whatsapp_routing import REJECT as WHATSAPP_REJECT

logger = logging.getLogger(__name__)

MAX_AI_WEBHOOK_BYTES = 64 * 1024


class ConnectTelnyxController(Controller):

    @staticmethod
    def _texml_response(content):
        xml = request.env[
            'connect.settings'].sudo().telnyx_apply_system_voice(content)
        return request.make_response(str(xml or ''), headers=[
            ('Content-Type', 'application/xml; charset=utf-8'),
            ('X-Content-Type-Options', 'nosniff'),
            ('Cache-Control', 'no-store'),
        ])

    @staticmethod
    def signed_body():
        """Return the original bytes captured before Odoo parses the form."""
        return request.httprequest.environ.get('connect_telnyx.raw_body')

    @classmethod
    def check_signature(cls):
        """Validate the Ed25519 signature over the raw request body
        (telnyx-signature-ed25519 / telnyx-timestamp headers)."""
        # A valid signature does not make a payment form a call event.
        req = request.httprequest
        if payment_form(req.args) or payment_form(req.form):
            return False
        settings = request.env['connect.settings'].sudo()
        if not settings.get_param('telnyx_verify_requests'):
            return True
        public_key = settings.get_param('telnyx_public_key')
        if not public_key:
            logger.error('Telnyx public key is not configured!')
            return False
        body = cls.signed_body()
        if body is None:
            logger.error(
                'Raw body was not captured for Telnyx request to %s',
                request.httprequest.path)
            return False
        headers = dict(request.httprequest.headers)
        try:
            verify_webhook_signature(body, headers, public_key)
            return True
        except WebhookVerificationError as error:
            logger.error(
                'Telnyx request to %s is not valid: %s '
                '(content type %s, %s body bytes)',
                request.httprequest.path, error,
                request.httprequest.content_type, len(body))
            return False

    @staticmethod
    def _domain_model(name):
        model = request.env[name].with_user(request.env.ref('connect.user_connect_webhook'))
        # Called only after check_signature. Unsigned compatibility mode must
        # never authorize a personal status change through the SIP domain.
        if request.env['connect.settings'].sudo().get_param('telnyx_verify_requests'):
            return model.with_context(telnyx_signed_domain=SIGNED_DOMAIN)
        return model

    @staticmethod
    def _valid_leg_form(*, recording=False):
        """Check identifiers before MultiDict drops duplicates and durations before ORM writes."""
        form = request.httprequest.form
        keys = ('CallSid', 'RecordingSid', 'RecordingStatus', 'RecordingDuration') if recording else (
            'CallSid', 'ParentCallSid', 'CallStatus', 'CallDuration', 'ConversationId')
        if not form.get('CallSid', '').strip() or any(len(form.getlist(key)) > 1 for key in keys):
            return False
        duration = form.get('RecordingDuration' if recording else 'CallDuration')
        return not duration or (len(duration) <= 10 and duration.isascii()
                                and duration.isdigit() and int(duration) < 2 ** 31)

    @route('/telnyx/webhook/domain', methods=['POST'], type='http', auth='public', csrf=False, readonly=False)
    def domain_webhook(self, **kw):
        if not self.check_signature():
            return self._texml_response(
                '<Response><Say>Invalid Telnyx request!</Say></Response>')
        if not self._valid_leg_form():
            return self._texml_response('<Response><Hangup/></Response>')
        domain = self._domain_model('connect.telnyx.domain')
        res = domain.route_call(request.httprequest.form.to_dict())
        return self._texml_response(res)

    @route('/telnyx/webhook/callstatus', methods=['POST'], type='http', auth='public', csrf=False, readonly=False)
    def callstatus_webhook(self, **kw):
        if not self.check_signature():
            return ''
        if not self._valid_leg_form() or not request.httprequest.form.get('CallStatus', '').strip():
            return ''
        params = request.httprequest.form.to_dict()
        if 'DeepfakeResult' in params or 'DeepfakeError' in params:
            return ''
        # Caption callbacks also carry the current CallStatus. Replaying a
        # fragment here must not create or advance a phone leg.
        if 'Transcript' in params or 'TranscriptionText' in params:
            return ''
        status = params.get('CallStatus')
        if status in MESSAGE_EVENTS or (
                status != 'conversation_ended' and ('MessageHistory' in params or 'Messages' in params)):
            # Telnyx falls back to StatusCallback when the dedicated URL is absent.
            # Every conversation_ended event also carries the dialogue in Messages.
            return ''
        res = self._domain_model('connect.call')._on_telnyx_call_status(params)
        return f'{res}'

    @route('/telnyx/webhook/voice-check', methods=['POST'], type='http', auth='public',
           csrf=False, readonly=False, save_session=False)
    def voice_check_webhook(self, **kw):
        req = request.httprequest
        if (req.mimetype != 'application/x-www-form-urlencoded' or not self.check_signature()
                or not request.env['connect.settings'].sudo().get_param('telnyx_verify_requests')):
            return ''
        if (not req.args and len(req.form) <= 64
                and all(len(req.form.getlist(k)) == 1 for k in req.form)
                and ('DeepfakeResult' in req.form or 'DeepfakeError' in req.form)):
            self._domain_model('connect.channel')._receive_voice_check(req.form)
        return ''

    @route('/telnyx/webhook/number', methods=['POST'], type='http', auth='public', csrf=False, readonly=False)
    def number_webhook(self, **kw):
        if not self.check_signature():
            return self._texml_response(
                '<Response><Say>Invalid Telnyx request!</Say></Response>')
        if not self._valid_leg_form():
            return self._texml_response('<Response><Hangup/></Response>')
        res = self._domain_model('connect.telnyx.number').route_call(request.httprequest.form.to_dict())
        return self._texml_response(res)

    def _whatsapp_event(self, progress):
        req = request.httprequest
        if (req.mimetype != 'application/x-www-form-urlencoded' or req.args or len(req.form) > 64
                or not all(len(req.form.getlist(key)) == 1 for key in req.form)
                or not request.env['connect.settings'].sudo().get_param('telnyx_verify_requests')
                or not self.check_signature()):
            return WHATSAPP_REJECT
        return self._domain_model('connect.telnyx.whatsapp_sender')._byon_event(
            req.form.to_dict(), progress=progress)

    @route('/telnyx/webhook/whatsapp/voice', methods=['POST'], type='http', auth='public',
           csrf=False, readonly=False, save_session=False)
    def whatsapp_voice(self, **kw):
        return self._texml_response(self._whatsapp_event(False))

    @route('/telnyx/webhook/whatsapp/status', methods=['POST'], type='http', auth='public',
           csrf=False, readonly=False, save_session=False)
    def whatsapp_voice_status(self, **kw):
        self._whatsapp_event(True)
        return ''

    @route('/telnyx/webhook/consultation/<int:channel_id>', methods=['POST'],
           type='http', auth='public', csrf=False, readonly=False, save_session=False)
    def consultation_event(self, channel_id, **kw):
        if self.check_signature():
            self._domain_model('connect.channel')._consultation_event(
                channel_id, request.httprequest.form)
        return ''

    @route('/telnyx/webhook/keypad/<int:call_id>/<string:stage>', methods=['POST'],
           type='http', auth='public', csrf=False, readonly=False, save_session=False)
    def keypad_transfer_event(self, call_id, stage, **kw):
        req = request.httprequest
        result = False
        if (stage in ('decision', 'status', 'conference') and 0 < call_id < 2 ** 31
                and req.mimetype == 'application/x-www-form-urlencoded' and not req.args
                and len(req.form) <= 96 and all(len(req.form.getlist(k)) == 1 for k in req.form)
                and self.check_signature()
                and request.env['connect.settings'].sudo().get_param('telnyx_verify_requests')):
            call = self._domain_model('connect.call').sudo().browse(call_id).exists()
            result = call._on_keypad_event(stage, req.form)
        if stage == 'decision':
            return self._texml_response(result or '<Response><Hangup/></Response>')
        return ''

    @route('/telnyx/webhook/transfer/<int:channel_id>', methods=['POST'],
           type='http', auth='public', csrf=False, readonly=False)
    def transfer_result(self, channel_id, **kw):
        if not self.check_signature():
            return self._texml_response('<Response><Hangup/></Response>')
        return self._texml_response(
            request.env['connect.channel']._telnyx_transfer_result(
                channel_id, request.httprequest.form.to_dict()))

    @route('/telnyx/webhook/flow/<string:step>', methods=['POST'], type='http',
           auth='public', csrf=False, readonly=False, save_session=False)
    def flow_step(self, step, **kw):
        req = request.httprequest
        if req.mimetype != 'application/x-www-form-urlencoded' or not self.check_signature():
            return self._texml_response('<Response><Hangup/></Response>')
        # Inspect the signed MultiDict before the default first-value projection.
        repeated = {name for name, values in req.form.lists() if len(values) != 1}
        if repeated - {'Status', 'Base64Result', 'Base64MessageHistory'}:
            return self._texml_response('<Response><Hangup/></Response>')
        form = req.form.to_dict()
        form.pop('Base64MessageHistory', None)
        if repeated.intersection({'Status', 'Base64Result'}):
            form.pop('Base64Result', None)
        result = self._domain_model('connect.call')._flow_step(step, form)
        return self._texml_response(result)

    @route('/telnyx/webhook/callflow/<int:flow_id>/gather', methods=['POST'], type='http', auth='public', csrf=False, readonly=False)
    def gather_webhook(self, flow_id, **kw):
        if not self.check_signature():
            return self._texml_response(
                '<Response><Say>Invalid Telnyx request!</Say></Response>')
        callflow = self._domain_model('connect.telnyx.callflow')
        req = request.httprequest
        form = req.form.to_dict()
        # Only the menu cursor is part of the generated action URL.
        form.update(attempt=req.args.get('attempt', '1'), silence=req.args.get('silence'))
        res = callflow.gather_action(flow_id, form)
        return self._texml_response(res)

    @route('/telnyx/webhook/callflow/<int:flow_id>/salesperson_action', methods=['POST'],
           type='http', auth='public', csrf=False, readonly=False)
    def salesperson_action_webhook(self, flow_id, **kw):
        if not self.check_signature():
            return self._texml_response('<Response><Hangup/></Response>')
        callflow = self._domain_model('connect.telnyx.callflow')
        return self._texml_response(callflow._on_salesperson_call_action(
            flow_id, request.httprequest.form.to_dict()))

    @route('/telnyx/webhook/vm_recordingstatus', methods=['POST'], type='http', auth='public', csrf=False, readonly=False)
    def vm_recording_status_webhook(self, **kw):
        if not self.check_signature():
            return self._texml_response(
                '<Response><Say>Invalid Telnyx request!</Say></Response>')
        if not self._valid_leg_form(recording=True):
            return ''
        self._domain_model('connect.call').on_telnyx_vm_recording_status(
            request.httprequest.form.to_dict())
        return ''

    @route('/telnyx/webhook/<string:model_name>/call_action/<int:record_id>', methods=['POST'], type='http', auth='public', csrf=False, readonly=False)
    def call_action_edit_webhook(self, model_name, record_id, **kw):
        if (model_name not in ('connect.user', 'connect.telnyx.callflow',
                               'connect.telnyx.queue', 'connect.telnyx.ring_group')
                or not self.check_signature()):
            return self._texml_response('<Response><Hangup/></Response>')
        model = self._domain_model(model_name)
        form = request.httprequest.form.to_dict()
        if model_name == 'connect.telnyx.callflow' and not model.sudo().browse(record_id).exists():
            return self._texml_response('<Response><Hangup/></Response>')
        if model_name in ('connect.telnyx.queue', 'connect.telnyx.ring_group'):
            # Only the routing cursor is in the callback URL. The signed
            # form carries the identities and result of the Dial attempt.
            form['step'] = request.httprequest.args.get('step')
        # connect.user is a shared ledger model, so its Telnyx call-action
        # method carries the telnyx_ prefix (connect_twilio owns the
        # unprefixed name).
        if model_name == 'connect.user':
            form['attempt_id'] = request.httprequest.args.get('attempt_id')
            res = model.telnyx_on_call_action(record_id, form)
            parent = self._domain_model('connect.channel')._caption_parent(form)
            if parent and (parent.telnyx_caption_data or {}).get('operator') == record_id:
                res = parent._stop_captions(res, replayable=bool(dial_outcome(form)))
        else:
            res = model.on_call_action(record_id, form)
        return self._texml_response(res)

    @route('/telnyx/webhook/captions/<string:kind>/<string:reference>', methods=['POST'],
           type='http', auth='public', csrf=False, readonly=False)
    def caption_webhook(self, kind, reference, **kw):
        if not self.check_signature() or not request.env['connect.settings'].sudo().get_param(
                'telnyx_verify_requests'):
            return request.make_response('', status=403)
        if len(self.signed_body() or b'') > 32768:
            return request.make_response('', status=413)
        if kind not in ('choice', 'text') or len(reference) != 32:
            return request.make_response('', status=404)
        channels = self._domain_model('connect.channel')
        form = request.httprequest.form
        if any(len(form.getlist(key)) != 1 for key in form):
            return request.make_response('', status=400)
        if kind == 'choice':
            return self._texml_response(channels._caption_choice(reference, form.to_dict()))
        channels._caption_fragment(reference, form.to_dict(), request.httprequest.headers.get('telnyx-timestamp'))
        return ''

    @route('/telnyx/webhook/recordingstatus', methods=['POST'], type='http', auth='public', csrf=False, readonly=False)
    def recording_status_webhook(self, **kw):
        if not self.check_signature():
            return ''
        if not self._valid_leg_form(recording=True):
            return ''
        recording = self._domain_model('connect.recording')
        res = recording._on_telnyx_recording_status(request.httprequest.form.to_dict())
        return f'{res}'

    @route('/telnyx/webhook/callaction', methods=['POST'], type='http', auth='public', csrf=False, readonly=False)
    def call_action_webhook(self, **kw):
        if not self.check_signature():
            return self._texml_response('<Response><Hangup/></Response>')
        call = request.env['connect.call'].with_user(request.env.ref("connect.user_connect_webhook"))
        res = call.telnyx_on_call_action(request.httprequest.form.to_dict())
        return self._texml_response(res)

    @route('/telnyx/webhook/texml/<int:texml_id>', methods=['POST'], type='http', auth='public', csrf=False, readonly=False)
    def texml_webhook(self, texml_id, **kw):
        if not self.check_signature():
            return self._texml_response(
                '<Response><Say>Invalid Telnyx request!</Say></Response>')
        texml = self._domain_model('connect.telnyx.texml')
        app = texml.browse(texml_id).exists()
        # The webhook user cannot read the handler behind an application.
        handler = app.sudo()
        if not app or (handler.code_type == 'model_method' and handler.method == 'route_call'
                       and handler.model in ('connect.telnyx.domain', 'connect.telnyx.number')
                       and not self._valid_leg_form()):
            return self._texml_response('<Response><Hangup/></Response>')
        res = app.render(request.httprequest.form.to_dict())
        return self._texml_response(res)

    @route('/telnyx/webhook/number_order', methods=['POST'], type='http',
           auth='public', csrf=False, readonly=False, save_session=False)
    def number_order_webhook(self, **kw):
        if self.check_signature():
            event = self._ai_json_body()
            if event:
                self._domain_model('connect.telnyx.number.order')._on_order_notification(event)
        return ''

    @route('/telnyx/webhook/message', methods=['POST'], type='http', auth='public', csrf=False, readonly=False)
    def message_webhook(self, **kw):
        # Telnyx messaging webhooks are v2 JSON envelopes, not form data.
        if not self.check_signature():
            return 'Invalid Telnyx request!'
        try:
            event = json.loads(request.httprequest.get_data() or b'{}')
        except (ValueError, RecursionError):
            logger.error('Cannot parse Telnyx message webhook body!')
            return ''
        data = event.get('data') if isinstance(event, dict) else None
        if not isinstance(data, dict) or not isinstance(data.get('payload'), dict):
            return ''
        if self._domain_model('connect.telnyx.sms.consent')._receive(data):
            return ''
        message = self._domain_model('connect.message')
        if data.get('event_type') == 'message.received':
            payload = data['payload']
            if (payload.get('direction', 'inbound') != 'inbound'
                    or payload.get('record_type', 'message') != 'message'
                    or (payload.get('type') is not None and not isinstance(payload['type'], str))):
                return ''
            # Use the inbox classifier, but normalize only the private route's copy.
            if message._telnyx_message_type(payload) == 'mms':
                photos = dict(payload, type='MMS')
                if isinstance(photos.get('to'), dict):
                    photos['to'] = [photos['to']]
                if self._domain_model('connect.call')._receive_telnyx_photos(photos):
                    return ''
        res = message._telnyx_receive(event)
        return f'{res}'

    @staticmethod
    def _ai_json_body():
        raw = request.httprequest.get_data() or b'{}'
        if len(raw) > MAX_AI_WEBHOOK_BYTES:
            return None
        try:
            value = json.loads(raw)
        except (TypeError, ValueError, RecursionError):
            return None
        return value if isinstance(value, dict) else None

    def _ai_event_body(self):
        """Validate both v2 envelopes and legacy flat insight events."""
        event = self._ai_json_body()
        if event is None:
            return None
        data = event.get('data', {})
        if not isinstance(data, dict):
            return None
        for part in (event, data, event.get('payload', {}), data.get('payload', {})):
            if not isinstance(part, dict):
                return None
            for key in ('call_control_id', 'telnyx_end_user_target', 'telnyx_conversation_id',
                        'conversation_id', 'assistant_id'):
                if part.get(key) is not None and not isinstance(part[key], str):
                    return None
            for key in ('conversation_id', 'telnyx_conversation_id'):
                if part.get(key) and not IDENTIFIER.fullmatch(part[key]):
                    return None
            for key in ('results', 'insights'):
                if part.get(key) is not None and not isinstance(part[key], list):
                    return None
        return event

    @route('/telnyx/webhook/assistant/<int:assistant_id>/history', methods=['POST'],
           type='http', auth='public', csrf=False, readonly=False)
    def assistant_history_webhook(self, assistant_id, **kw):
        if not self.check_signature() or not request.env['connect.settings'].sudo().get_param(
                'telnyx_verify_requests'):
            return request.make_response('', status=403)
        if len(self.signed_body() or b'') > 3 * MAX_AI_WEBHOOK_BYTES:
            return request.make_response('', status=413)
        self._domain_model('connect.call')._on_telnyx_history(
            assistant_id, request.httprequest.form.to_dict())
        return ''

    @route(
        '/telnyx/webhook/assistant/<int:assistant_id>/variables',
        methods=['POST'], type='http', auth='public', csrf=False, readonly=False,
    )
    def assistant_variables_webhook(self, assistant_id, **kw):
        if not self.check_signature():
            return request.make_json_response(
                {'error': 'invalid_signature'}, status=403)
        event = self._ai_event_body()
        if event is None:
            return request.make_json_response(
                {'error': 'invalid_json'}, status=400)
        assistant = request.env[
            'connect.telnyx.ai_assistant'
        ].with_user(request.env.ref('connect.user_connect_webhook')).browse(
            assistant_id)
        if not assistant.exists():
            return request.make_json_response(
                {'error': 'assistant_not_found'}, status=404)
        payload = (event.get('data') or {}).get('payload') or event.get(
            'payload') or {}
        if payload.get('assistant_id') not in (None, assistant.sid):
            return request.make_json_response(
                {'error': 'assistant_mismatch'}, status=403)
        calls = self._domain_model('connect.call')
        # An old initialization URL can outlive the local call. Keep existing
        # calls on the normal conversation and assistant matching path.
        if not assistant.active and not calls._telnyx_call_for_sid(payload.get('call_control_id')):
            return request.make_json_response({'error': 'assistant_not_found'}, status=404)
        # A text callback can arrive after the profile moved to another assistant.
        channel = payload.get('telnyx_conversation_channel')
        if channel and channel != 'phone_call':
            return request.make_json_response(assistant._messaging_variables())
        if assistant._messaging_profile():
            origin = calls._telnyx_call_for_sid(payload.get('call_control_id'))
            if not assistant._messaging_call_allowed(origin):
                return request.make_json_response(assistant._messaging_variables())
        call = calls._telnyx_link_ai_conversation(dict(payload, assistant_id=assistant.sid))
        if assistant.receptionist_mode == 'employee':
            return request.make_json_response({'dynamic_variables': assistant._employee_variables()})
        shared = assistant.receptionist_mode == 'personal' and assistant.share_for_unanswered_calls
        if shared and not call:
            # A delayed or conflicting webhook must never expose the direct manager.
            variables = assistant._partner_values(request.env['res.partner'])
            variables.update({
                'odoo_initial_greeting': "Sorry, I couldn't identify the call recipient. Please try again.",
                'transfer_targets': [], 'unavailable_transfer_targets': [], 'transfer_available': False,
            })
            return request.make_json_response({'dynamic_variables': variables})
        if not call and calls._telnyx_call_for_sid(payload.get('call_control_id')):
            return request.make_json_response({'error': 'assistant_mismatch'}, status=403)
        company = call._telnyx_route_company()
        phone = call.caller if call.telnyx_ai_fallback_user else payload.get('telnyx_end_user_target')
        partner, match_count, conflict = assistant.sudo()._call_partner_match(phone, call)
        if call and partner and not call.partner:
            call.sudo().partner = partner
        fallback_user = call.telnyx_ai_fallback_user
        if fallback_user:
            transfer_targets, unavailable_targets = [], []
        else:
            transfer_targets, unavailable_targets = assistant.sudo()._transfer_targets(call)
            if assistant.sudo().live_briefing:
                call._offer_telnyx_briefing(transfer_targets, payload.get('call_control_id'))
        variables = assistant._partner_values(
            partner, match_count=match_count, fallback_user=fallback_user)
        variables.update({
            'transfer_targets': transfer_targets,
            'transfer_available': bool(transfer_targets),
            'unavailable_transfer_targets': unavailable_targets,
        })
        if call and assistant.keypad_acceptance and not fallback_user:
            choices = call.sudo()._offer_telnyx_keypad(payload.get('call_control_id'))
            if choices:
                variables.update(odoo_keypad_choices=choices, transfer_available=True)
        result = {
            'dynamic_variables': variables,
            'conversation': {
                'metadata': {
                    'odoo_assistant_id': str(assistant.id),
                    'odoo_partner_id': str(partner.id) if partner else '',
                    'preferred_language': variables.get(
                        'conversation_language', ''),
                }
            },
        }
        if (assistant.memory_enabled and phone and not shared and not company and not conflict
                and not assistant._redaction() and not call._redaction_scope()):
            # Only private conversations carry this marker, even after sharing is turned off.
            result['conversation']['metadata']['odoo_memory_assistant'] = str(assistant.id)
            result['memory'] = {
                'conversation_query': (
                    'metadata->telnyx_end_user_target=eq.{}'
                    '&metadata->odoo_memory_assistant=eq.{}&limit=5'
                    '&order=last_message_at.desc'.format(quote(phone, safe=''), assistant.id)
                )
            }
        return request.make_json_response(result)

    @route(
        '/telnyx/webhook/assistant/<int:assistant_id>/tool/<string:tool_name>',
        methods=['POST'], type='http', auth='public', csrf=False, readonly=False,
    )
    def assistant_tool_webhook(self, assistant_id, tool_name, **kw):
        if not self.check_signature():
            return request.make_json_response({'error': 'invalid_signature'}, status=403)
        assistant = self._domain_model('connect.telnyx.ai_assistant').sudo().browse(assistant_id)
        supplied = request.httprequest.headers.get(
            'X-Odoo-Telnyx-Token', '')
        expected = assistant.tool_token or '' if assistant.exists() else ''
        if not expected or not hmac.compare_digest(supplied.encode(), expected.encode()):
            return request.make_json_response(
                {'error': 'unauthorized'}, status=403)
        call_id = request.httprequest.headers.get('x-telnyx-call-control-id')
        origin = assistant._voice_tool_call(call_id)
        if not origin:
            return request.make_json_response({'error': 'voice_call_required'}, status=403)
        if assistant._redaction() or origin._redaction_scope():
            return request.make_json_response({'error': 'protected_call'}, status=403)
        payload = self._ai_json_body()
        if payload is None:
            return request.make_json_response(
                {'error': 'invalid_json'}, status=400)
        if not assistant._prepare_voice_tool(origin, tool_name, payload):
            return request.make_json_response({'ok': False, 'error': 'caller_mismatch'}, status=400)
        try:
            # A failed tool must not commit partial CRM or activity changes.
            with request.env.cr.savepoint():
                if assistant.receptionist_mode == 'employee':
                    result = assistant._employee_dispatch(tool_name, payload, call_id)
                else:
                    result = assistant._execute_tool(tool_name, payload, call_control_id=call_id)
        except Exception as exc:
            # A voice model may repeat the response verbatim. Keep record labels,
            # remote error bodies and SQL details out of the conversation.
            error = 'invalid_tool_request' if isinstance(exc, ValidationError) else 'tool_unavailable'
            logger.warning('Telnyx AI tool failed for assistant %s (%s)', assistant.id, type(exc).__name__)
            return request.make_json_response({'ok': False, 'error': error}, status=400)
        return request.make_json_response(result)

    @route(
        '/telnyx/webhook/assistant/insights',
        methods=['POST'], type='http', auth='public', csrf=False, readonly=False,
    )
    def assistant_insights_webhook(self, **kw):
        if not self.check_signature():
            return request.make_json_response(
                {'error': 'invalid_signature'}, status=403)
        payload = self._ai_event_body()
        if payload is None:
            return request.make_json_response(
                {'error': 'invalid_json'}, status=400)
        recording = request.env['connect.call'].with_user(
            request.env.ref('connect.user_connect_webhook')
        )._telnyx_apply_ai_insights(payload)
        return request.make_json_response({
            'ok': bool(recording),
            'deferred': not bool(recording),
        })
