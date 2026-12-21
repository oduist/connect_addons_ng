from . import models
from . import controllers
from . import wizard


def post_load():
    from functools import wraps
    from odoo import http, release

    if release.version_info[0] != 15:
        return

    # Odoo 15 consumes form data in HttpRequest.__init__, before ir.http
    # dispatch. Telnyx sends ordinary HTTP callbacks for both forms and JSON.
    original = http.Root.get_request

    @wraps(original)
    def get_request(root, httprequest):
        if (httprequest.method == 'POST' and
                httprequest.path.startswith('/telnyx/webhook/')):
            httprequest.environ['connect_telnyx.raw_body'] = httprequest.get_data(cache=True)
            return http.HttpRequest(httprequest)
        return original(root, httprequest)

    http.Root.get_request = get_request
