# -*- coding: utf-8 -*-
import logging
from contextlib import contextmanager

from odoo.http import request, Controller, route
from voiceml.webhooks import RequestValidator

from ..models.settings import WEBHOOK_LOCK

logger = logging.getLogger(__name__)

INVALID = '<Response><Say>Invalid VoiceTel request!</Say></Response>'


def _webhook_env(model):
    return request.env[model].with_user(
        request.env.ref("connect.user_connect_webhook"))


def _call_key(params):
    """The events of a dialed leg belong to the call of its parent."""
    return params.get('ParentCallSid') or params.get('CallSid')


@contextmanager
def _event_lock(key):
    """Handle the events of one call, recording or message one at a time.

    Two events of a new call can arrive together, and each would log its own
    call. Nothing is written yet, so commit after waiting: the new snapshot
    sees what the previous event stored. The session lock is released only
    after our own changes are visible.
    """
    if not key:
        yield
        return
    cr = request.env.cr
    params = (WEBHOOK_LOCK, str(key))
    cr.execute('SELECT pg_advisory_lock(hashtext(%s), hashtext(%s))', params)
    try:
        cr.commit()
        request.env.invalidate_all()
        yield
        cr.commit()
    except BaseException:
        # A failed transaction refuses even the unlock.
        cr.rollback()
        raise
    finally:
        cr.execute('SELECT pg_advisory_unlock(hashtext(%s), hashtext(%s))', params)


class ConnectVoiceTelController(Controller):
    """VoiceML webhooks.

    VoiceML signs every callback and every VoiceML fetch with
    X-Twilio-Signature keyed with the account api_key, over the URL as
    transmitted plus the POST form (ADR-129 decision 8).
    """

    @staticmethod
    def check_signature():
        settings = request.env['connect.settings'].sudo()
        if not settings.get_param('voicetel_verify_requests'):
            return True
        validator = RequestValidator(settings.get_param('voicetel_api_key') or '')
        http = request.httprequest
        # Behind the HTTPS proxy Odoo can see HTTP. Keep the query exactly as
        # transmitted, because the signature covers it byte for byte.
        url = 'https://' + http.url.split('://', 1)[1].split('?', 1)[0]
        if http.query_string:
            url += '?' + http.query_string.decode('latin1')
        signature = http.headers.get('X-Twilio-Signature', '')
        # The signature covers the request URL -- query string included --
        # plus the POST body parameters. Odoo merges the query string into the
        # route kwargs, so validating with those would count every query
        # parameter twice.
        # The form keeps repeated keys, which are signed as well.
        request_valid = validator.validate(url, http.form, signature)
        if not request_valid:
            if http.url.startswith('http:'):
                logger.error('VoiceML requires HTTPS to be setup!')
            else:
                logger.error('VoiceML request is not valid!')
        return request_valid

    @staticmethod
    def _reject():
        """Refuse a callback nobody listens to."""
        return request.make_response(INVALID, status=403)

    @route('/voicetel/webhook/domain', methods=['POST'], type='http', auth='public', csrf=False)
    def domain_webhook(self, **kw):
        if not self.check_signature():
            return INVALID
        with _event_lock(_call_key(kw)):
            res = _webhook_env('connect.voicetel.domain').route_call(kw)
        return f'{res}'

    @route('/voicetel/webhook/callstatus', methods=['POST'], type='http', auth='public', csrf=False)
    def callstatus_webhook(self, **kw):
        if not self.check_signature():
            return self._reject()
        with _event_lock(_call_key(kw)):
            res = _webhook_env('connect.call').on_voicetel_call_status(kw)
        return f'{res}'

    @route('/voicetel/webhook/number', methods=['POST'], type='http', auth='public', csrf=False)
    def number_webhook(self, **kw):
        if not self.check_signature():
            return INVALID
        with _event_lock(_call_key(kw)):
            res = _webhook_env('connect.voicetel.number').route_call(kw)
        return f'{res}'

    @route('/voicetel/webhook/outgoing_callerid', methods=['POST'], type='http', auth='public', csrf=False)
    def outgoing_callerid_webhook(self, **kw):
        if not self.check_signature():
            return self._reject()
        res = _webhook_env('connect.voicetel.outgoing_callerid').update_status(kw)
        return f'{res}'

    @route('/voicetel/webhook/callflow/<int:flow_id>/gather', methods=['POST'], type='http', auth='public', csrf=False)
    def gather_webhook(self, flow_id, **kw):
        if not self.check_signature():
            return INVALID
        with _event_lock(_call_key(kw)):
            res = _webhook_env('connect.voicetel.callflow').gather_action(flow_id, kw)
        return f'{res}'

    @route('/voicetel/webhook/vm_recordingstatus', methods=['POST'], type='http', auth='public', csrf=False)
    def vm_recording_status_webhook(self, **kw):
        if not self.check_signature():
            return self._reject()
        with _event_lock(_call_key(kw)):
            res = _webhook_env('connect.call').on_voicetel_vm_recording_status(kw)
        return f'{res}'

    @route('/voicetel/webhook/<string:model_name>/call_action/<int:record_id>', methods=['POST'], type='http', auth='public', csrf=False)
    def call_action_edit_webhook(self, model_name, record_id, **kw):
        if not self.check_signature():
            return INVALID
        if model_name not in ('connect.user', 'connect.voicetel.callflow'):
            return INVALID
        with _event_lock(_call_key(kw)):
            res = _webhook_env(model_name).voicetel_on_call_action(record_id, kw)
        return f'{res}'

    @route('/voicetel/webhook/recordingstatus', methods=['POST'], type='http', auth='public', csrf=False)
    def recording_status_webhook(self, **kw):
        if not self.check_signature():
            return self._reject()
        # The audio download can take long, so do not hold back the call.
        with _event_lock(kw.get('RecordingSid')):
            res = _webhook_env('connect.recording').on_voicetel_recording_status(kw)
        return f'{res}'

    @route('/voicetel/webhook/callaction', methods=['POST'], type='http', auth='public', csrf=False)
    def call_action_webhook(self, **kw):
        if not self.check_signature():
            return INVALID
        res = _webhook_env('connect.call').on_voicetel_call_action(kw)
        return f'{res}'

    @route('/voicetel/webhook/voiceml/<int:voiceml_id>', methods=['POST'], type='http', auth='public', csrf=False)
    def voiceml_webhook(self, voiceml_id, **kw):
        if not self.check_signature():
            return INVALID
        with _event_lock(_call_key(kw)):
            res = _webhook_env('connect.voicetel.voiceml').browse(voiceml_id).render(kw)
        return f'{res}'

    @route('/voicetel/webhook/message', methods=['POST'], type='http', auth='public', csrf=False)
    def message_webhook(self, **kw):
        if not self.check_signature():
            return INVALID
        # Two texts from a new sender would create the contact twice.
        key = kw.get('From' if kw.get('SmsStatus') == 'received' else 'MessageSid')
        with _event_lock(key):
            res = _webhook_env('connect.message').voicetel_receive(kw)
        return f'{res}'
