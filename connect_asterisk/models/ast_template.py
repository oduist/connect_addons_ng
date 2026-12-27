# -*- coding: utf-8 -*-
import logging
import re

import jinja2
from jinja2.sandbox import SandboxedEnvironment

from odoo import api, fields, models, release, tools
if release.version_info[0] >= 19:
    from odoo.models import Constraint

logger = logging.getLogger(__name__)


def _config_value(value):
    """Keep a value on its own line and out of Asterisk comments."""
    if not isinstance(value, str):
        return value
    return re.sub(r'[\x00-\x1f\x7f]+', ' ', value).replace(';', r'\;')


class AsteriskTemplate(models.Model):
    """Jinja2 snippets of Asterisk configuration rendered for the customer.

    The target market is existing Asterisk installations (FreePBX, Issabel,
    plain Asterisk) — the module never pushes configuration; it renders
    copy-paste / include snippets (pjsip wizard peers, manager.conf user)
    that the administrator applies on the PBX.
    """
    _name = 'connect.asterisk.template'
    _description = 'Asterisk Config Template'
    _order = 'key'

    key = fields.Char(required=True, readonly=True, copy=False)
    name = fields.Char(required=True)
    description = fields.Text(readonly=True,
        help='Documents the available Jinja2 context variables for this template')
    content = fields.Text(required=True)
    default_content = fields.Text(readonly=True)
    is_customized = fields.Boolean(compute='_compute_is_customized', store=True)

    if release.version_info[0] >= 19:
        _key_uniq = Constraint('UNIQUE(key)', 'Template key must be unique!')
    else:
        _sql_constraints = [
            ('key_uniq', 'UNIQUE(key)', 'Template key must be unique!'),
        ]

    @api.depends('content', 'default_content')
    def _compute_is_customized(self):
        for rec in self:
            rec.is_customized = (rec.content or '') != (rec.default_content or '')

    def write(self, vals):
        # XML upgrades refresh both values. Keep edits and update the
        # target of Reset to Default without clobbering the live snippet.
        if 'default_content' in vals and 'content' in vals:
            customized = self.filtered('is_customized')
            if customized:
                super(AsteriskTemplate, customized).write(
                    {key: value for key, value in vals.items() if key != 'content'})
                self = self - customized
                if not self:
                    return True
        result = super().write(vals)
        if 'content' in vals:
            if release.version_info[0] >= 20:
                self.env.transaction.invalidate_ormcache()
            else:
                self.env.registry.clear_cache()
        return result

    def unlink(self):
        if release.version_info[0] >= 20:
            self.env.transaction.invalidate_ormcache()
        else:
            self.env.registry.clear_cache()
        return super().unlink()

    def reset_to_default(self):
        for rec in self:
            rec.content = rec.default_content

    @tools.ormcache('key')
    def _get_template_content(self, key):
        rec = self.sudo().search([('key', '=', key)], limit=1)
        if not rec:
            return None
        return rec.content

    @api.model
    def render(self, key, context):
        """Look up template by key and render with the given context dict."""
        content = self._get_template_content(key)
        if content is None:
            raise ValueError("Asterisk template '{}' not found".format(key))
        # Connect administrators edit templates without server privileges.
        env = SandboxedEnvironment(
            autoescape=False,
            undefined=jinja2.StrictUndefined,
        )
        tmpl = env.from_string(content)
        return tmpl.render(**{key: _config_value(value) for key, value in context.items()})
