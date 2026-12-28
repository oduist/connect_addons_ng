from . import controllers
from . import models

import secrets

from odoo.addons.connect.hooks import install_environment


def setup_threecx_api_key(env):
    """Idempotent bootstrap — called from post_init_hook. Generates the
    shared webhook API key if missing so the CRM template can be
    downloaded right after install."""
    settings = env['connect.settings'].sudo()
    if not settings.get_param('threecx_api_key'):
        settings.set_param('threecx_api_key', secrets.token_urlsafe(24))


def post_init_hook(env_or_cr, registry=None):
    setup_threecx_api_key(install_environment(env_or_cr, registry))


def post_load():
    from functools import wraps
    from odoo import http

    # Odoo 15 treats every JSON body as JSON-RPC and rejects it on HTTP routes.
    # 3CX and the agent post plain JSON to our endpoints.
    original = http.Root.get_request

    @wraps(original)
    def get_request(root, httprequest):
        if (httprequest.method == 'POST'
                and httprequest.path.startswith('/3cx/webhook/')
                and httprequest.mimetype == 'application/json'):
            httprequest.get_data(cache=True)
            return http.HttpRequest(httprequest)
        return original(root, httprequest)

    http.Root.get_request = get_request
