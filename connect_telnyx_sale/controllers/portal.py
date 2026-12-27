"""One spoken status for the signed-in customer, independent of portal share links."""
from odoo import http
from odoo.http import request
from odoo.addons.sale.controllers.portal import CustomerPortal


class SalesPortal(CustomerPortal):

    @http.route()
    def portal_order_page(self, order_id, **kwargs):
        # Odoo 15 has no hook for the page values. Its template renders after the controller returns.
        response = super().portal_order_page(order_id, **kwargs)
        if 'sale_order' not in (getattr(response, 'qcontext', None) or {}):
            return response
        values = response.qcontext
        order = request.env['sale.order'].browse(order_id)
        # Reapply the visitor's ACLs even if the portal opened a document using an access token.
        values['voice_status'] = order._voice_panel()
        values['voice_feedback'] = False
        feedback = request.session.get('telnyx_order_feedback')
        if feedback and feedback.get('order') == order.id and order._voice_owner():
            request.session.pop('telnyx_order_feedback', None)
            values['voice_feedback'] = feedback.get('result')
        return response

    @http.route('/my/orders/<int:order_id>/voice-status', methods=['POST'], type='http',
                auth='user', website=True, csrf=True, readonly=False)
    def confirm_voice_order(self, order_id, **kwargs):
        order = request.env['sale.order'].browse(order_id)
        if not order._voice_owner():
            return request.not_found()
        form = request.httprequest.form
        decision = form.get('decision')
        if decision == 'approve' and form.get('allow') != 'yes':
            result = 'consent'
        else:
            result = order._voice_decide(decision, form.get('pairing_code'), form.get('binding'))
        request.session['telnyx_order_feedback'] = {'order': order.id, 'result': result}
        return request.redirect('/my/orders/%s#voice-status' % order.id, code=303)
