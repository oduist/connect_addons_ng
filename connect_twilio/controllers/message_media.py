"""Separate authenticated employee reads from short-lived provider fetches."""

import logging
import re

from odoo.addons.connect.compat import binary_content
from odoo.exceptions import AccessError, MissingError, UserError
from odoo.http import Controller, request, route

from .compat import content_disposition
from ..models.message_media import TYPES


class _HideMediaGrant(logging.Filter):
    """Mask the public download credential before the HTTP server logs it."""

    connect_twilio_media = True
    _path = re.compile(r'(?i)(?:/|%2f)twilio(?:/|%2f)media(?:/|%2f)fetch(?:/|%2f)[^\s"<>]+')

    def filter(self, record):
        # Depending on the server version the request line can be the log
        # message itself or a formatting argument. Leave unrelated logs alone.
        args = record.args.values() if isinstance(record.args, dict) else record.args
        if any(isinstance(value, str) and self._path.search(value)
               for value in (record.msg, *(args or ()))):
            record.msg = self._path.sub('/twilio/media/fetch/[redacted]', record.getMessage())
            record.args = ()
        # Odoo 20 keeps both a separate console message and a structured
        # request line. Formatters may use either instead of getMessage().
        for name in ('colored_message', 'http_request_line'):
            value = getattr(record, name, None)
            if isinstance(value, str) and self._path.search(value):
                setattr(record, name, self._path.sub('/twilio/media/fetch/[redacted]', value))
        return True


for _name in ('werkzeug', 'odoo.http.server'):
    _access_logger = logging.getLogger(_name)
    if not any(getattr(item, 'connect_twilio_media', False) for item in _access_logger.filters):
        _access_logger.addFilter(_HideMediaGrant())


def media_response(item):
    if not item or item.state != 'ready' or item.mimetype not in TYPES:
        return request.not_found()
    content = item.with_context(bin_size=False).content
    data = binary_content(content) if content else b''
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
