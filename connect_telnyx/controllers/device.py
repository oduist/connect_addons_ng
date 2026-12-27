from odoo import api, http, SUPERUSER_ID
from odoo.exceptions import UserError
from odoo.http import request

from ..models.device import DEVICE


class DeviceController(http.Controller):
    @http.route('/telnyx/device/<int:device_id>/<string:signature>/linphone.xml',
                type='http', auth='public', methods=['GET'], save_session=False, readonly=False)
    def provision(self, device_id, signature, **kw):
        headers = [('Cache-Control', 'private, no-store'), ('Pragma', 'no-cache'),
                   ('Referrer-Policy', 'no-referrer'), ('X-Content-Type-Options', 'nosniff')]
        missing = request.make_response('', headers=headers, status=404)
        if request.httprequest.method != 'GET' or not request.httprequest.is_secure:
            return missing
        try:
            # Commit the single-use invitation independently. Retrying an
            # interrupted HTTP transaction must not create another phone.
            with request.env.registry.cursor() as cr:
                device = api.Environment(cr, SUPERUSER_ID, {})[DEVICE].browse(device_id)
                if not device._claim(signature):
                    return missing
            with request.env.registry.cursor() as cr:
                xml = api.Environment(cr, SUPERUSER_ID, {})[DEVICE].browse(device_id)._activate()
        except UserError:
            return missing
        if not xml:
            return request.make_response('', headers=headers, status=503)
        return request.make_response(xml, headers=headers + [('Content-Type', 'application/xml; charset=utf-8')])
