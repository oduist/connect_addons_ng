"""Code entry for a customer on an existing call. No document access."""
from odoo import http
from odoo.http import request


class CallerVerification(http.Controller):

    @http.route('/telnyx/verify', type='http', auth='public', methods=['GET', 'POST'],
                csrf=True, readonly=False, sitemap=False)
    def verify_caller(self, **kw):
        req = request.httprequest
        settings = request.env['connect.settings'].sudo()
        if not settings.get_param('telnyx_verify_documents') or not settings.get_param('telnyx_verify_profile'):
            return request.not_found()
        result = 'new'
        if req.method == 'POST':
            result = 'failed'
            if (not req.args and req.mimetype == 'application/x-www-form-urlencoded'
                    and len(req.form.getlist('reference')) == len(req.form.getlist('code')) == 1
                    and req.form.getlist('confirmed') == ['yes']):
                if request.env['connect.channel']._approve_verification(req.form['reference'], req.form['code']):
                    result = 'accepted'
        response = request.render('connect_telnyx.verify_caller', {'result': result})
        response.headers.update({
            'Cache-Control': 'private, no-store', 'Referrer-Policy': 'no-referrer',
            'Content-Security-Policy': "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'; "
                                       "form-action 'self'; base-uri 'none'",
            'X-Frame-Options': 'DENY', 'X-Robots-Tag': 'noindex, nofollow',
        })
        return response
