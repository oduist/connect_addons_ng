from . import controllers
from . import models

import secrets

from odoo.addons.connect.hooks import install_environment


def backfill_endpoint_passwords(env):
    """Generate a passphrase for any endpoint missing an auth_password.

    Non-destructive: endpoints with a password already set are left untouched.
    Shared helper called from the per-series post-migration entry point.
    """
    from .models.passphrase import generate_passphrase
    endpoints = env['connect.freeswitch.endpoint'].sudo().with_context(active_test=False).search([
        '|', ('auth_password', '=', False), ('auth_password', '=', ''),
    ])
    for endpoint in endpoints:
        endpoint.auth_password = generate_passphrase()


def setup_firewall(env):
    """Idempotent firewall bootstrap — called from post_init_hook and
    per-version post-migration scripts. Generates the shared service
    token if missing and ensures the agent singleton exists."""
    settings = env['connect.settings'].sudo()
    if not settings.get_param('firewall_service_token'):
        settings.set_param('firewall_service_token', secrets.token_hex(32))
    env['connect.firewall.agent'].sudo()._get_singleton()


def ensure_webhook_token(env):
    """Idempotent: generate freeswitch_webhook_token if missing (ADR-025).

    A random token locks the FreeSWITCH HTTP endpoints (fail-closed)
    until the operator pairs the container via FS_WEBHOOK_TOKEN.
    """
    settings = env['connect.settings'].sudo()
    if not settings.get_param('freeswitch_webhook_token'):
        settings.set_param('freeswitch_webhook_token', secrets.token_urlsafe(32))


def ensure_deployment_tokens(env):
    """Ensure all credentials required by the deployed services exist.

    The individual helpers remain public because older per-series migrations
    import them directly. This aggregate is the installation and current
    migration contract used by Oduflow deployments (ADR-045).
    """
    setup_firewall(env)
    ensure_webhook_token(env)


def post_init_hook(env_or_cr, registry=None):
    ensure_deployment_tokens(install_environment(env_or_cr, registry))


def post_load():
    from functools import wraps
    from odoo import http

    # Odoo 15 treats every JSON body as JSON-RPC and rejects it on HTTP routes.
    # The firewall service posts plain JSON to our endpoints.
    original = http.Root.get_request

    @wraps(original)
    def get_request(root, httprequest):
        if (httprequest.method == 'POST'
                and httprequest.path.startswith('/freeswitch/firewall/api/')
                and httprequest.mimetype == 'application/json'):
            httprequest.get_data(cache=True)
            return http.HttpRequest(httprequest)
        return original(root, httprequest)

    http.Root.get_request = get_request
