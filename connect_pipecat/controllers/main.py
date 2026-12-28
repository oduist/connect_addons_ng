import json
import re
import secrets

from odoo import http
from odoo.http import Response, request
from odoo.tools import plaintext2html


class PipecatController(http.Controller):

    @staticmethod
    def _json(payload, status=200, headers=None):
        return Response(
            json.dumps(payload, default=str), status=status,
            content_type='application/json', headers=headers,
        )

    @classmethod
    def _unauthorized(cls):
        return cls._json(
            {'error': 'unauthorized'}, status=401,
            headers=[('WWW-Authenticate', 'Bearer')],
        )

    @staticmethod
    def _check_token():
        expected = request.env['connect.settings'].sudo().get_param(
            'pipecat_service_token',
        ) or ''
        auth = request.httprequest.headers.get('Authorization', '')
        if not expected or not auth.lower().startswith('bearer '):
            return False
        return secrets.compare_digest(auth[7:].strip().encode(), expected.encode())

    @staticmethod
    def _payload():
        raw = request.httprequest.get_data(as_text=True) or ''
        payload = json.loads(raw) if raw else {}
        if not isinstance(payload, dict):
            raise ValueError('Expected an object')
        uuid = payload.get('call_uuid')
        if uuid is not None and (not isinstance(uuid, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', uuid)):
            raise ValueError('Invalid call UUID')
        return payload

    @staticmethod
    def _command_ok(result):
        return isinstance(result, str) and result.strip().startswith('+OK')

    @staticmethod
    def _webhook_env(model):
        return request.env[model].with_user(
            request.env.ref('connect.user_connect_webhook').id,
        )

    @http.route(
        '/pipecat/agent/<int:agent_id>', type='http', auth='none',
        methods=['GET'], csrf=False,
    )
    def agent(self, agent_id, **_kwargs):
        if not self._check_token():
            return self._unauthorized()
        agent = self._webhook_env('connect.pipecat.agent').browse(agent_id).exists()
        if not agent or not agent.active:
            return self._json({'error': 'not_found'}, status=404)
        settings = request.env['connect.settings'].sudo()
        # The password fields keep spaces around a pasted key. The provider
        # clients reject such a header, and their error text contains the key.
        api_keys = {
            provider: (settings.get_param(provider + '_api_key') or '').strip()
            for provider in ('openai', 'deepgram', 'elevenlabs', 'anthropic')
        }
        return self._json({
            'id': agent.id,
            'name': agent.name,
            'system_prompt': agent.system_prompt,
            'greeting': agent.greeting or '',
            'language': agent.language,
            'stt': {
                'provider': agent.stt_provider,
                'model': agent.stt_model,
                'api_key': api_keys.get(agent.stt_provider, ''),
            },
            'llm': {
                'provider': agent.llm_provider,
                'model': agent.llm_model,
                'api_key': api_keys.get(agent.llm_provider, ''),
            },
            'tts': {
                'provider': agent.tts_provider,
                'model': agent.tts_model,
                'voice': agent.tts_voice,
                'api_key': api_keys.get(agent.tts_provider, ''),
            },
            'transfer': {
                'enabled': bool(agent.transfer_exten),
                'prompt': agent.transfer_prompt or '',
            },
            'max_duration': agent.max_duration,
        })

    @http.route(
        '/pipecat/call-result', type='http', auth='none', methods=['POST'],
        csrf=False, readonly=False,
    )
    def call_result(self, **_kwargs):
        if not self._check_token():
            return self._unauthorized()
        try:
            payload = self._payload()
        except ValueError:
            return self._json({'error': 'bad_json'}, status=400)
        call_uuid = payload.get('call_uuid')
        if not call_uuid:
            return self._json({'error': 'call_uuid_required'}, status=400)
        channel = self._webhook_env('connect.channel').search(
            [('sid', '=', call_uuid)], limit=1,
        )
        if not channel or not channel.call:
            return self._json({'error': 'call_not_found'}, status=404)
        summary = payload.get('summary') or ''
        transcript = payload.get('transcript') or ''
        if not isinstance(summary, str) or not isinstance(transcript, str):
            return self._json({'error': 'invalid_result'}, status=400)
        analysis = {key: value for key, value in (
            # The summary is an HTML field, which would join all lines.
            ('summary', summary and plaintext2html(summary)),
            ('transcript', transcript),
        ) if value}
        recording = self._webhook_env('connect.recording').search([
            ('source', '=', 'freeswitch'),
            ('call_sid', '=', call_uuid),
            ('sid', '=', call_uuid + '__pipecat'),
        ], limit=1)
        recording_id = recording.id
        if analysis:
            if recording:
                recording.with_context(tracking_disable=True).write(dict(
                    analysis, transcription_pending=False, transcription_error=False,
                ))
            if not recording or recording.call != channel.call:
                channel.call.write(analysis)
            if (summary and recording.call and transcript
                    and recording.call.transcript == transcript):
                # The webhook user cannot delete recordings. The retention
                # setting decides whether the processed audio is kept. A later
                # segment can own the call's transcript; then this recording
                # holds the only copy of the agent conversation.
                recording.sudo()._delete_after_successful_transcription()
        return self._json({
            'ok': True,
            'call_id': channel.call.id if channel.call else False,
            'recording_id': recording_id,
        })

    @http.route(
        '/pipecat/hangup', type='http', auth='none', methods=['POST'],
        csrf=False, readonly=False,
    )
    def hangup(self, **_kwargs):
        if not self._check_token():
            return self._unauthorized()
        try:
            call_uuid = self._payload().get('call_uuid')
        except ValueError:
            return self._json({'error': 'bad_json'}, status=400)
        if not call_uuid:
            return self._json({'error': 'call_uuid_required'}, status=400)
        result = request.env['connect.settings'].sudo()._freeswitch_api(
            'uuid_kill', call_uuid,
        )
        return self._json({'ok': self._command_ok(result)})

    @http.route(
        '/pipecat/transfer', type='http', auth='none', methods=['POST'],
        csrf=False, readonly=False,
    )
    def transfer(self, **_kwargs):
        if not self._check_token():
            return self._unauthorized()
        try:
            payload = self._payload()
        except ValueError:
            return self._json({'error': 'bad_json'}, status=400)
        call_uuid = payload.get('call_uuid')
        agent_id = payload.get('agent_id')
        if not call_uuid or not agent_id:
            return self._json({'error': 'call_uuid_and_agent_id_required'}, status=400)
        try:
            agent_id = int(agent_id)
        except (TypeError, ValueError):
            return self._json({'error': 'invalid_agent_id'}, status=400)
        if not 0 < agent_id <= 2147483647:
            return self._json({'error': 'invalid_agent_id'}, status=400)
        agent = self._webhook_env('connect.pipecat.agent').browse(
            agent_id,
        ).exists()
        if not agent or not agent.active or not agent.transfer_exten:
            return self._json({'error': 'transfer_not_configured'}, status=409)
        settings = request.env['connect.settings'].sudo()
        stopped = settings._freeswitch_api('uuid_audio_fork', '{} stop pipecat'.format(call_uuid))
        if not self._command_ok(stopped):
            return self._json({'ok': False, 'error': 'fork_stop_failed'})
        recording_url = settings._get_recording_webhook_url()
        if recording_url:
            # record_session survives a transfer and would record the human
            # conversation too. Stopping uploads the file, so do not wait for
            # it. A call without an agent recording only logs an error.
            settings._freeswitch_api('bgapi', 'uuid_record {} stop {}/{}__pipecat.wav'.format(
                call_uuid, recording_url.rstrip('/'), call_uuid))
        result = settings._freeswitch_api(
            'uuid_transfer', '{} {}'.format(call_uuid, agent.transfer_exten.number),
        )
        return self._json({'ok': self._command_ok(result)})
