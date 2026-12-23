"""Separate authenticated employee reads from short-lived provider fetches."""

import base64

from odoo.exceptions import AccessError, MissingError, UserError
from odoo.http import Controller, content_disposition, request, route

from ..models.message_media import TYPES


def media_response(item):
    if not item or item.state != 'ready' or item.mimetype not in TYPES:
        return request.not_found()
    data = base64.b64decode(item.with_context(bin_size=False).content or b'')
    if not data or len(data) != item.size:
        return request.not_found()
    return request.make_response(data, headers=[
        ('Content-Type', item.mimetype), ('Content-Length', str(len(data))),
        ('Content-Disposition', content_disposition(item.filename)),
        ('Cache-Control', 'private, no-store'), ('X-Content-Type-Options', 'nosniff'),
        ('Content-Security-Policy', "default-src 'none'; sandbox"), ('Referrer-Policy', 'no-referrer'),
    ])


class MessageMedia(Controller):
    @route('/twilio/media/file/<int:message_id>/<int:item_id>', type='http', auth='user',
           methods=['GET', 'HEAD'])
    def download(self, message_id, item_id, **kwargs):
        try:
            message = request.env['connect.message'].browse(message_id).exists()
            if message and message._twilio_can_read_files():
                return media_response(message._twilio_files().filtered(lambda item: item.id == item_id))
        except (AccessError, MissingError):
            pass
        return request.not_found()

    @route('/twilio/media/fetch/<int:item_id>/<string:token>', type='http', auth='public',
           methods=['GET', 'HEAD'], save_session=False)
    def fetch(self, item_id, token, **kwargs):
        item = request.env['connect.twilio.message.media'].sudo().browse(item_id).exists()
        try:
            if len(token) == 43 and item._fetch_allowed(token):
                return media_response(item)
        except (UserError, MissingError):
            pass
        return request.not_found()
