# -*- coding: utf-8 -*-
import logging

from odoo import http

from odoo.addons.connect.controllers.main import ConnectController
from odoo.addons.connect_twilio.models import s3_utils

from .compat import content_disposition

logger = logging.getLogger(__name__)


class ConnectS3Controller(ConnectController):
    """Serve recordings that live in the customer's S3 bucket.

    Covers both core routes, /connect/recording/<id> and
    /connect/voicemail/<id>, since both funnel through _serve_media.
    """

    def _serve_media(self, media_url):
        settings = http.request.env['connect.settings'].sudo()
        bucket = settings.get_param('aws_s3_bucket_name')
        if not (settings.get_param('s3_recordings_enabled')
                and s3_utils.is_s3_media_url(media_url, bucket)):
            # Pre-switch recordings still live at the provider; core fetches
            # them with the credentials connect.settings.get_media_auth()
            # supplies (ADR-169).
            return super()._serve_media(media_url)
        key = s3_utils.parse_s3_key(media_url, bucket)
        try:
            obj = settings._get_s3_client().get_object(Bucket=bucket, Key=key)
            data = obj['Body'].read()
        except Exception as error:
            # botocore is optional, so read the error code without its classes.
            response = getattr(error, 'response', None)
            code = response.get('Error', {}).get('Code') if isinstance(response, dict) else None
            if code == 'NoSuchKey':
                # Safety net for a lifecycle deletion that recording_expired did
                # not predict, e.g. the retention window was shortened later.
                logger.info('Twilio recording no longer available in S3')
                return http.Response(status=410)
            logger.warning('Cannot read a recording from S3 (%s)', code or type(error).__name__)
            return http.Response(status=502)
        res = http.Response(
            data, content_type=obj.get('ContentType') or 'audio/mpeg'
        )
        res.headers['Content-Disposition'] = content_disposition(
            key.split('/')[-1]
        )
        res.headers['Cache-Control'] = 'private, no-store'
        res.headers['X-Content-Type-Options'] = 'nosniff'
        # Browsers need byte ranges to seek, and Safari to play at all.
        res.make_conditional(http.request.httprequest.environ, accept_ranges=True,
                             complete_length=len(data))
        return res
