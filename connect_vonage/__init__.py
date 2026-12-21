from . import models
from . import controllers

import re


def ensure_vonage_usernames(env):
    """Backfill provider-safe usernames and restore the required constraint."""
    users = env['connect.user'].sudo().with_context(active_test=False).search(
        [], order='id')
    used = {
        user.username.casefold()
        for user in users
        if user.username
    }
    for user in users.filtered(lambda rec: not rec.username):
        base = re.sub(r'[^A-Za-z0-9]', '', user.user.login or '')
        base = base or 'user{}'.format(user.user.id or user.id)
        username = base
        suffix = 1
        while username.casefold() in used:
            suffix += 1
            username = '{}{}'.format(base, suffix)
        user.with_context(skip_sync=True).write({'username': username})
        used.add(username.casefold())

    users.flush_recordset(['username'])
    env.cr.execute(
        'ALTER TABLE connect_user ALTER COLUMN username SET NOT NULL')
