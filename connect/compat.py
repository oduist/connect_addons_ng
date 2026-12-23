"""Odoo series differences at ORM boundaries."""
import base64

from odoo import release

if release.version_info[0] >= 20:
    from odoo.tools.binary import BinaryBytes


def binary_value(data):
    """Wrap raw bytes for a Binary field without changing transport encoding."""
    if release.version_info[0] >= 20:
        return BinaryBytes(data)
    return base64.b64encode(data)


def binary_content(value, *, validate=False):
    """Read raw bytes from a Binary field."""
    if release.version_info[0] >= 20:
        return value.content
    return base64.b64decode(value, validate=validate)


def binary_base64(value):
    """Encode a Binary field once for a JSON payload."""
    if not value:
        return ''
    if release.version_info[0] >= 20:
        return value.to_base64()
    return value.decode('ascii')


def invalidate_read_access(env, *models):
    """Clear Odoo 20's per-user read decisions in every context of this transaction."""
    if release.version_info[0] >= 20:
        for model in models:
            env.transaction.invalidate_access_cache(model)
