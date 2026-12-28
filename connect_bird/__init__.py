from . import models
from . import controllers
from . import wizard


def post_load():
    from functools import wraps
    from odoo import http

    # Odoo 15 treats every JSON body as JSON-RPC and rejects it on HTTP routes.
    # Bird posts plain JSON to our webhook. Cache the raw body, because the
    # signature is checked again when Odoo replays a request.
    original = http.Root.get_request

    @wraps(original)
    def get_request(root, httprequest):
        if (httprequest.method == 'POST'
                and httprequest.path == '/bird/webhook'
                and httprequest.mimetype == 'application/json'):
            httprequest.get_data(cache=True)
            return http.HttpRequest(httprequest)
        return original(root, httprequest)

    http.Root.get_request = get_request
