"""Backfill Vonage usernames on databases upgraded from 18.0.1.0.0."""

from odoo import api, SUPERUSER_ID

from odoo.addons.connect_vonage import ensure_vonage_usernames


def migrate(cr, version):
    if not version:
        return
    cr.execute("SELECT to_regclass('_connect_user_callflow_legacy')")
    if cr.fetchone()[0]:
        # The 18.0.1.1.0 script copies the real usernames and call flows with
        # their IDs. Backfilling first would create conflicting rows.
        return
    env = api.Environment(cr, SUPERUSER_ID, {})
    ensure_vonage_usernames(env)
