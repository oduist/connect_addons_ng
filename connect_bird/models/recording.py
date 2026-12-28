# -*- coding: utf-8 -*-
import logging
from datetime import timedelta

import httpx

from odoo import fields, models, api
from odoo.tools import config
from odoo.tools.binary import BinaryBytes

from .call import BIRD_RECORDING_MAX_ATTEMPTS

logger = logging.getLogger(__name__)

# httpx logs every request address at INFO, and anyone holding the signed
# address of a recording can hear it. Keep a level that was set explicitly.
if logging.getLogger('httpx').level == logging.NOTSET:
    logging.getLogger('httpx').setLevel(logging.WARNING)


class Recording(models.Model):
    _inherit = 'connect.recording'

    @api.model
    def _get_bird_audio_url(self, leg_id, recording_id):
        """Pre-signed storage URL of a recording, valid for 15 minutes.

        Bird answers with a redirect. The storage host must not get our
        access key, so the redirect is not followed here.
        """
        settings = self.env['connect.settings'].sudo()
        res = httpx.get(
            '{}/v1/voice/legs/{}/recordings/{}/audio'.format(
                settings._get_bird_base_url(), leg_id, recording_id),
            headers={'Authorization': 'Bearer {}'.format(
                settings.get_param('bird_access_key'))},
            timeout=30)
        if res.status_code != 302:
            logger.warning('Bird recording %s is not available: %s',
                           recording_id, res.status_code)
            return False
        return res.headers.get('location')

    def _fetch_bird_call_recordings(self, call):
        """Fetch and store all recordings of a Bird call.

        Download links are short-lived, so the audio is downloaded
        immediately and stored as an attachment
        (bird.com/docs/api/reference/list-voice-call-recordings).
        Return True once every listed recording is stored.
        """
        settings = self.env['connect.settings']
        data = settings._bird_request(
            'GET', '/voice/calls/{}/recordings'.format(call.bird_call_id),
            raise_exc=False)
        if data is False:
            return False
        items = data.get('recordings') or []
        streams = {stream['id']: stream for stream in data.get('media') or []}
        stored = self.sudo().search([
            ('sid', 'in', [item['id'] for item in items]),
            ('source', '=', 'bird')]).mapped('sid')
        # One audio stream can be listed once for every leg that heard it.
        done = {item['media_id'] for item in items if item['id'] in stored}
        # A failed stream has no audio and never will.
        done.update(sid for sid, stream in streams.items()
                    if stream.get('state') in ('failed', 'purged'))
        for item in items:
            rec_id = item['id']
            stream = streams.get(item['media_id'], {})
            if item['media_id'] in done or stream.get('state') == 'open':
                continue
            try:
                url = self._get_bird_audio_url(item['leg_id'], rec_id)
                if not url:
                    continue
                res = httpx.get(url, timeout=30, follow_redirects=True)
                res.raise_for_status()
                audio = res.content
            except (httpx.HTTPError, httpx.InvalidURL) as e:
                logger.warning('Bird recording %s download failed: %s',
                               rec_id, type(e).__name__)
                continue
            if not audio:
                logger.warning('Bird recording %s is still empty.', rec_id)
                continue
            channel = (call.channels.filtered(lambda leg: leg.sid == item['leg_id'])
                       or call.channels.sorted(key='id'))[:1]
            is_mp3 = 'mpeg' in (res.headers.get('content-type') or '')
            self.sudo().create({
                'sid': rec_id,
                'call_sid': item['leg_id'],
                'call': call.id,
                'channel': channel.id,
                'partner': call.partner.id,
                'called_user': (call.answered_user or channel.called_user).id,
                'caller_number': call.caller,
                'called_number': call.called,
                'duration': round((stream.get('audio_ms') or 0) / 1000),
                'status': stream.get('state'),
                'source': 'bird',
                'media_url': url,
                'recording_attachment': BinaryBytes(audio),
                'recording_filename': '{}.{}'.format(
                    rec_id, 'mp3' if is_mp3 else 'wav'),
            })
            done.add(item['media_id'])
        # A stream can be listed before the recording that downloads it.
        expected = set(streams) | {item['media_id'] for item in items}
        return bool(expected) and expected <= done

    def get_transcript(self, fail_silently=False):
        """Override: the stored pre-signed URL may be long dead by the
        time a deferred transcription runs — refresh it from the API
        first. Transcription itself is unaffected when the recording is
        already stored as an attachment.
        """
        self.ensure_one()
        if (self.source == 'bird' and self.sid and self.call_sid
                and not self.recording_attachment):
            self._check_transcription_access()
            try:
                url = self._get_bird_audio_url(self.call_sid, self.sid)
            except httpx.HTTPError as e:
                logger.warning('Bird recording %s refresh failed: %s',
                               self.sid, type(e).__name__)
                url = False
            if url:
                self.with_context(tracking_disable=True).write({'media_url': url})
        return super().get_transcript(fail_silently=fail_silently)

    @api.model
    def _cron_fetch_bird_recordings(self, limit=20):
        """Pick up recordings for recently completed Bird calls.

        Recordings lag call completion, so each call is retried up to
        BIRD_RECORDING_MAX_ATTEMPTS cron passes before giving up.
        """
        if not self.env['connect.settings'].sudo().get_param('bird_access_key'):
            return True
        calls = self.env['connect.call'].sudo().search([
            ('bird_recording_pending', '=', True),
            ('bird_call_id', '!=', False),
            ('create_date', '>', fields.Datetime.now() - timedelta(days=30)),
        ], limit=limit, order='write_date, id')  # Newer calls must not starve older ones.
        for call in calls:
            try:
                # A database error must not abort the remaining calls.
                with self.env.cr.savepoint():
                    complete = self._fetch_bird_call_recordings(call)
            except Exception as e:
                logger.exception(
                    'Bird recording fetch failed for call %s: %s', call.id, e)
                complete = False
            attempts = call.bird_recording_attempts + 1
            call.write({
                'bird_recording_attempts': attempts,
                'bird_recording_pending': not complete and attempts < BIRD_RECORDING_MAX_ATTEMPTS,
            })
            # A timeout or conflict must not discard the finished downloads.
            # The test cursor forbids commit.
            if not config['test_enable']:
                self.env.cr.commit()
        return True
