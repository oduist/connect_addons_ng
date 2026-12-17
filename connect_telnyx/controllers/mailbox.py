import logging
from urllib.parse import urlsplit

import requests
from odoo.http import Controller, request, route
from odoo.exceptions import AccessError

_logger = logging.getLogger(__name__)
MAX_AUDIO = 64 * 1024 * 1024


class MailboxController(Controller):
    @route('/telnyx/mailbox/message/<int:message_id>/audio', methods=['GET'],
           type='http', auth='user')
    def message_audio(self, message_id):
        try:
            message = request.env['connect.telnyx.voicemail'].search([('id', '=', message_id)], limit=1)
            url = message._audio_url() if message else ''
        except AccessError:
            return request.not_found()
        if not url or urlsplit(url).scheme != 'https':
            return request.not_found()
        try:
            # Use only the freshly returned API URL, never a webhook or browser URL.
            with requests.get(url, timeout=15, stream=True, allow_redirects=False) as remote:
                if remote.status_code != 200:
                    return request.make_response('', status=502)
                data = bytearray()
                for part in remote.iter_content(64 * 1024):
                    if len(data) + len(part) > MAX_AUDIO:
                        return request.make_response('', status=413)
                    data.extend(part)
        except requests.RequestException:
            _logger.warning('Unable to fetch audio for voicemail %s', message.id)
            return request.make_response('', status=502)
        if not data:
            return request.not_found()
        mime = 'audio/wav' if data.startswith(b'RIFF') else 'audio/mpeg'
        response = request.make_response(bytes(data), headers=[
            ('Content-Type', mime), ('Cache-Control', 'private, no-store'),
            ('X-Content-Type-Options', 'nosniff')])
        response.make_conditional(request.httprequest.environ, accept_ranges=True,
                                  complete_length=len(data))
        return response
