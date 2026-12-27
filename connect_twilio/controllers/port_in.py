"""Receive one reviewed transfer's carrier details outside ORM RPC logs."""

from odoo.exceptions import AccessError, MissingError, UserError
from odoo.http import Controller, request, route

from ..models.number_order import ORDER


class PortIn(Controller):
    @route('/twilio/number/order/<int:order_id>/port', methods=['POST'], type='http', auth='user', csrf=True)
    def submit(self, order_id, **kw):
        raw = request.httprequest
        form = raw.form
        headers = [('Cache-Control', 'no-store'), ('Content-Type', 'text/plain')]
        if (raw.query_string or raw.mimetype != 'application/x-www-form-urlencoded'
                or raw.content_length is None or raw.content_length > 4096
                or set(form) - {'csrf_token', 'revision', 'carrier', 'pin', 'authorize'}
                or any(len(form.getlist(key)) != 1 for key in form)
                or form.get('authorize') != 'yes' or not form.get('revision')):
            return request.make_response('Invalid submission', headers, status=400)
        order = request.env[ORDER].browse(order_id).with_context(twilio_review_revision=form['revision'])
        try:
            with request.env.cr.savepoint():
                order._confirm_port(form.get('carrier'), form.get('pin', ''))
        except (AccessError, MissingError):
            return request.make_response('Access denied', headers, status=403)
        except UserError:
            return request.make_response('Check the reviewed transfer', headers, status=409)
        return request.make_response('Queued', headers, status=202)
