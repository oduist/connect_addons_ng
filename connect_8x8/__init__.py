from . import models
from . import controllers
from . import wizard


def post_load():
    from functools import wraps
    from odoo import http

    # Odoo 15 treats every JSON body as JSON-RPC and rejects it on HTTP routes.
    # 8x8 posts plain JSON to our webhooks.
    original = http.Root.get_request

    @wraps(original)
    def get_request(root, httprequest):
        if (httprequest.method == 'POST'
                and httprequest.path.startswith('/8x8/webhook/')
                and httprequest.mimetype == 'application/json'):
            httprequest.get_data(cache=True)
            return http.HttpRequest(httprequest)
        return original(root, httprequest)

    http.Root.get_request = get_request
