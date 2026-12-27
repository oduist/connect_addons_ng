import logging

from jinja2 import StrictUndefined, TemplateSyntaxError
from jinja2.sandbox import SandboxedEnvironment
from odoo import api, fields, models, release, tools
from odoo.exceptions import ValidationError
if release.version_info[0] >= 19:
    from odoo.models import Constraint

logger = logging.getLogger(__name__)


class FreeSwitchTemplate(models.Model):
    _name = 'connect.freeswitch.template'
    _description = 'FreeSWITCH XML Template'
    _order = 'key'

    key = fields.Char(required=True, readonly=True, copy=False)
    name = fields.Char(required=True)
    description = fields.Text(readonly=True,
        help='Documents the available Jinja2 context variables for this template')
    section = fields.Selection([
        ('directory', 'Directory'),
        ('dialplan', 'Dialplan'),
        ('configuration', 'Configuration'),
    ], required=True, readonly=True)
    content = fields.Text(required=True)
    default_content = fields.Text(readonly=True)
    is_customized = fields.Boolean(compute='_compute_is_customized', store=True)

    if release.version_info[0] >= 19:
        _key_uniq = Constraint('UNIQUE(key)', 'Template key must be unique!')
    else:
        _sql_constraints = [
            ('key_uniq', 'UNIQUE(key)', 'Template key must be unique!'),
        ]

    @api.model
    def _jinja_environment(self):
        # Connect administrators edit templates but are not system
        # administrators, so templates must not reach Python internals.
        return SandboxedEnvironment(
            autoescape=True,
            undefined=StrictUndefined,
        )

    @api.constrains('content')
    def _check_content(self):
        # FreeSWITCH gets no XML at all from a template that does not compile,
        # which stops every call or registration that uses it.
        environment = self._jinja_environment()
        for rec in self:
            try:
                environment.from_string(rec.content)
            except TemplateSyntaxError as exc:
                raise ValidationError('Template {}, line {}: {}'.format(
                    rec.key, exc.lineno, exc.message)) from exc

    @api.depends('content', 'default_content')
    def _compute_is_customized(self):
        for rec in self:
            rec.is_customized = (rec.content or '') != (rec.default_content or '')

    def write(self, vals):
        # XML upgrades supply both fields. Update the reset target for all
        # records, but only replace content that still matches its old default.
        if 'default_content' in vals and 'content' in vals:
            customized = self.filtered('is_customized')
            if customized:
                super(FreeSwitchTemplate, customized).write(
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
    @api.private
    def render(self, key, context):
        """Look up template by key and render with the given context dict."""
        content = self._get_template_content(key)
        if content is None:
            raise ValueError("FreeSWITCH template '{}' not found".format(key))
        tmpl = self._jinja_environment().from_string(content)
        return tmpl.render(**context)
