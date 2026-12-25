from odoo import SUPERUSER_ID, api


def install_environment(env_or_cr, registry=None):
    """Odoo 15 and 16 pass a cursor and registry; newer versions pass an environment."""
    if registry is not None:
        return api.Environment(env_or_cr, SUPERUSER_ID, {})
    return env_or_cr
