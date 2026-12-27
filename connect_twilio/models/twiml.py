# -*- coding: utf-8 -*-
from odoo.addons.connect import compat
import datetime
import hashlib
import json
import inspect
import jinja2
import logging
import random
import time
from urllib.parse import urljoin, urlsplit
from xml.dom.minidom import parseString
from odoo import fields, models, api, release
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.addons.connect.models.settings import debug

from .twilio_api import (
    account_sid, callback_url, message_fallback, read_pages, reload_form, request, require_admin, valid_sid, verified_callbacks,
)

logger = logging.getLogger(__name__)


def pretty_xml(content):
    try:
        dom = parseString(str(content))
        pretty_content = dom.toprettyxml()
        return "\n".join([line for line in pretty_content.splitlines() if line.strip()])
    except Exception as e:
        logger.error('Cannot format TwiML (%s)', type(e).__name__)
        return 'Pretty XML parse error: {}\n{}'.format(e, str(content))


class TwiML(models.Model):
    _name = 'connect.twilio.twiml'
    _description = 'TwiML app'
    _order = 'name'

    sid = fields.Char('SID', readonly=True, copy=False)
    old_sid = fields.Char('Old SID', readonly=True, copy=False,
        help="Previous SID value, used during region migration to reuse existing apps")
    name = fields.Char(required=True)
    description = fields.Text()
    code_type = fields.Selection([
        ('twiml', 'TwiML'),
        ('twipy', 'TwiPy'),
        ('model_method', 'model.method')
    ], help='Type of the language. To call mymodel.render() set mymodel.render as model.method',
        required=True, default='twiml')
    twiml = fields.Text(required=True, string='TwiML',
        default=pretty_xml('<?xml version="1.0" encoding="UTF-8"?><Response><Say>Hello</Say></Response>'))
    twipy = fields.Text('TwiPy')
    model = fields.Char()
    method = fields.Char()
    voice_url = fields.Char(compute='_get_twilio_urls', compute_sudo=True)
    voice_fallback_url = fields.Char(compute='_get_twilio_urls', compute_sudo=True)
    voice_status_url = fields.Char(compute='_get_twilio_urls', compute_sudo=True)
    exten = fields.Many2one('connect.twilio.exten', ondelete='set null', readonly=True, copy=False)
    exten_number = fields.Char(related='exten.number')

    # A linked app is already in service elsewhere. It is never a sync target.
    twilio_linked = fields.Boolean('Linked only', readonly=True, copy=False)
    twilio_account_sid = fields.Char(copy=False, readonly=True, groups='connect.group_admin')
    twilio_app_region = fields.Char('Bound region', copy=False, readonly=True)
    twilio_app_preview = fields.Text('Comparison', copy=False, readonly=True, groups='connect.group_admin')
    twilio_app_revision = fields.Char(copy=False, readonly=True, groups='connect.group_admin')
    twilio_app_checked = fields.Datetime('Last comparison', copy=False, readonly=True, groups='connect.group_admin')
    twilio_manage_sms = fields.Boolean('Route messages through Connect',
        help='Publish the SMS URLs as well. Leave off to preserve the existing messaging routes.')
    twilio_caller_lookup = fields.Selection([
        ('keep', 'Keep current setting'), ('yes', 'Enable'), ('no', 'Disable')],
        default='keep', string='Caller name lookup', help='Twilio can charge for caller name lookup.')
    twilio_public_connect = fields.Selection([
        ('keep', 'Keep current setting'), ('yes', 'Enable'), ('no', 'Disable')],
        default='keep', string='Allow external TwiML apps to connect')

    if release.version_info[0] >= 19:
        _account_app_unique = models.Constraint(
            'UNIQUE(twilio_account_sid, sid)', 'This Twilio application is already linked.')
    else:
        _sql_constraints = [('account_app_unique', 'UNIQUE(twilio_account_sid, sid)',
                             'This Twilio application is already linked.')]

    _binding_fields = frozenset({
        'sid', 'old_sid', 'twilio_linked', 'twilio_account_sid', 'twilio_app_region',
        'twilio_app_revision', 'twilio_app_preview', 'twilio_app_checked',
    })
    _publish_fields = frozenset({'name', 'twilio_manage_sms', 'twilio_caller_lookup', 'twilio_public_connect'})

    def _check_binding(self):
        self.ensure_one()
        account = account_sid(self.env)
        if self.sudo().twilio_account_sid and self.sudo().twilio_account_sid != account:
            raise ValidationError('This application belongs to a different Twilio account.')
        return account

    @api.model
    def _check_remote_app(self, app, sid=None):
        if (not app or app.account_sid != account_sid(self.env) or not valid_sid(app.sid, 'AP')
                or (sid and app.sid != sid)):
            raise ValidationError('Twilio returned an unexpected application or account.')
        return app

    @api.model
    def _fetch_application(self, client, sid, *, allow_missing=False):
        if not valid_sid(sid, 'AP'):
            raise ValidationError('Enter an Application SID starting with AP and 32 hexadecimal digits.')
        app = request('application lookup', client.applications(sid).fetch, allow_missing=allow_missing)
        if app is None and allow_missing:
            return None
        return self._check_remote_app(app, sid)

    def _publication(self):
        self.ensure_one()
        base = 'twiml/%s' % self.id
        fallback = self.env['connect.settings'].get_param('api_fallback_url')
        values = {
            'friendly_name': self.name,
            'voice_url': callback_url(self.env, base), 'voice_method': 'POST',
            'voice_fallback_url': callback_url(self.env, base, base=fallback) if fallback else '',
            'voice_fallback_method': 'POST',
            'status_callback': callback_url(self.env, 'callstatus'), 'status_callback_method': 'POST',
        }
        if self.twilio_manage_sms:
            sms_backup = message_fallback(self.env)
            values.update(
                sms_url=callback_url(self.env, 'message'), sms_method='POST',
                sms_fallback_url=callback_url(self.env, 'message', base=sms_backup) if sms_backup else '',
                sms_fallback_method='POST', message_status_callback=callback_url(self.env, 'message_status'))
        for field, mode in [('voice_caller_id_lookup', self.twilio_caller_lookup),
                            ('public_application_connect_enabled', self.twilio_public_connect)]:
            if mode and mode != 'keep':
                values[field] = mode == 'yes'
        return values

    def _compare(self, remote):
        wanted = self._publication()
        current = {key: getattr(remote, key, None) for key in wanted}
        # Only the change detector sees the complete remote URLs. They may
        # contain secrets in the authority, path or query.
        digest = hashlib.sha256(json.dumps(
            [remote.account_sid, remote.sid, current, wanted], sort_keys=True, default=str
        ).encode()).hexdigest()
        lines = []
        for field, value in wanted.items():
            previous = current[field]
            if previous == value or (previous is None and value == ''):
                continue
            if field.endswith(('_url', '_callback')):
                # Even paths may contain authentication material.
                try:
                    previous = urlsplit(previous or '').hostname
                except ValueError:
                    previous = 'invalid URL'
            lines.append('%s   %s → %s' % (field, previous if previous is not None else '—', value or '—'))
        return digest, '\n'.join(lines) or 'No changes to the selected settings.'

    def _bind(self, app):
        vals = {'sid': app.sid, 'twilio_account_sid': app.account_sid, 'twilio_linked': False,
                'twilio_app_region': self.env['connect.settings'].get_param('twilio_region'),
                'twilio_app_revision': False, 'twilio_app_preview': False, 'twilio_app_checked': False}
        if self.sid and self.sid != app.sid:
            vals['old_sid'] = self.sid
        # Storing an API response must never trigger the auto-sync hook.
        super(TwiML, self).write(vals)

    @api.model_create_multi
    def create(self, vals_list):
        if self.env.context.get('install_mode') and self.env.su:
            return super().create(vals_list)
        if (any(self._binding_fields.intersection(vals) for vals in vals_list)
                or any(self.env.context.get('default_' + key) for key in self._binding_fields)):
            raise AccessError('Use Link Application to select an existing Twilio SID.')
        records = super().create(vals_list)
        settings = self.env['connect.settings']
        if (not self.env.context.get('twilio_local_draft') and settings.get_param('twilio_auto_sync')
                and settings.get_param('account_sid')):
            client = settings.get_client()
            for rec in records:
                rec.create_twilio_app(client)
        return records

    def write(self, vals):
        if self._binding_fields.intersection(vals):
            raise AccessError('Use the Twilio application actions to change a binding.')
        if not self._publish_fields.intersection(vals):
            return super().write(vals)
        result = super().write(dict(vals, twilio_app_revision=False, twilio_app_preview=False,
                                    twilio_app_checked=False))
        settings = self.env['connect.settings']
        managed = self.filtered(lambda rec: rec.sid and not rec.twilio_linked)
        if managed and settings.get_param('twilio_auto_sync'):
            client = settings.get_client()
            for rec in managed:
                rec.update_twilio_app(client)
        return result

    def create_twilio_app(self, client):
        self.ensure_one()
        require_admin(self)
        self._check_binding()
        if self.sid:
            raise ValidationError('This application already has a Twilio SID.')
        verified_callbacks(self.env)
        app = request('application creation', client.applications.create, **self._publication())
        self._bind(self._check_remote_app(app))
        return app

    def update_twilio_app(self, client):
        self.ensure_one()
        require_admin(self)
        self._check_binding()
        if self.twilio_linked:
            raise ValidationError('Preview and explicitly publish the linked application first.')
        if not self.sid:
            return self.create_twilio_app(client)
        remote = self._fetch_application(client, self.sid, allow_missing=True)
        if not remote and self.old_sid:
            remote = self._fetch_application(client, self.old_sid, allow_missing=True)
        if not remote:
            # A missing SID is not evidence that creating a duplicate is safe.
            region = self.env['connect.settings'].get_param('twilio_region')
            if not self.twilio_app_region or self.twilio_app_region == region:
                raise UserError('Application not found. Check the account and region before detaching its SID.')
            verified_callbacks(self.env)
            app = request('regional application creation', client.applications.create, **self._publication())
            self._bind(self._check_remote_app(app))
            return app
        return self._publish_existing(client, remote)

    def _publish_existing(self, client, remote):
        verified_callbacks(self.env)
        wanted = self._publication()
        if any(getattr(remote, key, None) != value and not (value == '' and not getattr(remote, key, None))
               for key, value in wanted.items()):
            result = request('application update', client.applications(remote.sid).update, **wanted)
            self._check_remote_app(result, remote.sid)
        else:
            result = remote
        self._bind(result)
        return result

    @api.model
    def sync(self):
        require_admin(self)
        settings = self.env['connect.settings'].search([], limit=1)
        return settings.action_twilio_list_apps()

    def action_twilio_compare(self):
        self.ensure_one()
        require_admin(self)
        self._check_binding()
        client = self.env['connect.settings'].get_client()
        remote = self._fetch_application(client, self.sid)
        revision, report = self._compare(remote)
        super(TwiML, self).write({'twilio_app_revision': revision, 'twilio_app_preview': report,
                                  'twilio_app_checked': fields.Datetime.now()})
        return reload_form()

    def action_twilio_publish(self):
        self.ensure_one()
        require_admin(self)
        self._check_binding()
        client = self.env['connect.settings'].get_client()
        if not self.sid:
            self.create_twilio_app(client)
        else:
            remote = self._fetch_application(client, self.sid)
            if self.twilio_app_revision != self._compare(remote)[0]:
                raise UserError('Review the current Twilio settings again before publishing.')
            self._publish_existing(client, remote)
        return reload_form()

    def _check_unused(self):
        for model, field in (
            ('connect.twilio.domain', 'application'), ('connect.user', 'application'),
            ('connect.twilio.number', 'twiml'), ('connect.whatsapp_sender', 'voice_application'),
            ('connect.twilio.queue', 'wait_app'), ('connect.twilio.queue', 'connect_app'),
            ('connect.twilio.queue', 'disconnect_app'), ('connect.twilio.queue', 'timeout_app'),
            ('connect.twilio.queue', 'overflow_app'), ('connect.twilio.queue', 'exit_app'),
        ):
            if compat.search_count(self.env[model].sudo().with_context(active_test=False), [(field, '=', self.id)], limit=1):
                raise UserError('This application is still used by %s.' % self.env[model]._description)
        # Record rules must not hide a trunk that still routes calls here.
        if compat.search_count(self.env['connect.twilio.byoc.route'].sudo(), [
                ('application_id', '=', self.id), ('state', '!=', 'removed')], limit=1):
            raise UserError('This application is still used by a BYOC trunk.')
        if self.exten or self.env.ref('connect_twilio.domain_route_call', raise_if_not_found=False) == self:
            raise UserError('This application is required for routing.')

    def action_twilio_detach(self):
        self.ensure_one()
        require_admin(self)
        self._check_unused()
        super(TwiML, self).write({
            'sid': False, 'old_sid': False, 'twilio_account_sid': False,
            'twilio_app_region': False, 'twilio_linked': True, 'twilio_app_revision': False,
            'twilio_app_preview': False, 'twilio_app_checked': False,
        })
        return reload_form()

    def action_twilio_delete_application(self):
        self.ensure_one()
        require_admin(self, 'unlink')
        if self.twilio_linked or not self.sid:
            raise UserError('Only managed applications can be deleted from Twilio.')
        self._check_binding()
        self._check_unused()
        client = self.env['connect.settings'].get_client()
        remote = self._fetch_application(client, self.sid)
        if self.twilio_app_revision != self._compare(remote)[0]:
            raise UserError('Review the current Twilio settings again before deletion.')
        numbers = read_pages(client.incoming_phone_numbers, 'number dependencies')
        if any(number.account_sid != account_sid(self.env) or
               self.sid in (number.voice_application_sid, number.sms_application_sid) for number in numbers):
            raise UserError('A Twilio number still uses this application.')
        if not request('application removal', client.applications(self.sid).delete):
            raise UserError('Twilio did not confirm application deletion.')
        return self.action_twilio_detach()

    @api.ondelete(at_uninstall=False)
    def _unlink_if_bound(self):
        if self.filtered(lambda app: app.sid and not app.twilio_linked):
            raise UserError('Detach the application or explicitly delete it from Twilio first.')
        for app in self:
            app._check_unused()

    def _get_twilio_urls(self):
        api_url = (self.env['connect.settings'].get_param('api_url') or '').rstrip('/') + '/'
        fallback_url = self.env['connect.settings'].get_param('api_fallback_url')
        edge = self.env['connect.settings'].get_param('twilio_edge') or 'ashburn'
        for rec in self:
            if not rec.id:
                rec.voice_status_url = rec.voice_url = rec.voice_fallback_url = False
                continue
            rec.voice_status_url = urljoin(api_url, 'twilio/webhook/callstatus#e={}'.format(edge))
            rec.voice_url = urljoin(api_url, 'twilio/webhook/twiml/{}#e={}'.format(rec.id, edge))
            if fallback_url:
                rec.voice_fallback_url = urljoin(fallback_url.rstrip('/') + '/', 'twilio/webhook/twiml/{}#e={}'.format(rec.id, edge))
            else:
                rec.voice_fallback_url = ''

    def _model_handler(self):
        self.ensure_one()
        name = self.method or ''
        if self.model not in self.env or not name.isidentifier() or name.startswith('_'):
            raise ValidationError('Choose a public TwiML routing method.')
        handler = getattr(self.env[self.model], name, None)
        if not callable(handler) or getattr(handler, '_api_private', False):
            raise ValidationError('Choose a public TwiML routing method.')
        try:
            signature = inspect.signature(handler)
            signature.bind(request={}, params={})
        except (TypeError, ValueError):
            raise ValidationError('The routing method must accept request and params.') from None
        if not {'request', 'params'}.issubset(signature.parameters):
            raise ValidationError('The routing method must declare request and params explicitly.')
        return handler

    @api.constrains('code_type', 'model', 'method', 'twipy')
    def _check_syntax(self):
        for rec in self:
            if rec.code_type == 'model_method':
                rec._model_handler()
            if rec.code_type == 'twipy' and rec.twipy:
                try:
                    compile(rec.twipy, '<TwiPy>', 'exec')
                except SyntaxError as exc:
                    raise ValidationError('Check the TwiPy syntax at line %s.' % exc.lineno) from None

    def render(self, request=None, params=None):
        # Copy into fresh dicts: the previous {} defaults were shared
        # module-level objects that these methods mutated in place
        # (params.update / request.update), bleeding state across requests.
        request = dict(request or {})
        params = dict(params or {})
        self.ensure_one()
        if self.twilio_linked:
            return '<Response><Reject/></Response>'
        self = self.sudo()
        api_url_check = self.env['connect.settings'].check_api_url()
        if api_url_check:
            return '<Response><Say>{}</Say></Response>'.format(api_url_check)
        self.ensure_one()
        api_url = self.env['connect.settings'].sudo().get_param('api_url')
        edge = self.env['connect.settings'].sudo().get_param('twilio_edge')
        recording_voice_status_url = urljoin(api_url, 'twilio/webhook/recordingstatus#e={}&rp=ct,rt,5xx&rc=2'.format(edge))
        call_voice_status_url = urljoin(api_url, 'twilio/webhook/callstatus#e={}'.format(edge))
        params.update({
            'recording_voice_status_url': recording_voice_status_url,
            'call_voice_status_url': call_voice_status_url,
        })
        if self.code_type == 'twiml':
            res = self.render_twiml(request=request, params=params)
        elif self.code_type == 'twipy':
            res = self.render_python(request=request, params=params)
        elif self.code_type == 'model_method':
            res = str(self._model_handler()(request=request, params=params))
        debug(self, 'Rendered TwiML application %s' % self.id)
        return res

    def render_twiml(self, request=None, params=None):
        # Caller names, SIP headers and recognized speech are untrusted. Escape
        # them so they cannot break the XML or add TwiML verbs.
        environment = jinja2.Environment(autoescape=True)
        template = environment.from_string(self.twiml)
        # Merge into a local dict instead of mutating the caller's request.
        ctx = dict(request or {})
        ctx.update(params or {})
        res = template.render(**ctx)
        return res

    def render_python(self, request=None, params=None):
        import twilio
        request = dict(request or {})
        params = dict(params or {})
        try:
            # One namespace, as in a module. With separate locals a function
            # defined in the script cannot see its imports or the request.
            exec(self.twipy, {
                'logger': logger,
                'request': request,
                'params': params,
                'twilio': twilio,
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
            return self.twiml
        except Exception as e:
            logger.error('TwiML application %s failed (%s)', self.id, type(e).__name__)
            raise ValidationError('The TwiML application failed. Check its Python code.') from None

    def create_extension(self):
        self.ensure_one()
        if self.twilio_linked:
            raise UserError('Publish the local route before assigning an extension.')
        return self.env['connect.twilio.exten'].create_extension(self, self._name)

    @api.onchange('code_type')
    def _set_default_twipy_code(self):
        if self.code_type == 'twipy' and not self.twipy:
            self.twipy = """from twilio.twiml.voice_response import VoiceResponse, Dial, Gather, Say, Hangup

# datetime: Python datetime library.
# logger: logger - logger.info('test')
# random: Python random library.
# request: request - dict, call data from the Twilio request.
# params: params - dict, additional params set by the request handler.
# time: Python time library.
# twilio: twilio - Twilio python library.
# self: curreny TwiPy recordset.

response = VoiceResponse()
user_name = self.env.user.name
response.say('Welcome {} to the world of Connect!'.format(user_name))
self.twiml = response
"""


class Settings(models.Model):
    _inherit = 'connect.settings'

    twilio_app_filter = fields.Char('Exact application name', groups='connect.group_admin')
    twilio_app_inventory = fields.Text('Twilio applications', readonly=True, copy=False, groups='connect.group_admin')
    twilio_app_sid = fields.Char('Application SID to link', copy=False, groups='connect.group_admin')

    def action_twilio_list_apps(self):
        self.ensure_one()
        require_admin(self)
        apps = self.env['connect.twilio.twiml']
        options = {'limit': 201, 'page_size': 50}
        if self.twilio_app_filter:
            options['friendly_name'] = self.twilio_app_filter.strip()
        # SDK list completes pagination before any local change, including
        # replacement of the previous report.
        found = request('application list', self.get_client().applications.list, **options)
        current = {row.sid: row for row in apps.search([('sid', 'in', [app.sid for app in found])])}
        lines = []
        for app in found[:200]:
            apps._check_remote_app(app)
            local = current.get(app.sid)
            state = ('Linked' if local.twilio_linked else 'Managed') if local else 'Available'
            name = ' '.join((app.friendly_name or '').split())
            lines.append('%s   %s   %s' % (app.sid, name, state))
        if len(found) > 200:
            lines.append('More than 200 results. Filter by exact name or link directly by SID.')
        self.twilio_app_inventory = '\n'.join(lines) or 'No matching applications.'
        return True

    def action_twilio_link_app(self):
        self.ensure_one()
        require_admin(self)
        apps = self.env['connect.twilio.twiml']
        sid = (self.twilio_app_sid or '').strip()
        app = apps._fetch_application(self.get_client(), sid)
        existing = apps.search([('sid', '=', sid)], limit=2)
        if len(existing) > 1:
            raise ValidationError('Several local applications already use this SID.')
        if existing:
            existing._check_binding()
        else:
            # Go directly to the ORM create. Linking an external object is
            # local even on an installation with automatic sync enabled.
            existing = super(TwiML, apps).create({
                'sid': sid, 'twilio_linked': True, 'twilio_account_sid': app.account_sid,
                'twilio_app_region': self.twilio_region, 'name': app.friendly_name or sid,
                'twiml': '<Response><Reject/></Response>',
            })
        self.twilio_app_sid = False
        return {'type': 'ir.actions.act_window', 'res_model': apps._name, 'view_mode': 'form',
                'res_id': existing.id, 'target': 'current'}
