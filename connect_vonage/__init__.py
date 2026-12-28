from . import models
from . import controllers

import re


def ensure_vonage_usernames(env):
    """Backfill provider-safe usernames for legacy accounts."""
    users = env['connect.user'].sudo().with_context(active_test=False).search(
        [], order='id')
    used = {
        user.vonage_username.casefold()
        for user in users
        if user.vonage_username
    }
    for user in users.filtered(lambda rec: rec.vonage_user_id and not rec.vonage_username):
        base = re.sub(r'[^A-Za-z0-9]', '', user.user.login or '')
        base = base or 'user{}'.format(user.user.id or user.id)
        vonage_username = base
        suffix = 1
        while vonage_username.casefold() in used:
            suffix += 1
            vonage_username = '{}{}'.format(base, suffix)
        user.with_context(skip_sync=True).write({'vonage_username': vonage_username})
        used.add(vonage_username.casefold())


def post_load():
    from functools import wraps
    from odoo import http

    # Odoo 15 treats every JSON body as JSON-RPC and rejects it on HTTP routes.
    # Vonage posts plain JSON to our webhooks.
    original = http.Root.get_request

    @wraps(original)
    def get_request(root, httprequest):
        if (httprequest.method == 'POST'
                and httprequest.path.startswith('/vonage/webhook/')
                and httprequest.mimetype == 'application/json'):
            httprequest.get_data(cache=True)
            return http.HttpRequest(httprequest)
        return original(root, httprequest)

    http.Root.get_request = get_request
