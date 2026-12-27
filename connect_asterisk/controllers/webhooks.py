# -*- coding: utf-8 -*-
"""HTTP controllers for the agent → Odoo direction.

The sidecar agent (oduist/asterisk-agent) POSTs batches of filtered AMI
events, uploads finished recordings and reports heartbeats. Every request
must carry ``Authorization: Bearer <asterisk_agent_token>``.

Unlike the firewall controllers (bare ``sudo()``), event and recording
processing dispatches under the core webhook user
(``connect.user_connect_webhook``): the target models already carry
webhook-group ACLs in core, which bounds the blast radius of a leaked
token. See specs/decisions/026-asterisk-sidecar-agent.md.
"""
import json
import logging
import secrets
import re

from odoo import fields, http
from odoo.http import Response, request
from odoo.addons.connect.compat import binary_value

logger = logging.getLogger(__name__)

# AMI event name → connect.channel handler. Guard conditions that the
# legacy asterisk_plus.event registry expressed as code strings live in
# the handlers themselves (Local/ filter, Newstate Up, VarSet variable).
EVENT_HANDLERS = {
    'Newchannel': '_on_ami_new_channel',
    'NewCallerid': '_on_ami_new_callerid',
    'Newstate': '_on_ami_new_state',
    'NewConnectedLine': '_on_ami_new_connected_line',
    'Hangup': '_on_ami_hangup',
    'OriginateResponse': '_on_ami_originate_response_failure',
    'VarSet': '_on_ami_var_set',
    'Pickup': '_on_ami_pickup',
}


