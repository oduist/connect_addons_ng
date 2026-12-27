"""Short-lived HTTP Basic login for desk phones. Never accept a URL credential."""
from odoo import http
from odoo.http import request, Response


class Provisioning(http.Controller):

    @http.route('/connect/asterisk/provision/<string:filename>', type='http', auth='public',
                methods=['GET', 'HEAD'], save_session=False, readonly=False)
    def config(self, filename, **params):
        req = request.httprequest
        headers = {'Cache-Control': 'private, no-store', 'Pragma': 'no-cache',
                   'X-Content-Type-Options': 'nosniff', 'Referrer-Policy': 'no-referrer'}
        if not req.is_secure or req.query_string:
            return Response(status=403, headers=headers)
        auth = req.authorization
        status, content = 401, ''
        if auth and auth.type.lower() == 'basic':
            status, content = request.env['connect.asterisk.provisioning'].sudo()._serve(
                auth.username, auth.password, req.headers.get('User-Agent'), filename, req.method == 'HEAD')
        if status == 401:
            headers['WWW-Authenticate'] = 'Basic realm="Oduist PBX"'
        return Response(content, status=status, headers=headers, content_type='text/plain; charset=utf-8')
