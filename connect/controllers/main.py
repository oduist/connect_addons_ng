import json
import logging

from werkzeug.exceptions import NotFound
from odoo import http, release
from odoo.api import SUPERUSER_ID

logger = logging.getLogger(__name__)
route_type = "json" if release.version_info[0] < 19.0 else 'jsonrpc'


class ConnectController(http.Controller):

    @http.route('/connect/transcript/<int:rec_id>', methods=['POST'], type=route_type,
                auth='public', csrf=False)
    def upload_transcript(self, rec_id):
        data = json.loads(http.request.httprequest.get_data(as_text=True))
        rec = http.request.env['connect.recording'].sudo().search([
            ('id', '=', rec_id), ('transcription_token', '!=', False),
            ('transcription_token', '=', data['transcription_token'])
        ])
        if not rec:
            raise NotFound()
        rec.with_user(SUPERUSER_ID).update_transcript(data)
        return True

    @http.route('/connect/recording/<int:record_id>', type='http', auth='user')
    def serve_recording(self, record_id):
        recording = http.request.env['connect.recording'].browse(record_id)
        if not recording.exists() or not recording.media_url:
            return http.Response(status=404)
        media_url = recording._get_media_download_url()
        if not media_url:
            return http.Response(status=404)
        return self._serve_media(media_url)

    @http.route('/connect/voicemail/<int:record_id>', type='http', auth='user')
    def serve_voicemail(self, record_id):
        call = http.request.env['connect.call'].browse(record_id)
        if not call.exists() or not call.voicemail_url:
            return http.Response(status=404)
        media_url = call._get_voicemail_download_url()
        if not media_url:
            return http.Response(status=404)
        return self._serve_media(media_url)

    def _serve_media(self, media_url):
        """Proxy provider media to the browser.

        Credentials come from connect.settings.get_media_auth(), which the
        provider modules override. A failure here is invisible in the UI --
        the audio element just reports a 0-second recording -- so say what
        went wrong in the log instead of answering a bare 404.
        """
        import requests as req
        auth = http.request.env['connect.settings'].sudo().get_media_auth(
            media_url)
        try:
            response = req.get(media_url, auth=auth, timeout=30)
        except Exception as error:
            # URLs and exception messages can contain signed credentials.
            logger.warning('Cannot fetch provider audio (%s)', type(error).__name__)
            return http.Response(status=502)
        if response.status_code != 200:
            logger.warning('Provider audio request returned HTTP %s', response.status_code)
            return http.Response(status=502)
        mime = response.headers.get('Content-Type', '').partition(';')[0].lower()
        if mime not in ('audio/mpeg', 'audio/ogg', 'audio/wav', 'audio/mp4', 'audio/webm'):
            mime = 'audio/wav'
        ext = {'audio/mpeg': 'mp3', 'audio/mp4': 'm4a'}.get(mime, mime.split('/')[1])
        res = http.Response(response.content, content_type=mime)
        res.headers['Content-Disposition'] = http.content_disposition('recording.' + ext)
        res.headers['Cache-Control'] = 'private, no-store'
        res.headers['X-Content-Type-Options'] = 'nosniff'
        res.make_conditional(http.request.httprequest.environ, accept_ranges=True,
                             complete_length=len(response.content))
        return res

    @http.route('/connect/<string:uid>/', methods=['GET', 'POST'], type='http',
                auth='public', csrf=False)
    def health_check(self, uid):
        instance_uid = http.request.env['connect.settings'].sudo().get_param('instance_uid')
        return "True" if uid == instance_uid else "False"
