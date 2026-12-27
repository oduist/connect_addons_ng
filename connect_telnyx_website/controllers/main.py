import logging

from psycopg2 import Error as DatabaseError

from odoo import http, tools
from odoo.http import request
from odoo.http.session import STORED_SESSION_BYTES

from odoo.addons.connect_telnyx.controllers.telnyx_webhooks import ConnectTelnyxController

from ..models.session import HANGUP

_logger = logging.getLogger(__name__)
SESSION = 'connect.telnyx.website.session'


class WebsiteCalls(http.Controller):
    @http.route('/telnyx/sales-desk', type='http', auth='public', website=True, methods=['GET'], sitemap=False)
    def sales_desk(self):
        number = request.env.website._telnyx_route()
        if not number or not number._desk_assistant():
            return request.not_found()
        return request.render('connect_telnyx_website.sales_desk', {'desk': True}, headers=[
            ('Cache-Control', 'private, no-store'), ('X-Robots-Tag', 'noindex, nofollow'),
            ('Content-Security-Policy', "frame-ancestors 'self'"),
        ])

    @http.route('/telnyx/website/<string:action>', type='http', auth='public', website=True,
                methods=['POST'], csrf=True, readonly=False, sitemap=False)
    def website_call(self, action, ticket=None, **kw):
        req = request.httprequest
        headers = [('Cache-Control', 'private, no-store')]
        allowed = {'csrf_token', 'pin'} if action == 'desk' else {'csrf_token', 'ticket'}
        pin = kw.pop('pin', None)
        if (action not in ('session', 'desk', 'invite', 'state') or kw or req.args
                or req.mimetype != 'application/x-www-form-urlencoded'
                or set(req.form) - allowed
                or (action == 'desk' and (not pin or len(pin) > 8))
                or any(len(values) != 1 for key, values in req.form.lists())
                or (action == 'session' and ticket is not None)):
            return request.make_json_response({'error': 'invalid'}, status=400, headers=headers)
        sessions = request.env[SESSION].sudo().with_context({})
        site = request.env.website.with_env(sessions.env)
        # Odoo periodically rotates the rest of a signed-in visitor's session ID.
        browser = tools.hmac(sessions.env, SESSION + '.browser', request.session.sid[:STORED_SESSION_BYTES])
        try:
            if action in ('session', 'desk'):
                address = tools.hmac(sessions.env, SESSION + '.address', req.remote_addr or '')
                result = sessions._open(site, browser, address, pin=pin)
            else:
                guest = sessions._find(site, browser, ticket)
                result = guest._invite() if action == 'invite' else guest._state()
        except DatabaseError:
            raise
        except Exception as error:
            # SDK exception messages can contain credentials or request bodies.
            _logger.warning('Website call %s failed (%s)', action, type(error).__name__)
            result = {'error': 'unavailable'}
        return request.make_json_response(result, headers=headers)


class WebsiteWebhooks(ConnectTelnyxController):
    @classmethod
    def _texml_response(cls, content):
        # A later menu selection or queue redirect can ring another device.
        if '<Dial' in str(content):
            sid = request.httprequest.form.get('CallSid')
            call = request.env['connect.call'].sudo()._telnyx_call_for_sid(sid)
            if call.telnyx_website_visitor and call.telnyx_call_sid == sid:
                content = call._website_dial(content)
        return super()._texml_response(content)

    @http.route('/telnyx/webhook/website/<string:kind>', type='http', auth='public',
                methods=['POST'], csrf=False, readonly=False, save_session=False)
    def website_event(self, kind, **kw):
        req = request.httprequest
        if (kind not in ('voice', 'status') or req.mimetype != 'application/x-www-form-urlencoded'
                or req.args or len(req.form) > 96 or any(len(v) != 1 for k, v in req.form.lists())
                or not request.env['connect.settings'].sudo().get_param('telnyx_verify_requests')
                or not self.check_signature()):
            return HANGUP
        result = self._domain_model(SESSION).sudo()._event(req.form.to_dict(), progress=kind == 'status')
        if kind == 'status':
            return ''
        return request.make_response(self._texml_response(result), headers=[('Content-Type', 'application/xml')])
