from . import controllers
from . import models

import secrets

from odoo.addons.connect.hooks import install_environment


def setup_agent_token(env):
    """Idempotent agent bootstrap — called from post_init_hook and
    per-version post-migration scripts. Generates the shared agent
    token if missing."""
    settings = env['connect.settings'].sudo()
    if not settings.get_param('asterisk_agent_token'):
        settings.set_param('asterisk_agent_token', secrets.token_hex(32))


def post_init_hook(env_or_cr, registry=None):
    setup_agent_token(install_environment(env_or_cr, registry))


def post_load():
    from functools import wraps
    from odoo import http

    # Odoo 15 treats every JSON body as JSON-RPC and rejects it on HTTP routes.
    # The agent and the firewall worker post plain JSON to our endpoints.
    original = http.Root.get_request

    @wraps(original)
    def get_request(root, httprequest):
        if (httprequest.method == 'POST'
                and httprequest.path.startswith(('/asterisk/webhook/', '/asterisk/api/'))
                and httprequest.mimetype == 'application/json'):
            httprequest.get_data(cache=True)
            return http.HttpRequest(httprequest)
        return original(root, httprequest)

    http.Root.get_request = get_request
