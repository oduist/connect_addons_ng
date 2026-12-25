from odoo.addons.connect.compat import check_access
import hmac
import time
from zipfile import BadZipFile

from odoo.exceptions import AccessError
from odoo.http import Controller, request, route

from ..models.mms import LIFETIME


def download(message, index):
    try:
        item = message._mms_file(index)
    except (BadZipFile, ValueError):
        # A truncated attachment must not produce a partial download.
        return request.not_found()
    if not item:
        return request.not_found()
    name, mime, data = item
    return request.make_response(data, headers=[
        ('Content-Type', mime), ('Content-Disposition', 'attachment; filename="%s"' % name),
        ('Cache-Control', 'private, no-store'), ('X-Content-Type-Options', 'nosniff'),
        ('Content-Security-Policy', "default-src 'none'; sandbox"), ('Referrer-Policy', 'no-referrer'),
    ])


class MmsController(Controller):

    @route('/telnyx/media/mms/<int:message_id>/<int:index>', methods=['GET'],
           type='http', auth='public', save_session=False)
    def carrier_file(self, message_id, index, sig='', **kw):
        if not isinstance(sig, str) or len(sig) != 64 or not sig.isascii():
            return request.not_found()
        message = request.env['connect.message'].sudo().browse(message_id).exists()
        now = int(time.time())
        if (not message or not now < message.telnyx_mms_until <= now + LIFETIME
                or not hmac.compare_digest(message._mms_signature(index), sig)):
            return request.not_found()
        return download(message, index)

    @route('/telnyx/mms/<int:message_id>/<int:index>', methods=['GET'],
           type='http', auth='user', save_session=False)
    def employee_file(self, message_id, index, **kw):
        message = request.env['connect.message'].browse(message_id)
        try:
            check_access(message, 'read')
        except AccessError:
            return request.not_found()
        if not message.exists() or message.telnyx_masked or message.telnyx_mms_state != 'saved':
            return request.not_found()
        return download(message.sudo(), index)
