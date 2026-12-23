from odoo import release


def get_system_param(env, key, default=False):
    """Version-safe ir.config_parameter read: Odoo 20 replaced get_param
    with typed accessors (get_str & co)."""
    icp = env["ir.config_parameter"].sudo()
    if release.version_info[0] >= 20:
        return icp.get_str(key) or default
    return icp.get_param(key, default)


def set_system_param(env, key, value):
    """Version-safe ir.config_parameter write (set_param was replaced by
    typed accessors in Odoo 20)."""
    icp = env["ir.config_parameter"].sudo()
    if release.version_info[0] >= 20:
        icp.set_str(key, value)
    else:
        icp.set_param(key, value)
