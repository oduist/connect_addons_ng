"""An authenticated download, never a redirect or stored attachment."""

from odoo.exceptions import AccessError, MissingError, UserError
from odoo.http import Controller, request, route

from .recording_results import download_reply


class BulkExport(Controller):
    @route('/twilio/export/<int:record_id>/<string:day>/<string:digest>', methods=['GET'],
           type='http', auth='user')
    def download_export(self, record_id, day, digest, **kw):
        try:
            export = request.env['connect.twilio.bulk.export'].browse(record_id)
            content, name = export._download(day, digest)
        except (AccessError, MissingError):
            return request.not_found()
        except UserError:
            return request.make_response('File unavailable. Refresh available days in Twilio exports.', status=502)
        return download_reply(content, name)
