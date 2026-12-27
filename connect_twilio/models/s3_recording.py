# -*- coding: utf-8 -*-
import logging

from odoo import fields, models

from . import s3_utils

logger = logging.getLogger(__name__)

# How long a presigned playback URL stays valid. One hour is long enough for a
# page to sit open and short enough that a leaked URL goes stale quickly.
PRESIGNED_URL_TTL = 3600


def playback_url(env, bucket, key):
    """Sign a player URL. A storage misconfiguration must not break the view."""
    try:
        return env['connect.settings'].sudo()._get_s3_client().generate_presigned_url(
            'get_object',
            Params={'Bucket': bucket, 'Key': key},
            ExpiresIn=PRESIGNED_URL_TTL,
        )
    except Exception as error:
        logger.warning('Cannot sign an S3 playback URL (%s)', type(error).__name__)
        return ''


class Call(models.Model):
    _inherit = 'connect.call'

    def _get_voicemail_src(self, proxy_recordings):
        src = super()._get_voicemail_src(proxy_recordings)
        settings = self.env['connect.settings'].sudo()
        bucket = settings.get_param('aws_s3_bucket_name')
        # The bucket is private, so the browser cannot play its raw URL.
        if settings.get_param('s3_recordings_enabled') and s3_utils.is_s3_media_url(src, bucket):
            return playback_url(self.env, bucket, s3_utils.parse_s3_key(src, bucket))
        return src

    def _get_voicemail_widget(self):
        super()._get_voicemail_widget()
        calls = self.filtered('voicemail_url')
        # Do not read call.recording_ids with sudo. Its cache is shared with the
        # user, who may not have access to every recording of the call.
        clips = self.env['connect.recording'].sudo().search(
            [('call', 'in', calls.ids), ('twilio_voicemail', '=', True)]) if calls else ()
        for call in calls:
            # The voicemail SID is restricted to administrators. Only the
            # expiry of this call's own clip is used.
            sid = call.sudo().twilio_voicemail_sid
            clip = [row for row in clips if row.call.id == call.id and row.sid == sid]
            if any(row.recording_expired for row in clip):
                call.voicemail_widget = '<i>Recording expired</i>'


class Recording(models.Model):
    _inherit = 'connect.recording'

    recording_expired = fields.Boolean(compute='_compute_recording_expired')

    def _compute_recording_expired(self):
        settings = self.env['connect.settings'].sudo()
        days = settings.get_param('s3_retention_days')
        folder = (settings.get_param('aws_s3_prefix') or '').strip('/')
        now = fields.Datetime.now()
        for rec in self:
            # Only audio that actually lives in our bucket is subject to the
            # lifecycle rule. A provider-hosted recording (pre-switch Twilio, or
            # another provider's attachment) never had one applied, so retention
            # being configured must not mark it expired and hide a working player.
            # The same applies to objects outside the folder the rule covers.
            target = rec._s3_object()
            if not target or folder and not target[1].startswith(folder + '/'):
                rec.recording_expired = False
                continue
            rec.recording_expired = s3_utils.is_recording_expired(
                rec.start_time, days, now
            )

    def _s3_object(self):
        """Return (bucket, key) when this recording lives in our bucket, else ().

        Recordings created before Twilio's external storage was switched on
        still point at api.twilio.com and must keep using the inherited path.
        """
        self.ensure_one()
        if self.recording_attachment:
            return ()
        settings = self.env['connect.settings'].sudo()
        if not settings.get_param('s3_recordings_enabled'):
            return ()
        bucket = settings.get_param('aws_s3_bucket_name')
        if not s3_utils.is_s3_media_url(self.media_url, bucket):
            return ()
        return bucket, s3_utils.parse_s3_key(self.media_url, bucket)

    def _fetch_media_to(self, temp_file):
        target = self._s3_object()
        if not target:
            return super()._fetch_media_to(temp_file)
        bucket, key = target
        self.env['connect.settings'].sudo()._get_s3_client().download_fileobj(
            bucket, key, temp_file
        )

    def _get_media_src(self, proxy_recordings):
        # When proxying, the player hits /connect/recording/<id> and the
        # controller does the S3 read — no presigned URL needed.
        if proxy_recordings:
            return super()._get_media_src(proxy_recordings)
        target = self._s3_object()
        if not target:
            return super()._get_media_src(proxy_recordings)
        return playback_url(self.env, *target)

    def _get_recording_widget(self):
        super()._get_recording_widget()
        # The audio is gone once the lifecycle rule fires, but the row keeps
        # its transcript and summary — say so instead of showing a dead player.
        for rec in self:
            if rec.recording_expired:
                rec.recording_widget = '<i>Recording expired</i>'
