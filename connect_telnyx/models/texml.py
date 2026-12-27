# -*- coding: utf-8 -*-
from odoo.addons.connect import compat
import datetime
from jinja2.sandbox import SandboxedEnvironment
import logging
import random
import time
from urllib.parse import urlsplit
from odoo import fields, models, api
from odoo.exceptions import AccessError, ValidationError
from .utils import callback_url
from odoo.addons.connect.models.settings import debug

from .texml_response import pretty_xml

logger = logging.getLogger(__name__)


class TeXMLApp(models.Model):
    _name = 'connect.telnyx.texml'
    _description = 'TeXML app'
    _order = 'name'

    sid = fields.Char('SID', readonly=True, copy=False)
    name = fields.Char(required=True)
    description = fields.Text()
    code_type = fields.Selection([
        ('texml', 'TeXML'),
        ('texpy', 'TeXPy'),
        ('model_method', 'model.method')
    ], help='Type of the language. To call mymodel._render() set mymodel.render as model.method',
        required=True, default='texml')
    texml = fields.Text(required=True, string='TeXML',
        default=pretty_xml('<?xml version="1.0" encoding="UTF-8"?><Response><Say>Hello</Say></Response>'))
    texpy = fields.Text('TeXPy', groups='connect.group_admin')
    model = fields.Char(groups='connect.group_admin')
    method = fields.Char(groups='connect.group_admin')
    voice_url = fields.Char(compute='_get_telnyx_urls', compute_sudo=True)
    voice_fallback_url = fields.Char(compute='_get_telnyx_urls', compute_sudo=True)
    voice_status_url = fields.Char(compute='_get_telnyx_urls', compute_sudo=True)
    exten = fields.Many2one('connect.telnyx.exten', ondelete='set null', readonly=True, copy=False)
    exten_number = fields.Char(related='exten.number')

    @api.model
    def _search(self, args, *extra, **options):
        # Odoo ignores field groups in search conditions before 17. Without this check
        # an employee could guess the script or handler of an application.
        if not self.env.su:
            names = {leaf[0].split('.')[0] for leaf in args or [] if isinstance(leaf, (list, tuple))}
            self.check_field_access_rights('read', [name for name in names if name in self._fields])
        return super()._search(args, *extra, **options)

    @api.constrains('sid')
    def _check_sid_owner(self):
        for app in self.sudo().filtered('sid'):
            if compat.search_count(self.sudo(), [('sid', '=', app.sid), ('id', '!=', app.id)], limit=1):
                raise ValidationError('This Telnyx application already has a route. Use another name.')

    def _texml_app_params(self):
        self.ensure_one()
        params = {
            'friendly_name': self.name,
            'voice_url': self.voice_url,
            'voice_fallback_url': self.voice_fallback_url or '',
            'voice_method': 'post',
            'status_callback': self.voice_status_url,
            'status_callback_method': 'post',
        }
        # Without an outbound voice profile Telnyx rejects every call this
        # application places towards the PSTN.
        profile_id = self.env[
            'connect.settings']._ensure_telnyx_outbound_voice_profile()
        if profile_id:
            params['outbound'] = {'outbound_voice_profile_id': profile_id}
        return params

    def _find_telnyx_app_by_name(self, client):
        """Return the remote TeXML app matching this record's friendly_name."""
        self.ensure_one()
        for app in client.texml_applications.list():
            if getattr(app, 'friendly_name', None) == self.name:
                return app
        return None

    def _create_telnyx_app(self, client):
        self.ensure_one()
        self.env['connect.settings']._telnyx_check_binding()
        try:
            application = client.texml_applications.create(
                **self._texml_app_params())
        except Exception as e:
            # A TeXML app with this friendly_name may already exist on the
            # account (e.g. created by a previous database at this address).
            # Adopt it instead of aborting the whole sync.
            if 'already in use' not in str(e) and '10015' not in str(e):
                raise
            existing = self._find_telnyx_app_by_name(client)
            if not existing:
                raise
            # Another live database can share the account. Never redirect its calls here.
            remote = urlsplit(getattr(existing, 'voice_url', None) or '')
            if remote.netloc and remote.netloc.lower() != urlsplit(self.voice_url).netloc.lower():
                raise ValidationError(
                    'The Telnyx application "%s" sends its calls to %s. Rename it in that '
                    'database, or in Telnyx if the database is no longer used. You can also '
                    'use another name in this database.' % (self.name, remote.hostname)) from e
            self.with_context(skip_telnyx_sync=True).write({'sid': existing.id})
            debug(self, 'Adopted existing TeXML app {} ({}).'.format(
                self.name, existing.id))
            return self._update_telnyx_app(client)
        self.with_context(skip_telnyx_sync=True).write({'sid': application.data.id})
        debug(self, 'Created TeXML app {} in Telnyx.'.format(self.name))
        return application.data

    def _check_executable_author(self, vals):
        if self.env.su or self.env.user.has_group('base.group_system'):
            return
        if (vals.get('texpy') or vals.get('code_type') in ('texpy', 'model_method')
                or vals.get('model') or vals.get('method')):
            raise AccessError(
                'Only Settings administrators can configure executable TeXML applications.')

    @api.model_create_multi
    def create(self, vals_list):
        # Check the requesting user before the ORM runs constraints in sudo.
        defaults = self.default_get(['code_type', 'texpy', 'model', 'method'])
        for vals in vals_list:
            self._check_executable_author({**defaults, **vals})
        if self.env.context.get('install_mode') == True:
            return super().create(vals_list)
        client = self.env['connect.settings']._get_telnyx_client()
        records = super().create(vals_list)
        for rec in records:
            rec._create_telnyx_app(client)
        return records

    def write(self, vals):
        self._check_executable_author(vals)
        res = super().write(vals)
        # Telnyx stores only the callback URLs. TeXPy rewrites `texml` on every
        # rendered call, which must not wait for a carrier update. Nor does
        # an extension change anything at the carrier.
        if not set(vals) - {'texml', 'texpy', 'description', 'exten'}:
            return res
        if not self.env["connect.settings"].get_param("telnyx_auto_sync"):
            return res
        if self.env.context.get('skip_telnyx_sync'):
            return res
        client = self.env['connect.settings']._get_telnyx_client()
        for rec in self:
            if rec.sid:
                rec._update_telnyx_app(client)
        return res

    def _update_telnyx_app(self, client):
        self.ensure_one()
        self.env['connect.settings']._telnyx_check_binding()
        self._check_sid_owner()
        if self.sid:
            try:
                application = client.texml_applications.update(
                    self.sid, **self._texml_app_params())
                debug(self, 'TeXML app {} updated.'.format(self.name))
                return application.data
            except Exception as e:
                if getattr(e, 'status_code', None) == 404:
                    debug(self, 'TeXML app {} not found by sid {}, creating new app.'.format(
                        self.name, self.sid))
                    return self._create_telnyx_app(client)
                else:
                    raise
        else:
            debug(self, 'No current SID for TeXML app {}, creating new app.'.format(self.name))
            return self._create_telnyx_app(client)

    @api.ondelete(at_uninstall=False)
    def _check_domain_application(self):
        if compat.search_count(self.env['connect.telnyx.domain'].sudo(), [('application', 'in', self.ids)], limit=1):
            raise ValidationError('Assign a different application to the SIP domain before deleting this one.')

    def unlink(self):
        if not self.env["connect.settings"].get_param("telnyx_auto_sync"):
            return super().unlink()
        self.env['connect.settings']._telnyx_check_binding()
        client = self.env['connect.settings']._get_telnyx_client()
        self._check_sid_owner()
        targets = [(rec.sid, rec.name) for rec in self if rec.sid]
        # Let Odoo check permissions, ondelete hooks and all references first.
        result = super().unlink()
        for sid, name in targets:
            try:
                client.texml_applications.delete(sid)
            except Exception as e:
                if getattr(e, 'status_code', None) != 404:
                    raise
                logger.warning('Cannot delete app %s in Telnyx, not found', name)
        return result

    @api.model
    def sync(self):
        self.env['connect.settings']._telnyx_require_admin()
        client = self.env['connect.settings']._get_telnyx_client()
        for rec in self.search([]):
            rec._update_telnyx_app(client)
        # SIP-only accounts need this app even when number sync has no rows.
        self.env['connect.telnyx.number'].get_number_app()

    def _get_telnyx_urls(self):
        api_url = self.env['connect.settings'].get_param('api_url')
        fallback_url = self.env['connect.settings'].get_param('api_fallback_url')
        for rec in self:
            rec.voice_status_url = callback_url(api_url, 'telnyx/webhook/callstatus')
            rec.voice_url = callback_url(api_url, 'telnyx/webhook/texml/{}'.format(rec.id))
            if fallback_url:
                rec.voice_fallback_url = callback_url(fallback_url, 'telnyx/webhook/texml/{}'.format(rec.id))
            else:
                rec.voice_fallback_url = ''

    @api.constrains('texpy', 'code_type', 'model', 'method')
    def _check_syntax(self):
        for rec in self:
            if rec.code_type == 'texpy' and rec.texpy:
                rec._render()

    def _render(self, request=None, params=None):
        # Copy into fresh dicts so shared defaults are never mutated
        # across requests.
        request = dict(request or {})
        params = dict(params or {})
        self = self.sudo()
        api_url_check = self.env['connect.settings'].check_api_url()
        if api_url_check:
            return self.env[
                'connect.settings']._telnyx_apply_system_voice(
                    '<Response><Say>{}</Say></Response>'.format(api_url_check))
        self.ensure_one()
        api_url = self.env['connect.settings'].sudo().get_param('api_url')
        recording_voice_status_url = callback_url(api_url, 'telnyx/webhook/recordingstatus')
        call_voice_status_url = callback_url(api_url, 'telnyx/webhook/callstatus')
        params.update({
            'recording_voice_status_url': recording_voice_status_url,
            'call_voice_status_url': call_voice_status_url,
        })
        if self.code_type == 'texml':
            res = self._render_texml(request=request, params=params)
        elif self.code_type == 'texpy':
            res = self._render_python(request=request, params=params)
        elif self.code_type == 'model_method':
            # Existing TeXML applications store the public 19.0 method name.
            method = self.method
            if self.model in ('connect.telnyx.domain', 'connect.telnyx.number') and method == 'route_call':
                method = '_route_call'
            res = str(getattr(self.env[self.model], method)(request=request, params=params))
        res = self.env[
            'connect.settings'].sudo()._telnyx_apply_system_voice(res)
        debug(self, 'TeXML render result: %s' % pretty_xml(res))
        return res

    def _render_texml(self, request=None, params=None):
        # Webhook values such as the caller name are untrusted XML text.
        environment = SandboxedEnvironment(autoescape=True)
        template = environment.from_string(self.texml)
        # Merge into a local dict instead of mutating the caller's request.
        ctx = dict(request or {})
        ctx.update(params or {})
        res = template.render(**ctx)
        return res

    def _render_python(self, request=None, params=None):
        from . import texml_response
        request = dict(request or {})
        params = dict(params or {})
        try:
            # One namespace, as in a module. With separate locals a function
            # defined in the script cannot see its imports or the request.
            exec(self.texpy, {
                'logger': logger,
                'request': request,
                'params': params,
                'texml': texml_response,
                'user': self.env.user,
                'context': self.env.context,
                'env': self.env,
                'rec': self,
                'self': self,
                'pretty_xml': pretty_xml,
                'random': random,
                'datetime': datetime,
                'time': time,
            })
            return self.texml
        except Exception as e:
            logger.exception('TeXML render error:')
            raise ValidationError(str(e))

    def create_extension(self):
        self.ensure_one()
        return self.env['connect.telnyx.exten'].create_extension(self, self._name)

    @api.onchange('code_type')
    def _set_default_texpy_code(self):
        if self.code_type == 'texpy' and not self.texpy:
            self.texpy = """from odoo.addons.connect_telnyx.models.texml_response import VoiceResponse, Dial, Gather

# datetime: Python datetime library.
# logger: logger - logger.info('test')
# random: Python random library.
# request: request - dict, call data from the Telnyx request.
# params: params - dict, additional params set by the request handler.
# time: Python time library.
# texml: texml - the connect_telnyx TeXML builder module.
# self: current TeXPy recordset.

response = VoiceResponse()
user_name = self.env.user.name
response.say('Welcome {} to the world of Connect!'.format(user_name))
self.texml = response
"""
