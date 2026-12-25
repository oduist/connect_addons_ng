"""Authenticated playback. Check the original recording before reading any archive metadata."""
from odoo.addons.connect.compat import check_access
import tempfile

from odoo import http
from odoo.exceptions import AccessError, MissingError, ValidationError
from odoo.http import request, Response
from werkzeug.wsgi import wrap_file


class ArchivePlayback(http.Controller):

    @http.route('/connect/asterisk/recording/<int:record_id>', type='http', auth='user', methods=['GET'])
    def playback(self, record_id, **kwargs):
        rec = request.env['connect.recording'].browse(record_id)
        try:
            check_access(rec, 'read')
            entry = rec.exists() and rec._archive_entry()
            if not entry or entry.state != 'ready' or entry._due():
                return Response(status=404)
        except (AccessError, MissingError):
            return Response(status=404)
        output = tempfile.TemporaryFile()
        try:
            entry._download(output)
            output.seek(0)
            response = Response(wrap_file(request.httprequest.environ, output), mimetype='audio/wav',
                                direct_passthrough=True, headers={
                                    'Cache-Control': 'private, no-store', 'X-Content-Type-Options': 'nosniff',
                                    'Content-Disposition': 'inline; filename="recording.wav"',
                                    'Content-Length': str(entry.size)})
            response.make_conditional(request.httprequest, accept_ranges=True, complete_length=entry.size)
            response.call_on_close(output.close)
            return response
        except ValidationError:
            output.close()
            return Response(status=503)
        except Exception:
            output.close()
            raise
