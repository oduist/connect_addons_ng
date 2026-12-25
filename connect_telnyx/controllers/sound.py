import base64
import hashlib
import hmac
import time

from odoo.http import Controller, request, route

from ..models.sound import MEDIA_LIFETIME


class SoundController(Controller):

    @route('/telnyx/media/sound/<int:sound_id>.<string:extension>', methods=['GET'],
           type='http', auth='public', save_session=False)
    def sound(self, sound_id, extension, expires='', media_sig='', **kw):
        now = int(time.time())
        if (len(expires) > 12 or not expires.isascii() or not expires.isdigit()
                or not now < int(expires) <= now + MEDIA_LIFETIME
                or len(media_sig) != 64 or not media_sig.isascii()):
            return request.not_found()
        sound = request.env['connect.telnyx.sound'].sudo().browse(sound_id).exists()
        if (not sound or not sound.checksum or sound.extension != extension
                or not hmac.compare_digest(sound._signature(int(expires)), media_sig)):
            return request.not_found()
        # A missing or damaged filestore entry can leave the stored checksum intact.
        audio = base64.b64decode(sound.audio or b'')
        if not audio or hashlib.sha256(audio).hexdigest() != sound.checksum:
            return request.not_found()
        return request.make_response(audio, headers=[
            ('Content-Type', 'audio/wav' if extension == 'wav' else 'audio/mpeg'),
            ('Cache-Control', 'private, no-store'),
            ('X-Content-Type-Options', 'nosniff'),
        ])
