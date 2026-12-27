# -*- coding: utf-8 -*-
from odoo.addons.connect import compat
import logging
from xml.etree import ElementTree as ET

from odoo import fields, models, api
from odoo.exceptions import AccessError, ValidationError

from odoo.addons.connect.models.settings import debug
from .schedule import check_ranges, render_closed
from .settings import format_connect_response
from .utils import format_telnyx_debug_payload

logger = logging.getLogger(__name__)
SUPPRESSION_ROUTES = ('user', 'queue', 'ring_group', 'callflow')


class Number(models.Model):
    _name = 'connect.telnyx.number'
    _description = 'Telnyx Phone Number'
    _rec_name = 'phone_number'
    _order = 'phone_number'

    phone_number = fields.Char(required=True)
    active = fields.Boolean(default=True)
    friendly_name = fields.Char()
    noise_filter = fields.Selection([
        ('off', 'Off'), ('inbound', 'From the caller'), ('outbound', 'To the caller'),
        ('both', 'Both directions'),
    ], string='Telnyx noise suppression', default='off', required=True, copy=False,
        groups='connect.group_admin')
    noise_engine = fields.Selection([(name, name) for name in (
        'Denoiser', 'DeepFilterNet', 'Krisp', 'AiCoustics')],
        string='Noise filter', default='Denoiser', required=True, groups='connect.group_admin')
    routing_company_id = fields.Many2one(
        'res.company', string='Inbound company', ondelete='restrict', index=True,
        groups='connect.group_admin',
        help='Assign new inbound conversations, including missed calls, to this company. '
             'Leave empty to infer the company from the destination, contact or employee.')
    destination = fields.Selection(selection=[
        ('user', 'User'),
        ('callflow', 'CallFlow'),
        ('ring_group', 'Ring Group'),
        ('queue', 'Queue'),
        ('mailbox', 'Mailbox'),
        ('texml', 'TeXML'),
        ('ai_assistant', 'AI Assistant'),
    ], ondelete='set null')
    callflow = fields.Many2one('connect.telnyx.callflow', ondelete='set null')
    user = fields.Many2one('connect.user', ondelete='set null')
    is_ignored = fields.Boolean('Ignored')
    sid = fields.Char(copy=False)
    texml = fields.Many2one(
        'connect.telnyx.texml', string='TeXML', ondelete='set null'
    )
    ai_assistant = fields.Many2one(
        'connect.telnyx.ai_assistant', string='AI Assistant',
        ondelete='set null',
    )

    mailbox = fields.Many2one('connect.telnyx.mailbox', ondelete='restrict', groups='connect.group_admin')
    queue = fields.Many2one('connect.telnyx.queue', ondelete='restrict', groups='connect.group_admin')
    ring_group = fields.Many2one('connect.telnyx.ring_group', ondelete='restrict',
                                 groups='connect.group_admin')
    schedule_id = fields.Many2one(
        'connect.schedule', string='Working Schedule', ondelete='restrict',
        help='Leave empty to use the normal route at all times.')
    month_from = fields.Integer(default=1, required=True)
    month_to = fields.Integer(default=12, required=True)
    day_from = fields.Integer(default=1, required=True)
    day_to = fields.Integer(default=31, required=True)
    closed_exten = fields.Many2one(
        'connect.telnyx.exten', string='Closed Extension', ondelete='restrict',
        help='Leave empty to play the holiday or closed message and hang up.')
    closed_message = fields.Text(
        help='A holiday message takes priority. Leave empty to hang up silently.')

    @api.model
    def _is_local_destination(self, phone):
        # Archiving in Odoo does not disconnect the number at the carrier.
        # A confirmed release does, and another subscriber can receive it.
        return bool(compat.search_count(self.sudo().with_context(active_test=False),
            [('phone_number', '=', phone), ('released_at', '=', False)], limit=1))

    @api.constrains('phone_number', 'active')
    def _check_active_number(self):
        for number in self.sudo().filtered('active'):
            if compat.search_count(number, [
                    ('active', '=', True), ('phone_number', '=', number.phone_number),
                    ('id', '!=', number.id)], limit=1):
                raise ValidationError('An active route already exists for this phone number.')

    @api.constrains('month_from', 'month_to', 'day_from', 'day_to')
    def _check_schedule_ranges(self):
        check_ranges(self)

    @api.constrains('routing_company_id', 'destination', 'user', 'mailbox', 'callflow',
                    'queue', 'ring_group', 'schedule_id')
    def _check_inbound_company(self):
        for rec in self.sudo():
            company = rec.routing_company_id
            if not company:
                continue
            if not self.env.su and company not in self.env.companies:
                raise AccessError('Select the inbound company in Odoo first.')
            resources = [rec.schedule_id.calendar_id.company_id]
            if rec.destination == 'mailbox':
                resources.append(rec.mailbox.company_id)
            if rec.destination == 'callflow':
                resources.append(rec.callflow.designer_company_id)
            if any(owner and owner != company for owner in resources):
                raise ValidationError('The selected resource belongs to another company.')
            employees = self.env['connect.user'].sudo()
            if rec.destination == 'user':
                employees = rec.user
            elif rec.destination == 'queue' and rec.queue:
                employees = rec.queue._roster()
            elif rec.destination == 'ring_group':
                employees = rec.ring_group.members.employee
            if any(company not in employee.user.company_ids for employee in employees):
                raise ValidationError('Choose employees with access to the inbound company.')

    @api.model
    def get_number_app(self, *, create_if_missing=True):
        """The TeXML application inbound calls to numbers are routed to.

        Telnyx numbers carry no per-number webhook URL, so every number
        points at one application whose voice_url renders
        `connect.telnyx.number.route_call` and dispatches by the dialled
        number (ADR-032).
        """
        # Employees cannot read the handler behind an application.
        app = self.env['connect.telnyx.texml'].sudo().search(
            [
                ('code_type', '=', 'model_method'),
                ('model', '=', 'connect.telnyx.number'),
                ('method', '=', 'route_call'),
            ],
            limit=1,
        )
        if not app and create_if_missing:
            self.env['connect.settings']._telnyx_require_admin()
            # Only the fixed built-in route can be restored without Settings rights.
            app = self.env['connect.telnyx.texml'].with_context(
                {}, allowed_company_ids=self.env.companies.ids,
                install_mode=self.env.su and self.env.context.get('install_mode')).sudo().create(
                {
                    'model': 'connect.telnyx.number',
                    'method': 'route_call',
                    'code_type': 'model_method',
                    'name': 'Number Calls',
                    'description': 'Required application!',
                }
            )
        return app.with_env(self.env)

    def _update_telnyx_number(self, client, *, name_only=False):
        """Attach the number to the number-routing TeXML app (voice) and
        to the Odoo messaging profile (SMS). Telnyx numbers carry no
        per-number webhook URLs — routing happens in Odoo by the To
        number (ADR-032).
        """
        self.ensure_one()
        if not self.sid or self.is_ignored or not self.active or self._release_pending():
            debug(
                self,
                'Ignoring number {} update.'.format(self.phone_number),
            )
            return
        self.env['connect.settings']._telnyx_check_binding()
        values = {'customer_reference': self.friendly_name or ''}
        if not name_only:
            app = self.get_number_app()
            if not app.sid:
                app._update_telnyx_app(client)
            values['connection_id'] = app.sid
        try:
            client.phone_numbers.update(self.sid, **values)
            debug(
                self,
                'Number {} updated.'.format(self.phone_number),
            )
        except Exception as e:
            logger.exception('Number Update Exception:')
            raise ValidationError(format_connect_response(str(e)))
        if name_only:
            return
        # A reviewed sync can change messaging only on eligible numbers.
        reviewed = self.env.context.get('telnyx_reviewed_messaging')
        if reviewed is not None and self.sid not in reviewed:
            return
        if self.phone_number in self.env['connect.telnyx.ai.messaging']._dedicated_numbers():
            return
        # The carrier may reject a product between review and assignment.
        profile_id = self.env['connect.settings'].sudo().get_param(
            'telnyx_messaging_profile_id')
        if not profile_id or compat.search_count(self.env['connect.telnyx.ai.messaging'].sudo(), [
                ('profile_sid', '=', profile_id)], limit=1):
            return
        try:
            client.phone_numbers.messaging.update(
                self.sid, messaging_profile_id=profile_id)
        except Exception as e:
            debug(
                self,
                'Number {} was not attached to the messaging profile: {}'.format(
                    self.phone_number, format_connect_response(str(e))),
                level='warning',
            )

    def _routes_to_router(self):
        app = self.texml.sudo()
        return (self.destination == 'texml' and app.code_type == 'model_method'
                and app.model in ('connect.telnyx.number', 'connect.telnyx.domain')
                and app.method == 'route_call')

    @api.constrains('destination', 'texml')
    def _check_router_destination(self):
        for number in self.sudo():
            if number._routes_to_router():
                raise ValidationError('Choose a different TeXML application. This one routes calls back to the number.')

    def _voice_destination_ready(self, company):
        self.ensure_one()
        if not self.destination or not self[self.destination] or self._routes_to_router():
            return False
        if self.destination == 'user':
            return self.user._telnyx_can_ring(company)
        if self.destination == 'ai_assistant':
            assistant = self.ai_assistant
            return bool(assistant.active and assistant.sid and (
                assistant.receptionist_mode != 'personal' or not assistant.manager
                or assistant.manager._telnyx_can_ring(company)))
        return True

    @api.constrains('noise_filter', 'routing_company_id', 'destination')
    def _check_noise_filter(self):
        for number in self.sudo():
            if number.noise_filter != 'off' and (
                    not number.routing_company_id or number.destination not in SUPPRESSION_ROUTES):
                raise ValidationError('Select an inbound company and a user, queue, group or call flow '
                                      'before enabling noise suppression.')

    def write(self, vals):
        if 'phone_number' in vals and any(rec.sid and rec.phone_number != vals['phone_number'] for rec in self):
            raise ValidationError('Configure the other Telnyx number separately. This number is already synced.')
        if ('routing_company_id' in vals and not self.env.su
                and self.sudo().routing_company_id - self.env.companies):
            raise AccessError('Activate the current inbound company before changing its assignment.')
        if 'destination' in vals:
            if vals['destination'] not in SUPPRESSION_ROUTES and any(
                    mode != 'off' for mode in self.sudo().mapped('noise_filter')):
                vals = dict(vals, noise_filter='off')
            if vals['destination'] != 'user' and self.sudo().filtered('live_captions'):
                vals = dict(vals, live_captions=False)
            for field in ['user', 'callflow', 'texml', 'ai_assistant', 'ring_group', 'queue', 'mailbox']:
                if field != vals['destination']:
                    vals.update({field: None})
        res = super().write(vals)
        # Local routing and scheduling do not change the carrier binding.
        if 'friendly_name' not in vals or self.env.context.get('skip_telnyx_sync'):
            return res
        if not self.env["connect.settings"].get_param("telnyx_auto_sync"):
            return res
        linked = self.filtered('sid')
        if linked:
            client = self.env['connect.settings']._get_telnyx_client()
            for rec in linked:
                # Only a reviewed sync may reassign voice or messaging.
                rec._update_telnyx_number(client, name_only=True)
        return res

    @api.model
    def sync(self):
        from .inventory import CONFIRMED_SYNC, _matching_routes, _messaging_capability, _messaging_profile_id
        settings = self.env['connect.settings']
        settings._telnyx_require_admin()
        if not self.env.su and self.env.context.get('telnyx_confirmed_sync') is not CONFIRMED_SYNC:
            return settings.action_telnyx_review_sync()
        settings._telnyx_check_binding()
        numbers = settings._telnyx_number_inventory()
        # Other sync steps can take time. Recheck all assignments before the first DID update.
        routes = self.env.context.get('telnyx_reviewed_routes', ())
        eligible = set(self.env.context.get('telnyx_reviewed_messaging', ()))
        capabilities = settings._telnyx_messaging_inventory() if routes else {}
        profiles = settings._telnyx_inventory('messaging_profiles') if eligible else {}
        for sid, voice, profile in routes:
            remote = numbers.get(sid) or {}
            line = capabilities.get(sid)
            changed = (voice != (remote.get('connection_id') or '')
                       or profile != _messaging_profile_id(remote, line))
            if sid in eligible:
                changed |= _messaging_capability(line, remote.get('phone_number')) != 'available'
                if profile:
                    changed |= profile not in profiles or bool(profiles[profile].get('ai_assistant_id'))
            if changed:
                raise ValidationError('The Telnyx routing changed during sync. Review the numbers again.')
        client = settings._get_telnyx_client()
        local = self.with_context(active_test=False, skip_telnyx_sync=True)
        matches = _matching_routes(local.search([]), numbers)
        for sid, number in numbers.items():
            phone = number['phone_number']
            rec = matches[sid]
            if rec and (rec.is_ignored or rec.released_at or rec._release_pending()):
                continue
            if rec and not rec.active and rec.sid == sid and self.env.context.get('telnyx_switch_account'):
                # A wizard key rotation should preserve manual archives.
                continue
            if rec and (not rec.active or rec.sid != sid):
                rec.write({'active': True, 'sid': sid})
            if not rec:
                rec = self.with_context(skip_telnyx_sync=True).create(
                    {
                        'phone_number': phone,
                        'sid': sid,
                        'friendly_name': number.get('customer_reference') or '',
                    }
                )
                rec._update_telnyx_number(client)
                self.env['connect.settings'].connect_notify(
                    title="Telnyx Sync",
                    message='Number {} added'.format(phone),
                )
            else:
                rec._update_telnyx_number(client)
        # Retain routing history for released DIDs and leave ignored rows alone.
        numbers_to_remove = self.search(
            [
                ('sid', 'not in', list(numbers)),
                ('sid', '!=', False),
                ('is_ignored', '=', False),
            ]
        )
        numbers_to_remove = numbers_to_remove.filtered(lambda n: not n._release_pending())
        if numbers_to_remove:
            user_message = 'Number(s) {} removed in Telnyx!'.format(
                ','.join(
                    [k.phone_number for k in numbers_to_remove]
                )
            )
            vals = {'active': False}
            if self.env.context.get('telnyx_switch_account'):
                vals['sid'] = False
            numbers_to_remove.with_context(skip_telnyx_sync=True).write(vals)
            self.env['connect.settings'].connect_notify(
                title="Telnyx Sync",
                warning=True,
                sticky=True,
                message=user_message,
            )

    def _render(self, request={}, params={}):
        self.ensure_one()
        if self.inbound_paused or self.released_at or not self.active:
            call = self.env['connect.call']._telnyx_call_for_sid(request.get('CallSid'))
            if call and not call.telnyx_route_reason:
                call.telnyx_route_reason = 'paused'
            return '<Response><Reject reason="rejected"/></Response>'
        closed = render_closed(self, request, params)
        if closed is not None:
            return closed
        response = self._render_open(request, params)
        if self.sudo().noise_filter != 'off':
            return self.sudo()._filter_inbound_audio(request, response)
        return response

    def _filter_inbound_audio(self, request, response):
        """Only the signed application response starts the parent filter (ADR-092)."""
        calls = self.env['connect.call']
        if (self.destination not in SUPPRESSION_ROUTES or not self.routing_company_id
                or not calls._telnyx_signed_event() or request.get('ParentCallSid')
                or request.get('Direction') != 'inbound' or not request.get('CallSid')):
            return response
        call = calls._telnyx_call_for_sid(request['CallSid'])
        if (not call or not call.telnyx_logged or call.direction != 'incoming'
                or call.telnyx_call_sid != request['CallSid'] or call.called != self.phone_number
                or call._telnyx_route_company() != self.routing_company_id
                or self.env['connect.settings']._telnyx_binding_state() != 'ready'):
            return response
        try:
            root = ET.fromstring(str(response))
        except ET.ParseError:
            return response
        if (root.tag != 'Response' or root.find('.//Suppression') is not None
                or not any(verb.tag in ('Dial', 'Gather', 'Redirect', 'Enqueue') for verb in root)):
            return response
        start = ET.Element('Start')
        ET.SubElement(start, 'Suppression', direction=self.noise_filter, noiseSuppressionEngine=self.noise_engine)
        root.insert(0, start)
        return ET.tostring(root, encoding='unicode')

    def _render_open(self, request, params):
        if not self.destination:
            return self._render_matching_extension(self.phone_number, request, params)
        if self.destination == 'texml' and self.texml:
            # Older assignments or a later edit to the app can bypass the number constraint.
            if self._routes_to_router():
                return '<Response><Reject reason="rejected"/></Response>'
            return self.texml._render(request)
        elif self.destination == 'user' and self.user:
            return self._offer_captions(request, self.user._telnyx_render(request))
        elif self.destination == 'mailbox' and self.mailbox:
            return self.mailbox._render(request)
        elif self.destination == 'queue' and self.queue:
            return self.queue._render(request)
        elif self.destination == 'ring_group' and self.ring_group:
            return self.ring_group._render(request)
        elif self.destination == 'callflow' and self.callflow:
            return self.callflow._render(request)
        elif self.destination == 'ai_assistant' and self.ai_assistant:
            return self.ai_assistant._render(request=request, params=params)
        else:
            return '<Response><Say>Number not configured. Goodbye!</Say></Response>'

    @api.model
    def _route_call(self, request, params={}):
        if self.env['connect.telnyx.supervision']._supervisor_application(request):
            return '<Response/>'
        debug(
            self,
            'Route number call: %s'
            % format_telnyx_debug_payload(request),
        )
        if not self.env['connect.call']._telnyx_route_active(request):
            return '<Response><Hangup/></Response>'
        return self.sudo()._render_inbound(request, params=params)

    @api.model
    def _render_inbound(self, request, params={}):
        """Render the dialplan for a call arriving on one of our numbers.

        Called both from the number application webhook and from
        `connect.telnyx.domain._route_call()`, which still receives the
        inbound leg on installations whose numbers are attached to the
        domain application. The call ledger is updated by the caller.
        """
        dialed = request.get('Called') or request.get('To') or ''
        number = self.sudo().with_context(active_test=True).search([('phone_number', '=', dialed)], limit=2)
        if len(number) > 1:
            logger.warning('Ambiguous Telnyx route. Review active number records %s.', number.ids)
            return '<Response><Reject reason="rejected"/></Response>'
        if number:
            if number.routing_company_id:
                number = number.with_context(allowed_company_ids=[number.routing_company_id.id])
            return number._render(request=request, params=params)
        if compat.search_count(self.sudo().with_context(active_test=False), [
                ('phone_number', '=', dialed), '|', ('released_at', '!=', False), ('inbound_paused', '=', True)
        ], limit=1):
            return '<Response><Reject reason="rejected"/></Response>'
        return number._render_matching_extension(dialed, request, params)

    def _render_matching_extension(self, dialed, request, params):
        # Numbers may also be routed through an extension carrying the
        # number itself, the way SIP subdomain calls are.
        exten = self.env['connect.telnyx.exten'].sudo().search(
            [('number', '=', dialed)], limit=1)
        if exten:
            return exten._render(request=request, params=params)
        if not self:
            return '<Response><Say>Number not found. Goodbye!</Say></Response>'
        return '<Response><Say>Number not configured. Goodbye!</Say></Response>'
