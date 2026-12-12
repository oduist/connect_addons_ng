from . import models
from . import controllers

import logging
import re

from odoo import fields

_logger = logging.getLogger(__name__)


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


def post_init_hook(env):
    try:
        module = env['ir.module.module'].search(
            [('name', '=', 'connect_vonage')], limit=1)
        if module:
            module.write({'create_date': fields.Datetime.now()})
        env['oduist.license'].update_license_status(raise_exc=False)
    except Exception as e:
        _logger.error('Error in post_init_hook: %s', str(e))
