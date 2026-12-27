from . import models
from . import controllers
from . import wizard


def post_load():
    from functools import wraps
    from odoo import http, release

    if release.version_info[0] != 15:
        return

    # Odoo 15 treats every JSON body as JSON-RPC and rejects it before an
    # ordinary HTTP route runs. Twilio signs the original JSON bytes. Leave the
    # body unread so that the controller applies its size limit first.
    original = http.Root.get_request

    @wraps(original)
    def get_request(root, httprequest):
        if httprequest.method == 'POST' and httprequest.path.startswith('/twilio/webhook/'):
            return http.HttpRequest(httprequest)
        return original(root, httprequest)

    http.Root.get_request = get_request