class AsteriskWebhooksController(http.Controller):

    @staticmethod
    def _check_token():
        expected = request.env['connect.settings'].sudo().get_param(
            'asterisk_agent_token'
        ) or ''
        if not expected:
            return False
        auth = request.httprequest.headers.get('Authorization', '')
        if not auth.lower().startswith('bearer '):
            return False
        # Compare bytes: compare_digest() raises on non-ASCII strings.
        return secrets.compare_digest(auth[7:].strip().encode(), expected.encode())

    @staticmethod
    def _json(payload, status=200):
        return Response(
            json.dumps(payload, default=str),
            status=status,
            content_type='application/json',
        )

    @classmethod
    def _unauthorized(cls):
        return Response(
            json.dumps({'error': 'unauthorized'}),
            status=401,
            content_type='application/json',
            headers=[('WWW-Authenticate', 'Bearer')],
        )

    @staticmethod
    def _read_payload():
        raw = request.httprequest.get_data(as_text=True) or ''
        if not raw:
            return {}
        return json.loads(raw)

    @http.route('/asterisk/webhook/events',
                type='http', auth='none', methods=['POST'], csrf=False,
                readonly=False)
    def events(self, **_):
        """Batch of AMI events from the agent: JSON array of event dicts
        with original AMI field names (Event, Uniqueid, Linkedid, ...)."""
        if not self._check_token():
            return self._unauthorized()
        if not request.env['connect.settings'].sudo().get_param('asterisk_enabled'):
            return self._json({'ok': True, 'processed': 0, 'disabled': True})
        try:
            payload = self._read_payload()
        except ValueError:
            return self._json({'error': 'bad_json'}, status=400)
        if isinstance(payload, dict):
            payload = [payload]
        if not isinstance(payload, list):
            return self._json({'error': 'bad_payload'}, status=400)
        webhook_user = request.env.ref('connect.user_connect_webhook')
        Channel = request.env['connect.channel'].with_user(webhook_user.id)
        managed = request.env['connect.settings'].sudo().get_param('asterisk_managed')
        processed = 0
        try:
            with request.env.cr.savepoint():
                for event in payload:
                    if not isinstance(event, dict):
                        continue
                    if managed and event.get('Event') == 'PBXSupervision':
                        request.env['connect.asterisk.supervision'].sudo()._observe(event)
                        processed += 1
                        continue
                    if managed and event.get('Event') == 'PBXAnnouncement':
                        request.env['connect.asterisk.announcement.attempt'].sudo()._observe(event)
                        processed += 1
                        continue
                    if managed and event.get('Event') == 'ContactStatus':
                        request.env['connect.asterisk.health'].sudo()._contact(event)
                        processed += 1
                        continue
                    if managed and event.get('Event') in ('Newexten', 'AsteriskLog'):
                        processed += 1
                        continue
                    handler = EVENT_HANDLERS.get(event.get('Event'))
                    if not handler:
                        continue
                    getattr(Channel, handler)(event)
                    processed += 1
                if managed:
                    # An optional diagnostic failure must not block the durable call queue.
                    try:
                        with request.env.cr.savepoint():
                            request.env['connect.asterisk.trace'].sudo()._ingest(payload)
                    except Exception:
                        logger.exception('Could not retain PBX diagnostics')
        except Exception:
            logger.exception('AMI batch rolled back')
            return self._json({'error': 'processing_failed'}, status=500)
        return self._json({'ok': True, 'processed': processed})

    @http.route('/asterisk/webhook/recording/<string:filename>',
                type='http', auth='none', methods=['PUT', 'POST'], csrf=False,
                readonly=False)
    def recording(self, filename, **_):
        """Receive a recording file from the agent.

        The filename is expected to be <uniqueid>.<ext> where uniqueid is
        the AMI Uniqueid (channel SID in Odoo). The upload may arrive
        before or after the Hangup event — both orders are safe: the
        Hangup handler links orphan recordings, and this handler links
        the channel when it already exists.
        """
        if not self._check_token():
            return self._unauthorized()
        settings = request.env['connect.settings'].sudo()
        if (not settings.get_param('asterisk_enabled')
                or not settings.get_param('asterisk_recordings_enabled')):
            return Response('Recording uploads disabled', status=403)
        uniqueid = filename.rsplit('.', 1)[0] if '.' in filename else filename
        if not uniqueid:
            return Response('No UID', status=400)
        file_data = request.httprequest.get_data()
        if not file_data:
            return Response('No file data', status=400)
        # The agent retries when a slow upload exceeds its timeout. Nothing is
        # written yet: start a new snapshot that sees a finished first attempt,
        # and refuse to run next to one that is still storing the same audio.
        request.env.cr.commit()
        request.env.cr.execute(
            'SELECT pg_try_advisory_xact_lock(hashtext(%s), hashtext(%s))',
            ('connect_asterisk.recording', uniqueid))
        if not request.env.cr.fetchone()[0]:
            return Response('Upload in progress', status=503)
        try:
            # Returning a 500 response still commits the request. Roll back a
            # partial recording so the agent's retry starts from scratch.
            with request.env.cr.savepoint():
                webhook_user = request.env.ref('connect.user_connect_webhook')
                Recording = request.env['connect.recording'].with_user(
                    webhook_user.id)
                existing = Recording.sudo().search(
                    [('call_sid', '=', uniqueid), ('source', '=', 'asterisk')], limit=1)
                if existing:
                    entry = existing._archive_entry()
                    if existing.asterisk_audio_removed or (entry and (entry.archived_at or entry.state == 'expired')):
                        return Response('OK', status=200)
                    if not existing.with_context(bin_size=True).recording_attachment:
                        existing.write({
                            'recording_attachment': binary_value(file_data),
                            'recording_filename': filename,
                            'status': 'completed',
                        })
                        return Response('OK', status=200)
                    logger.info(
                        'Recording for %s already exists (id=%s), skipping.',
                        uniqueid, existing.id)
                    return Response('OK', status=200)
                channel = request.env['connect.channel'].sudo()._asterisk_get(uniqueid)
                vals = {
                    'call_sid': uniqueid,
                    'status': 'completed',
                    'source': 'asterisk',
                    'recording_attachment': binary_value(file_data),
                    'recording_filename': filename,
                }
                if channel:
                    vals.update(channel._asterisk_recording_values())
                elif settings.get_param('asterisk_managed'):
                    vals['asterisk_link_pending'] = True
                recording = Recording.sudo().create(vals)
                request.env['connect.asterisk.archive'].sudo()._enqueue(recording)
                logger.info(
                    'Recording created: id=%s, uid=%s, channel=%s, %d bytes',
                    recording.id, uniqueid,
                    channel.id if channel else 'pending', len(file_data))
        except Exception as e:
            logger.exception('Failed to process recording for %s: %s',
                             uniqueid, e)
            return Response('Processing error', status=500)
        return Response('OK', status=200)

    @http.route('/asterisk/webhook/heartbeat',
                type='http', auth='none', methods=['POST'], csrf=False,
                readonly=False)
    def heartbeat(self, **_):
        if not self._check_token():
            return self._unauthorized()
        try:
            payload = self._read_payload()
        except ValueError:
            return self._json({'error': 'bad_json'}, status=400)
        if not isinstance(payload, dict):
            return self._json({'error': 'bad_payload'}, status=400)
        settings = request.env['connect.settings'].sudo()
        ami_ok = payload.get('ami_connected')
        settings.set_param(
            'asterisk_agent_status',
            'UP — AMI {}'.format('connected' if ami_ok else 'DISCONNECTED'))
        settings.set_param(
            'asterisk_agent_version', payload.get('version') or '')
        settings.set_param('asterisk_last_heartbeat', fields.Datetime.now())
        return self._json({'ok': True})

    def _managed(self):
        if not self._check_token():
            return False
        rec = request.env['connect.settings'].sudo().search([], limit=1)
        return rec if rec.asterisk_enabled and rec.asterisk_managed else False

    @http.route('/asterisk/api/firewall', type='http', auth='none', methods=['POST'],
                csrf=False, readonly=False)
    def firewall(self):
        if not self._managed():
            return self._unauthorized()
        if len(request.httprequest.get_data()) > 128 * 1024:
            return self._json({'error': 'report_too_large'}, status=413)
        try:
            data = self._read_payload()
            firewall = request.env.ref('connect_asterisk.sip_firewall').sudo()
            payload = firewall._sync(data)
        except (ValueError, KeyError, TypeError):
            return self._json({'error': 'invalid_report'}, status=400)
        response = self._json(payload)
        response.headers['Cache-Control'] = 'no-store'
        return response

    @http.route('/asterisk/api/pbx', type='http', auth='none', methods=['GET'], csrf=False)
    def pbx_snapshot(self):
        settings = self._managed()
        if not settings or not settings.asterisk_pbx_revision_id:
            return self._unauthorized()
        version = settings.asterisk_pbx_revision_id
        response = self._json({'digest': version.digest, 'snapshot': version.snapshot})
        response.headers['Cache-Control'] = 'no-store'
        return response

    @http.route('/asterisk/webhook/pbx', type='http', auth='none', methods=['POST'], csrf=False, readonly=False)
    def pbx_status(self):
        settings = self._managed()
        if not settings:
            return self._unauthorized()
        try:
            data = self._read_payload()
            revision = int(data['revision'])
            free_mb = min(int(data['free_mb']), int(data.get('media_free_mb', data['free_mb'])))
            warnings = []
            if free_mb < settings.asterisk_low_space:
                warnings.append(f'Only {free_mb} MiB of free PBX disk space.')
            if int(data['pending']) >= 1000:
                warnings.append('At least 1000 events are pending delivery.')
            if str(data.get('status', '')).startswith(('Rejected', 'Recovery required')):
                warnings.append('Publication failed. Verify the active revision and check the PBX log.')
            details = 'Free space: {} MB\nEvents pending: {}\n\n{}'.format(
                free_mb, int(data['pending']),
                '\n'.join(str(data.get(k) or '')[:16384] for k in ('calls', 'contacts', 'registrations', 'queues')))
            health = settings._pbx_health(data)
        except (ValueError, KeyError, TypeError, OverflowError):
            return self._json({'error': 'bad_payload'}, status=400)
        capabilities = data.get('capabilities')
        supported = [name for name in ('applications', 'announcements')
                     if isinstance(capabilities, list) and name in capabilities]
        session = data.get('announcement_session')
        if not isinstance(session, str) or not re.fullmatch(r'[0-9a-f]{32}', session):
            session = False
        settings.write({**health, 'asterisk_pbx_applied': revision,
                        'asterisk_pbx_capabilities': supported, 'asterisk_announcement_session': session,
                        'asterisk_tls_ready': data.get('sip_tls') is True,
                        'asterisk_pbx_warning': ' '.join(warnings) or False,
                        'asterisk_pbx_status': str(data.get('status') or '')[:128],
                        'asterisk_pbx_diagnostics': details})
        settings._expire_asterisk_originates(data)
        capture = request.env['connect.asterisk.capture'].sudo()._pending()
        pauses = request.env['connect.asterisk.queue.agent'].sudo()._report(
            settings, revision, data.get('queue_status'))
        result = {'ok': True, 'capture': capture or None, 'queue_pauses': pauses}
        job = request.env['connect.asterisk.announcement'].sudo()._offer(
            settings, revision, data.get('announcement_nonce') if session and not data.get('pending') else None)
        if job:
            result['announcement'] = job
        reply = self._json(result)
        reply.headers['Cache-Control'] = 'no-store'
        return reply

    @http.route('/asterisk/api/capture', type='http', auth='none', methods=['POST'],
                csrf=False, readonly=False)
    def pbx_capture(self):
        if not self._managed():
            return self._unauthorized()
        if (request.httprequest.content_length or 0) > 512 * 1024:
            return self._json({'error': 'too_large'}, status=413)
        try:
            active = request.env['connect.asterisk.capture'].sudo()._report(self._read_payload())
        except (ValueError, KeyError, TypeError, OverflowError):
            return self._json({'error': 'invalid_capture'}, status=400)
        reply = self._json({'active': active})
        reply.headers['Cache-Control'] = 'no-store'
        return reply

    @http.route('/asterisk/webhook/voicemail/<string:filename>', type='http',
                auth='none', methods=['PUT'], csrf=False, readonly=False)
    def voicemail(self, filename):
        if not self._managed():
            return self._unauthorized()
        match = re.fullmatch(r'([0-9]+)-([a-zA-Z0-9.-]{1,128})\.wav', filename)
        if not match:
            return Response('Invalid filename', status=400)
        owner, sid = match.groups()
        data = request.httprequest.get_data()
        if len(data) > 4 * 1024 * 1024 or not data.startswith(b'RIFF') or data[8:12] != b'WAVE':
            return Response('Expected WAV', status=400)
        Mail = request.env['connect.asterisk.voicemail'].sudo()
        if not Mail.search_count([('filename', '=', filename)]):
            if not request.env['res.users'].sudo().browse(int(owner)).exists():
                # Stored messages are deleted with their owner. Acknowledge this
                # one too, or the PBX keeps uploading it forever.
                logger.warning('Discarded voicemail %s: its owner no longer exists.', filename)
                return Response('OK')
            channel = request.env['connect.channel'].sudo()._asterisk_get(sid)
            Mail.create({'owner_id': int(owner), 'filename': filename,
                         'call_id': channel.call.id if channel else False,
                         'audio': binary_value(data)})
        return Response('OK')
