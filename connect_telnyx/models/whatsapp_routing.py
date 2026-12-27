"""A dedicated TeXML application for external WhatsApp Calling numbers."""
from odoo.addons.connect.compat import check_access
import re
from urllib.parse import quote, urlsplit

from odoo import api, fields, models, tools
from odoo.exceptions import AccessError, UserError, ValidationError
from .utils import callback_url
from odoo.addons.connect.models.call import CALL_END_STATUSES

from .flow_graph import E164
from .whatsapp_call import ADMIN


PRIVATE = 'base.group_no_one'
REVIEW = {'byon_connection', 'byon_checked', 'byon_stamp'}
SETUP = {'number', 'number_id', 'phone_number_id', 'waba_id', 'calling_enabled', 'byon_flow_id'}
CONNECTION = re.compile(r'[1-9][0-9]{0,23}')
REJECT = '<Response><Reject reason="rejected"/></Response>'
HANGUP = '<Response><Hangup/></Response>'
CONFIG = 'Review the dedicated TeXML application, WhatsApp calling route and number assignments.'
UNAVAILABLE = 'Select an external WhatsApp number and a published flow in this company.'
VOICE = 'telnyx/webhook/whatsapp/voice'
STATUS = 'telnyx/webhook/whatsapp/status'


class Sender(models.Model):
    _inherit = 'connect.telnyx.whatsapp_sender'

    byon_flow_id = fields.Many2one(
        'connect.telnyx.callflow', string='Inbound Call Flow', copy=False, groups=ADMIN, ondelete='restrict',
        help='For a WhatsApp number with telephone service outside Telnyx. Publish the flow first.')
    byon_connection = fields.Char('Dedicated connection', copy=False, readonly=True, groups=ADMIN)
    byon_checked = fields.Datetime('Route checked', copy=False, readonly=True, groups=ADMIN)
    byon_stamp = fields.Char(copy=False, readonly=True, groups=PRIVATE)
    byon_voice_url = fields.Char('Voice URL (POST)', compute='_compute_byon_route', groups=ADMIN)
    byon_status_url = fields.Char('Status URL (POST)', compute='_compute_byon_route', groups=ADMIN)
    byon_status = fields.Selection(
        [('off', 'Not configured'), ('paused', 'Paused'), ('active', 'Active'), ('review', 'Check again')],
        string='Inbound WhatsApp', compute='_compute_byon_route', groups=ADMIN)

    @api.model_create_multi
    def create(self, vals_list):
        if (any(REVIEW.intersection(vals) for vals in vals_list)
                or any('default_' + key in self.env.context for key in REVIEW)):
            raise AccessError(CONFIG)
        return super().create(vals_list)

    def _require_route_owner(self):
        if not self.env.su and any(
                row.byon_flow_id.designer_company_id != self.env.company
                for row in self.sudo().filtered('byon_flow_id')):
            raise AccessError(UNAVAILABLE)

    @api.ondelete(at_uninstall=False)
    def _unlink_owned_route(self):
        self._require_route_owner()

    def write(self, vals):
        if REVIEW.intersection(vals):
            raise AccessError(CONFIG)
        if 'byon_flow_id' in vals:
            self._require_route_owner()
        changed = SETUP.intersection(vals)
        if changed:
            for row in self.sudo().filtered('byon_stamp'):
                if any(row[key].id != vals[key] if key in ('number_id', 'byon_flow_id')
                       else row[key] != (vals[key] or False) for key in changed):
                    row._pause_byon()
        return super().write(vals)

    @api.constrains('byon_flow_id')
    def _check_byon_flow(self):
        for row in self.sudo().filtered('byon_flow_id'):
            flow = row.byon_flow_id
            if (not flow.published_version_id or not flow.designer_company_id
                    or (not self.env.su and flow.designer_company_id != self.env.company)
                    or row.number_id or row._byon_has_did()):
                raise ValidationError(UNAVAILABLE)

    def _byon_has_did(self):
        return self.env['connect.telnyx.number'].sudo().with_context(active_test=False).search_count(
            [('phone_number', '=', self.number)], limit=1)

    def _byon_seal(self, settings, connection):
        self.ensure_one()
        flow = self.byon_flow_id
        version = flow.published_version_id
        company = flow.designer_company_id
        account = settings.get_param('telnyx_account_sid')
        key = settings.get_param('telnyx_public_key')
        if (not connection or not account or not key or not self.calling_enabled or self.number_id
                or not company.active or not version or version.company_id != company
                or version.state != 'published' or version.flow_id != flow
                or not settings.get_param('telnyx_verify_requests') or settings._telnyx_binding_state() != 'ready'
                or not E164.fullmatch(self.number or '') or self._byon_has_did()):
            return False
        return tools.hmac(self.sudo().env, 'connect.telnyx.whatsapp.byon', (
            settings._telnyx_installation_key(), account, key, self.id, self.number, self.phone_number_id,
            self.waba_id, connection, company.id, flow.id))

    @api.depends('byon_flow_id', 'byon_flow_id.published_version_id', 'byon_stamp', 'byon_connection',
                 'number_id', 'number', 'calling_enabled', 'phone_number_id', 'waba_id')
    def _compute_byon_route(self):
        settings = self.env['connect.settings'].sudo()
        base = (settings.get_param('api_url') or '').rstrip('/') + '/'
        for row in self:
            row.byon_voice_url = callback_url(base, VOICE)
            row.byon_status_url = callback_url(base, STATUS)
            sender = row.sudo()
            if not sender.byon_flow_id:
                row.byon_status = 'off'
            elif not sender.byon_stamp:
                row.byon_status = 'paused'
            elif sender.byon_stamp == sender._byon_seal(settings, sender.byon_connection):
                row.byon_status = 'active'
            else:
                row.byon_status = 'review'

    def _byon_admin(self):
        self.ensure_one()
        check_access(self, 'write')
        self.env['connect.settings']._telnyx_require_admin()
        company = self.sudo().byon_flow_id.designer_company_id
        if not company or company != self.env.company:
            raise AccessError(UNAVAILABLE)

    def _pause_byon(self):
        super(Sender, self.sudo()).write({'byon_stamp': False, 'byon_connection': False, 'byon_checked': False})

    def action_pause_byon(self):
        self._byon_admin()
        self._pause_byon()
        return True

    def _byon_review(self, settings):
        """Read only. A routing update accepted by Telnyx may not have propagated."""
        if (self.number_id or not self.calling_enabled or not E164.fullmatch(self.number or '')
                or not self.byon_flow_id.published_version_id or self._byon_has_did()):
            raise UserError(UNAVAILABLE)
        settings._telnyx_check_binding()
        if (not settings.get_param('telnyx_verify_requests') or not settings.get_param('telnyx_public_key')
                or urlsplit(self.byon_voice_url).scheme != 'https'
                or not urlsplit(self.byon_voice_url).hostname
                or not settings.get_param('telnyx_account_sid')):
            raise UserError(CONFIG)
        settings._telnyx_identity()
        if not self._calling_status():
            raise UserError(CONFIG)

        def fetch(path, **kw):
            result = settings._telnyx_api_request('GET', path, timeout=6, **kw)
            if not isinstance(result, dict) or result.get('errors'):
                raise UserError(CONFIG)
            return result

        path = 'whatsapp/phone_numbers/%s/calling_routing' % quote(self.number, safe='')
        data = fetch(path).get('data')
        if (not isinstance(data, dict) or data.get('record_type') != 'whatsapp_calling_routing'
                or data.get('phone_number') != self.number or not isinstance(data.get('connection_id'), str)
                or not CONNECTION.fullmatch(data['connection_id'])):
            raise UserError(CONFIG)
        connection = data['connection_id']
        app = fetch('texml_applications/' + connection).get('data')
        if (not isinstance(app, dict) or app.get('id') != connection or app.get('active') is not True
                or app.get('voice_url') != self.byon_voice_url or app.get('status_callback') != self.byon_status_url
                or app.get('voice_method') != 'post' or app.get('status_callback_method') != 'post'
                or app.get('voice_fallback_url') or not isinstance(app.get('inbound'), dict)
                or app['inbound'].get('sip_subdomain')):
            raise UserError(CONFIG)
        # The number filter requires digits only. A '+' silently returns no matches.
        for key, value in [('phone_number', self.number[1:]), ('connection_id', connection)]:
            response = fetch('phone_numbers', params={'filter[%s]' % key: value, 'page[size]': 1})
            meta = response.get('meta')
            if (not isinstance(meta, dict) or type(meta.get('total_results')) is not int
                    or meta['total_results'] != 0 or response.get('data') != []):
                raise UserError(CONFIG)
        return connection

    def action_check_byon(self):
        self._byon_admin()
        settings = self.env['connect.settings'].sudo()
        self._pause_byon()
        try:
            connection = self._byon_review(settings)
            seal = self._byon_seal(settings, connection)
            if not seal:
                raise UserError(CONFIG)
        except UserError:
            return {'type': 'ir.actions.client', 'tag': 'display_notification', 'params': {
                'title': 'Inbound WhatsApp paused', 'type': 'warning', 'message': CONFIG,
                'sticky': True, 'next': {'type': 'ir.actions.act_window_close'}}}
        super(Sender, self.sudo()).write({
            'byon_stamp': seal, 'byon_connection': connection, 'byon_checked': fields.Datetime.now()})
        return True

    @api.model
    def _byon_event(self, params, *, progress):
        """Classify only this dedicated inbound root. No network I/O on the routing path."""
        calls = self.env['connect.call'].sudo()
        if not calls._telnyx_signed_event():
            return REJECT
        settings = self.env['connect.settings'].sudo()
        account = settings.get_param('telnyx_account_sid')
        sid = params.get('CallSid', '')
        if (not account or params.get('AccountSid') != account or not settings.get_param('telnyx_verify_requests')
                or settings._telnyx_binding_state() != 'ready' or params.get('ParentCallSid')
                or params.get('DialCallSid') or not re.fullmatch(r'[A-Za-z0-9._+/:=-]{1,256}', sid)
                or params.get('CallStatus') not in ('initiated', 'ringing', 'in-progress', *CALL_END_STATUSES)
                or not re.fullmatch(r'[0-9]{1,8}', params.get('CallDuration') or '0')):
            return REJECT
        legs = self.env['connect.channel'].sudo().search([('sid', '=', sid)], limit=2)
        if legs and (len(legs) != 1 or legs.telnyx_wa_kind != 'inbound' or not legs.call
                     or legs.parent_sid or legs.parent_channel or legs.call.telnyx_call_sid != sid):
            return REJECT
        caller = params.get('Caller') or params.get('From') or (legs.caller if progress else '')
        number = params.get('Called') or params.get('To') or (legs.called if progress else '')
        if (not E164.fullmatch(caller or '') or not E164.fullmatch(number or '')
                or any(params.get(k, caller) != caller for k in ('Caller', 'From'))
                or any(params.get(k, number) != number for k in ('Called', 'To'))
                or params.get('Direction', 'inbound' if progress and legs else '') != 'inbound'):
            return REJECT
        connection = params.get('ConnectionId')
        if legs:
            if (caller != legs.caller or number != legs.called or legs.call.direction != 'incoming'
                    or (connection and connection != legs.telnyx_wa_connection)):
                return REJECT
            if progress:
                # A hangup must close the original call even after the administrator has paused the route.
                calls._on_telnyx_call_status(dict(params, Caller=caller, Called=number))
                return ''
        if not CONNECTION.fullmatch(connection or ''):
            return REJECT
        sender = self.sudo().search([('number', '=', number), ('byon_connection', '=', connection)], limit=2)
        if (len(sender) != 1 or not sender.byon_stamp or sender.byon_stamp != sender._byon_seal(settings, connection)):
            return REJECT
        flow = sender.byon_flow_id
        company = flow.designer_company_id
        if legs and (legs.call._telnyx_route_company() != company or legs.telnyx_wa_flow != flow):
            return REJECT
        if not legs:
            # Concurrent first callbacks must not both create a root under repeatable read.
            self.env.cr.execute(
                'UPDATE connect_telnyx_whatsapp_sender SET byon_checked = byon_checked WHERE id = %s',
                (sender.id,))
            if self.env.cr.rowcount != 1:
                return REJECT
        calls = calls.with_context(allowed_company_ids=[company.id])
        call_id = calls._on_telnyx_call_status(params, byon_company=company)
        root = self.env['connect.channel'].sudo().search([('sid', '=', sid)], limit=2)
        if (len(root) != 1 or not call_id or root.call.id != call_id or root.caller_pbx_user
                or root.call._telnyx_route_company() != company or root.call.direction != 'incoming'):
            return REJECT
        if not legs:
            root.write({'telnyx_wa_kind': 'inbound', 'telnyx_wa_connection': connection,
                        'telnyx_wa_flow': flow.id})
        if progress:
            return ''
        if root.status in CALL_END_STATUSES:
            return HANGUP
        root.call._flow_lock()
        if root.telnyx_wa_started:
            return HANGUP
        root.telnyx_wa_started = True
        return flow.with_context(allowed_company_ids=[company.id]).render(request=params)


class Channel(models.Model):
    _inherit = 'connect.channel'

    telnyx_wa_connection = fields.Char(copy=False, readonly=True, groups=PRIVATE)
    telnyx_wa_flow = fields.Many2one('connect.telnyx.callflow', copy=False, readonly=True, groups=PRIVATE)
    telnyx_wa_started = fields.Boolean(copy=False, readonly=True, groups=PRIVATE)
