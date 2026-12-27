"""Restricted, on-demand audio result downloads. Never redirect the browser."""

from odoo.exceptions import AccessError, MissingError, UserError
from odoo.http import Controller, request, route

from .compat import content_disposition
from ..models.voice_download import voice_download


def download_reply(data, name):
    return request.make_response(data, [
        ('Content-Type', 'application/octet-stream'), ('Content-Disposition', content_disposition(name)),
        ('Cache-Control', 'private, no-store'), ('X-Content-Type-Options', 'nosniff'),
        ('Content-Security-Policy', "default-src 'none'; sandbox"),
    ])


class RecordingResults(Controller):
    @route('/twilio/recording/<int:record_id>/payload/<string:result>/<string:payload>',
           methods=['GET'], type='http', auth='user')
    def download(self, record_id, result, payload, **kw):
        try:
            recording = request.env['connect.recording'].browse(record_id)
            location = recording._twilio_payload_location(result, payload)
            data = voice_download(location, 8 * 1024 * 1024)
        except (AccessError, MissingError):
            return request.not_found()
        except UserError:
            return request.make_response('Recording result unavailable', status=502)
        return download_reply(data, payload + '.bin')
