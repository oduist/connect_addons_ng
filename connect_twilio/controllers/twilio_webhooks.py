# -*- coding: utf-8 -*-
import json
import logging

from odoo.http import request, Controller, route
from twilio.request_validator import RequestValidator

logger = logging.getLogger(__name__)


class ConnectTwilioController(Controller):

    @staticmethod
    def check_signature():
        if not request.env['connect.settings'].sudo().get_param('twilio_verify_requests'):
            return True
        token = request.env['connect.settings'].sudo().get_param('auth_token')
        if not token:
            return False
        validator = RequestValidator(token)
        url = request.httprequest.url.replace('http:', 'https:')
        signature = request.httprequest.headers.get('X-Twilio-Signature', '')
        # Twilio signs the request URL -- query string included -- plus the
        # POST body parameters. Odoo merges the query string into the route
        # kwargs, so validating with those counts every query parameter
        # twice and no URL carrying one can ever validate: the
        # ?done_callflows= marker on the <Dial> action URL made every
        # rejected call answer "Invalid Twilio request!".
        params = (
            request.httprequest.form.to_dict()
            if request.httprequest.method == 'POST'
            else {}
        )
        request_valid = validator.validate(url, params, signature)
        if not request_valid:
            if request.httprequest.url.startswith('http:'):
                logger.error('Twilio requires HTTPS to be setup!')
            else:
                logger.error('Twilio request is not valid!')
        return request_valid

    @staticmethod
    def _wrong_voice_account():
        settings = request.env['connect.settings'].sudo()
        account = request.httprequest.form.get('AccountSid')
        return (settings.get_param('twilio_verify_requests')
                and (not account or account != settings.get_param('account_sid')))

    @route('/twilio/webhook/domain', methods=['POST'], type='http', auth='public', csrf=False)
    def domain_webhook(self, **kw):
        if not self.check_signature():
            return '<Response><Say>Invalid Twilio request!</Say></Response>'
        if self._wrong_voice_account():
            return request.make_response('Invalid account', status=403)
        domain = request.env['connect.twilio.domain'].with_user(request.env.ref("connect.user_connect_webhook"))
        res = domain.route_call(kw)
        return f'{res}'

    @route('/twilio/webhook/callstatus', methods=['POST'], type='http', auth='public', csrf=False)
    def callstatus_webhook(self, **kw):
        if not self.check_signature():
            return False
        data = request.httprequest.form.to_dict()
        settings = request.env['connect.settings'].sudo()
        if settings.get_param('twilio_verify_requests') and (
                not data.get('AccountSid') or data['AccountSid'] != settings.get_param('account_sid')):
            return request.make_response('Forbidden', status=403)
        user = request.env.ref('connect.user_connect_webhook')
        request.env['connect.call'].with_user(user).on_call_status(data)
        return 'OK'

    def _signed_voice_data(self):
        settings = request.env['connect.settings'].sudo()
        data = request.httprequest.form.to_dict()
        if (settings.get_param('twilio_verify_requests') and self.check_signature()
                and data.get('AccountSid') and data['AccountSid'] == settings.get_param('account_sid')
                and data.get('CallSid')):
            return data

    @route('/twilio/webhook/voice_message', methods=['POST'], type='http', auth='public', csrf=False)
    def voice_message_webhook(self, **kw):
        settings = request.env['connect.settings'].sudo()
        http = request.httprequest
        token = settings.get_param('auth_token')
        if not settings.get_param('twilio_verify_requests') or not token or not settings.get_param('twilio_sdk_messages'):
            return request.make_response('Forbidden', status=403)
        if http.mimetype != 'application/json':
            return request.make_response('Expected JSON', status=415)
        if (http.content_length or 0) > 16384:
            return request.make_response('Too large', status=413)
        # Twilio signs the URL including bodySHA256. Validate the original
        # JSON bytes before parsing, never Odoo's merged route parameters.
        hashes = http.args.getlist('bodySHA256')
        if len(hashes) != 1 or len(hashes[0]) != 64:
            return request.make_response('Forbidden', status=403)
        try:
            raw = http.get_data().decode('utf-8')
            signature = http.headers.get('X-Twilio-Signature', '')
            url = http.url.replace('http://', 'https://', 1)
            if not RequestValidator(token).validate(url, raw, signature):
                return request.make_response('Forbidden', status=403)
            data = json.loads(raw)
        except (ValueError, RecursionError):
            return request.make_response('Invalid JSON', status=400)
        if not isinstance(data, dict) or data.get('AccountSid') != settings.get_param('account_sid'):
            return request.make_response('Forbidden', status=403)
        user = request.env.ref('connect.user_connect_webhook')
        if not request.env['connect.channel'].with_user(user).sudo()._twilio_voice_receipt(data):
            return request.make_response('Invalid SDK acknowledgement', status=400)
        return 'OK'

    @route('/twilio/webhook/amd', methods=['POST'], type='http', auth='public', csrf=False)
    def amd_webhook(self, **kw):
        data = self._signed_voice_data()
        if not data:
            return request.make_response('Forbidden', status=403)
        user = request.env.ref('connect.user_connect_webhook')
        if not request.env['connect.channel'].with_user(user).sudo()._twilio_amd(data):
            return request.make_response('Invalid result', status=400)
        return 'OK'

    @route('/twilio/webhook/callflow/<int:flow_id>/manager', methods=['POST'],
           type='http', auth='public', csrf=False)
    def manager_webhook(self, flow_id, **kw):
        data = self._signed_voice_data()
        if not data:
            return request.make_response('Forbidden', status=403)
        user = request.env.ref('connect.user_connect_webhook')
        flow = request.env['connect.twilio.callflow'].with_user(user).sudo().browse(flow_id).exists()
        if not flow:
            return request.not_found()
        return request.make_response(str(flow._manager_result(data)), headers=[('Content-Type', 'text/xml')])

    @route(['/twilio/webhook/conference/<int:room_id>/<string:action>',
            '/twilio/webhook/conference/<int:room_id>/<string:action>/<int:leg_id>'],
           methods=['POST'], type='http', auth='public', csrf=False)
    def conference_webhook(self, room_id, action, leg_id=None, **kw):
        # A conference start/end event and a recording need no CallSid.
        settings = request.env['connect.settings'].sudo()
        data = request.httprequest.form.to_dict()
        if (not settings.get_param('twilio_verify_requests') or not self.check_signature()
                or not data.get('AccountSid') or data['AccountSid'] != settings.get_param('account_sid')):
            return request.make_response('Forbidden', status=403)
        room = request.env['connect.twilio.conference'].with_user(
            request.env.ref('connect.user_connect_webhook')).sudo().browse(room_id).exists()
        if not room or room.account_sid != data['AccountSid']:
            return request.not_found()
        if action == 'event' and not leg_id:
            accepted = room._event(data)
        elif action == 'leg' and leg_id:
            leg = room.leg_ids.filtered(lambda line: line.id == leg_id)
            accepted = leg and room._leg_status(leg, data)
        elif action == 'recording' and not leg_id:
            accepted = room._recording_event(data)
        else:
            return request.not_found()
        if not accepted:
            return request.make_response('Rejected', status=403)
        return 'OK'

    @route('/twilio/webhook/number', methods=['POST'], type='http', auth='public', csrf=False)
    def number_webhook(self, **kw):
        if not self.check_signature():
            return '<Response><Say>Invalid Twilio request!</Say></Response>'
        settings = request.env['connect.settings'].sudo()
        data = request.httprequest.form.to_dict()
        if settings.get_param('twilio_verify_requests') and (
                not data.get('AccountSid') or data['AccountSid'] != settings.get_param('account_sid')):
            return request.make_response('Forbidden', status=403)
        res = request.env['connect.twilio.number'].with_user(
            request.env.ref("connect.user_connect_webhook")).route_call(data)
        return f'{res}'

    @route('/twilio/webhook/outgoing_callerid', methods=['POST'], type='http', auth='public', csrf=False)
    def outgoing_callerid_webhook(self, **kw):
        if not self.check_signature():
            return False
        env = request.env
        outgoing_callerid = env['connect.twilio.outgoing_callerid'].with_user(env.ref("connect.user_connect_webhook"))
        res = outgoing_callerid.update_status(kw)
        return f'{res}'

    @route('/twilio/webhook/callflow/<int:flow_id>/gather', methods=['POST'], type='http', auth='public', csrf=False)
    def gather_webhook(self, flow_id, **kw):
        if not self.check_signature():
            return '<Response><Say>Invalid Twilio request!</Say></Response>'
        callflow = request.env['connect.twilio.callflow'].with_user(request.env.ref("connect.user_connect_webhook"))
        res = callflow.gather_action(flow_id, kw)
        return f'{res}'

    @route('/twilio/webhook/vm_recordingstatus', methods=['POST'], type='http', auth='public', csrf=False)
    def vm_recording_status_webhook(self, **kw):
        if not self.check_signature():
            return '<Response><Say>Invalid Twilio request!</Say></Response>'
        call = request.env['connect.call'].with_user(request.env.ref("connect.user_connect_webhook"))
        res = call.on_vm_recording_status(kw)
        return f'{res}'

    # Old model names may still arrive from in-flight calls or stale voice
    # URLs cached on the Twilio side after the provider-separation rename.
    LEGACY_CALL_ACTION_MODELS = {
        'connect.callflow': 'connect.twilio.callflow',
    }

    @route('/twilio/webhook/<string:model_name>/call_action/<int:record_id>', methods=['POST'], type='http', auth='public', csrf=False)
    def call_action_edit_webhook(self, model_name, record_id, **kw):
        if not self.check_signature():
            return '<Response><Say>Invalid Twilio request!</Say></Response>'
        model_name = self.LEGACY_CALL_ACTION_MODELS.get(model_name, model_name)
        if model_name not in ('connect.twilio.callflow', 'connect.user'):
            return '<Response><Hangup/></Response>'
        model = request.env[model_name].with_user(request.env.ref("connect.user_connect_webhook"))
        res = model.on_call_action(record_id, kw)
        return f'{res}'

    @route('/twilio/webhook/recordingstatus', methods=['POST'], type='http', auth='public', csrf=False)
    def recording_status_webhook(self, **kw):
        if not self.check_signature():
            return False
        recording = request.env['connect.recording'].with_user(request.env.ref("connect.user_connect_webhook"))
        res = recording.on_recording_status(kw)
        return f'{res}'

    @route('/twilio/webhook/callaction', methods=['POST'], type='http', auth='public', csrf=False)
    def call_action_webhook(self, **kw):
        if not self.check_signature():
            return '<Response><Say>Invalid Twilio request!</Say></Response>'
        call = request.env['connect.call'].with_user(request.env.ref("connect.user_connect_webhook"))
        res = call.on_call_action(kw)
        return f'{res}'

    @route('/twilio/webhook/twiml/<int:twiml_id>', methods=['POST'], type='http', auth='public', csrf=False)
    def twiml_webhook(self, twiml_id, **kw):
        if not self.check_signature():
            return '<Response><Say>Invalid Twilio request!</Say></Response>'
        if self._wrong_voice_account():
            return request.make_response('Invalid account', status=403)
        twiml = request.env['connect.twilio.twiml'].with_user(request.env.ref("connect.user_connect_webhook"))
        res = twiml.browse(twiml_id).render(kw)
        return f'{res}'

    @route('/twilio/webhook/message', methods=['POST'], type='http', auth='public', csrf=False)
    def message_webhook(self, **kw):
        if not self.check_signature():
            return '<Response><Say>Invalid Twilio request!</Say></Response>'
        message = request.env['connect.message'].with_user(request.env.ref("connect.user_connect_webhook"))
        res = message._receive_twilio(
            request.httprequest.form.to_dict(),
            verified=request.env['connect.settings'].sudo().get_param('twilio_verify_requests'))
        return f'{res}'

    @route('/twilio/webhook/message_status', methods=['POST'], type='http', auth='public', csrf=False)
    def message_status_webhook(self, **kw):
        if not self.check_signature():
            return False
        request.env['connect.twilio.message.event'].sudo()._ingest(kw)
        return 'OK'

    @route(['/twilio/webhook/queue/<int:queue_id>/<string:action>',
            '/twilio/webhook/queue/<int:queue_id>/<string:action>/<int:entry_id>'],
           methods=['POST'], type='http', auth='public', csrf=False)
    def queue_webhook(self, queue_id, action, entry_id=None, **kw):
        env = request.env
        # This route can originate paid calls. Do not accept unsigned traffic.
        data = self._signed_voice_data()
        if not data:
            return request.make_response('Forbidden', status=403)
        queue = env['connect.twilio.queue'].with_user(
            env.ref('connect.user_connect_webhook')).sudo().browse(queue_id).exists()
        if not queue:
            return request.not_found()
        if not queue._queue_matches(data):
            return request.make_response('Forbidden', status=403)
        if action == 'render_wait_app' and not entry_id:
            result = queue._wait(data)
        elif action == 'on_action' and not entry_id:
            result = queue._finish(data)
        elif entry_id and action in ('answer', 'leg_status'):
            leg = queue.env['connect.channel'].browse(entry_id).exists()
            entry = leg.twilio_queue_entry_id
            if not entry or entry.queue_id != queue:
                return request.not_found()
            if action == 'leg_status':
                entry._leg_status(leg, data)
                return 'OK'
            result = entry._answer(data, leg)
        elif entry_id and action in ('bridge', 'digit', 'redirect'):
            entry = queue.env['connect.twilio.queue.entry'].browse(entry_id).exists()
            if not entry or entry.queue_id != queue:
                return request.not_found()
            if action == 'digit':
                result = entry._digit(data)
            elif action == 'redirect':
                result = entry._redirect(data)
            else:
                result = entry._bridge(data)
        else:
            return request.not_found()
        return request.make_response(str(result), headers=[('Content-Type', 'text/xml')])
