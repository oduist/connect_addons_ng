# -*- coding: utf-8 -*-
import json
import logging
import re
import time

from jinja2 import TemplateError
from jinja2.sandbox import SandboxedEnvironment

from odoo import fields, models, api, release
from odoo.exceptions import UserError, ValidationError
if release.version_info[0] >= 19:
    from odoo.models import Constraint

from vonage_users import ListUsersFilter
from vonage_users import User as VonageUser

from odoo.addons.connect.models.settings import debug
from .settings import (
    format_connect_response,
    is_vonage_caller_number,
    lock_vonage_webhook,
    to_e164,
    to_vonage_number,
)
from .channel import VONAGE_FAIL_STATUSES

logger = logging.getLogger(__name__)

# Standard ACL paths for a Vonage Client SDK session token.
CLIENT_ACL_PATHS = {
    '/*/users/**': {},
    '/*/conversations/**': {},
    '/*/sessions/**': {},
    '/*/devices/**': {},
    '/*/image/**': {},
    '/*/media/**': {},
    '/*/applications/**': {},
    '/*/push/**': {},
    '/*/knocking/**': {},
    '/*/legs/**': {},
}


class PromptEnvironment(SandboxedEnvironment):
    """Let a prompt read record fields, but not call ORM methods or reach the environment."""

    def is_safe_attribute(self, obj, attr, value):
        if isinstance(obj, models.BaseModel):
            return attr in obj._fields
        return super().is_safe_attribute(obj, attr, value)


class User(models.Model):
    _inherit = 'connect.user'

    @api.model
    def _pbx_number_fields(self):
        return super()._pbx_number_fields() + ['vonage_exten_number']

    originate_provider = fields.Selection(
        selection_add=[('vonage', 'Vonage')],
        ondelete={'vonage': 'set null'},
    )
    message_provider = fields.Selection(
        selection_add=[('vonage', 'Vonage')],
        ondelete={'vonage': 'set null'},
    )
    vonage_exten = fields.Many2one('connect.vonage.exten', ondelete='set null', readonly=True, copy=False, string='Vonage Extension')
    vonage_exten_number = fields.Char(
        related='vonage_exten.number', store=True,
        string='Vonage Extension Number')
    vonage_outgoing_callerid = fields.Many2one(
        'connect.vonage.outgoing_callerid', ondelete='set null',
        string='Vonage Outgoing CallerID')

    vonage_username = fields.Char('Vonage Username', copy=False)
    vonage_user_id = fields.Char('Vonage User ID', readonly=True, copy=False)
    vonage_client_enabled = fields.Boolean('Vonage Web Phone Enabled', default=True)
    vonage_client_ring_timeout = fields.Integer(
        required=True, default=30, string='Vonage web client ring timeout')

    if release.version_info[0] >= 19:
        _vonage_username_uniq = Constraint(
            'UNIQUE(vonage_username)', 'This Vonage username is already defined!')
    else:
        _sql_constraints = [
            ('vonage_username_uniq', 'UNIQUE(vonage_username)',
             'This Vonage username is already defined!'),
        ]

    @api.constrains('vonage_username')
    def _check_vonage_username(self):
        for rec in self:
            if rec.vonage_username and not rec.vonage_username.isalnum():
                raise ValidationError('Username must be alphanumeric!')

    @api.model
    def get_user_by_uri(self, userinfo):
        """Lookup connect.user by SIP/client URI using vonage_username."""
        if not userinfo:
            return self.env['connect.user']
        re_call_uri = re.compile(r'^(?:sip|client):([^@]+)@')
        found_username = re_call_uri.search(userinfo)
        if found_username and userinfo.endswith('@vonage'):
            user = self.env['connect.user'].search([
                ('vonage_username', '=', found_username.group(1))])
            if user:
                debug(self, 'Found user: {} by {}.'.format(user.name, userinfo))
            return user
        return super().get_user_by_uri(userinfo)

    # ------------------------------------------------------------------
    # Vonage Users API lifecycle
    # ------------------------------------------------------------------

    def _find_vonage_user_id(self, client):
        self.ensure_one()
        users, _ = client.users.list_users(
            ListUsersFilter(name=self.vonage_username))
        for user in users:
            if user.name == self.vonage_username:
                return user.id
        return False

    def _create_vonage_user(self, client=None):
        self.ensure_one()
        client = client or self.env['connect.settings']._vonage_get_client()
        try:
            vonage_user = client.users.create_user(VonageUser(
                name=self.vonage_username,
                display_name=self.name or self.vonage_username,
            ))
            self.vonage_user_id = vonage_user.id
            debug(self, 'Created Vonage user {}.'.format(self.vonage_username))
        except Exception as e:
            if 'already exists' in str(e).lower() or 'unique' in str(e).lower():
                existing_id = self._find_vonage_user_id(client)
                if existing_id:
                    debug(self, 'Imported existing Vonage user {}.'.format(
                        self.vonage_username))
                    self.vonage_user_id = existing_id
                    return
            raise ValidationError(format_connect_response(e))

    @api.model
    def _delete_vonage_user(self, user_id, username):
        try:
            client = self.env['connect.settings']._vonage_get_client()
            client.users.delete_user(user_id)
            debug(self, 'Deleted Vonage user {}.'.format(username))
        except Exception as e:
            if 'not found' in str(e).lower():
                logger.warning(
                    'Vonage user %s was not present in Vonage.', username)
            else:
                raise ValidationError(format_connect_response(e))

    @api.model
    def _sync_vonage_users(self):
        client = self.env['connect.settings']._vonage_get_client()
        for rec in self.search([('vonage_user_id', '=', False)]):
            if rec.vonage_username:
                rec._create_vonage_user(client)

    @api.model_create_multi
    def create(self, vals_list):
        recs = super().create(vals_list)
        if not self.env.context.get('no_vonage_create'):
            if self._vonage_can_create_users():
                for rec in recs.filtered('vonage_username'):
                    rec._create_vonage_user()
        return recs

    @api.model
    def _vonage_can_create_users(self):
        # Before the first sync there is no application to add users to.
        # That sync creates them.
        settings = self.env['connect.settings'].sudo()
        return bool(settings.get_param('vonage_auto_sync')
                    and settings.get_param('vonage_application_id'))

    def write(self, vals):
        if self.env.context.get('skip_sync'):
            return super().write(vals)
        if 'vonage_username' in vals:
            for rec in self:
                if rec.vonage_username and rec.vonage_username != vals['vonage_username']:
                    raise ValidationError('Username cannot be changed!')
        res = super().write(vals)
        if vals.get('vonage_username') and not self.env.context.get('no_vonage_create'):
            if self._vonage_can_create_users():
                for rec in self.filtered(lambda r: not r.vonage_user_id):
                    rec._create_vonage_user()
        return res

    def unlink(self):
        auto_sync = self.env['connect.settings'].sudo().get_param(
            'vonage_auto_sync')
        remote = [(rec.vonage_user_id, rec.vonage_username)
                  for rec in self if auto_sync and rec.vonage_user_id]
        res = super(User, self).unlink()
        # Only after Odoo has allowed the deletion: Vonage cannot undo it.
        for user_id, username in remote:
            self._delete_vonage_user(user_id, username)
        return res

    # ------------------------------------------------------------------
    # NCCO rendering (user callflow engine)
    # ------------------------------------------------------------------

    def _resolve_call(self, request):
        """Find the connect.call for an answer/event payload."""
        call = self.env['connect.call'].sudo()
        if request.get('uuid'):
            # An empty value would match channels without a SID.
            call = self.env['connect.channel'].sudo().search(
                [('sid', '=', request['uuid'])], order='id asc', limit=1).call
        if not call and request.get('conversation_uuid'):
            first_channel = self.env['connect.channel'].sudo().search(
                [('conversation_uuid', '=', request.get('conversation_uuid'))],
                order='id asc', limit=1)
            call = first_channel.call
        return call

    def _vonage_get_caller_id(self, request, params):
        """CallerId for the connect action: an extension for internal
        calls, otherwise the external caller number (bare digits)."""
        caller_uri = self.env['connect.channel']._vonage_endpoint_to_uri(
            request.get('from'))
        caller_user = self.env['connect.user'].get_user_by_uri(caller_uri)
        if caller_user:
            callerId = caller_user.vonage_exten.number or ''
            if not callerId:
                logger.warning('Exten not set for user %s', caller_user.name)
        else:
            # The digits of a SIP or client address are not a caller number.
            callerId = caller_uri if re.match(r'^\+?\d+$', caller_uri) else ''
        # Vonage requires a phone number in the connect `from` field. Fall
        # back to the default outgoing callerid for internal callers
        # without a usable number.
        digits = to_vonage_number(callerId or '')
        if not is_vonage_caller_number(digits):
            default_number = self.env['connect.vonage.outgoing_callerid'].sudo().search(
                [('is_default', '=', True)], limit=1)
            digits = to_vonage_number(default_number.number or '')
        return digits

    def _vonage_get_ring_timeout(self):
        # Vonage accepts 1 to 120 seconds.
        self.ensure_one()
        return min(max(self.vonage_client_ring_timeout, 1), 120)

    def _vonage_make_record_action(self):
        return {
            'action': 'record',
            'format': 'mp3',
            'split': 'conversation',
            'eventUrl': [self.env['connect.settings'].get_vonage_webhook_url(
                'recording')],
            'eventMethod': 'POST',
        }

    def _vonage_render_client(self, ncco, request, params):
        callerId = self._vonage_get_caller_id(request, params)
        call_action_url = self.env['connect.settings'].get_vonage_webhook_url(
            'connect.user/call_action/{}'.format(self.id))
        if self.record_calls:
            ncco.append(self._vonage_make_record_action())
        connect_action = {
            'action': 'connect',
            'endpoint': [{'type': 'app', 'user': self.vonage_username}],
            'timeout': self._vonage_get_ring_timeout(),
            'eventType': 'synchronous',
            'eventUrl': [params.get('call_action_url') or call_action_url],
            'eventMethod': 'POST',
        }
        if callerId:
            connect_action['from'] = callerId
        else:
            connect_action['randomFromNumber'] = True
        ncco.append(connect_action)

    def vonage_render_voicemail_prompt(self):
        self.ensure_one()
        environment = PromptEnvironment()
        template = environment.from_string(self.voicemail_prompt or '')
        return template.render({'user': self})

    def vonage_get_greeting_message(self, ncco):
        self.ensure_one()
        ncco.append({
            'action': 'talk',
            'text': self.greeting_message,
            'language': self.language or 'en-US',
        })

    def vonage_get_voicemail_prompt(self, ncco):
        self.ensure_one()
        try:
            prompt = self.vonage_render_voicemail_prompt()
        except (TemplateError, UserError, ArithmeticError, AttributeError,
                LookupError, TypeError, ValueError) as e:
            # A broken prompt must not cost the caller their message.
            logger.error('Voicemail prompt of Connect user %s failed (%s)',
                         self.id, type(e).__name__)
            prompt = ''
        if not prompt.strip():
            # Vonage rejects an empty talk. Record after the tone.
            return
        ncco.append({
            'action': 'talk',
            'text': prompt,
            'language': self.language or 'en-US',
        })

    def _vonage_render_voicemail(self, ncco, request, params):
        vm_recording_url = self.env['connect.settings'].get_vonage_webhook_url(
            'vm_recording')
        self.vonage_get_voicemail_prompt(ncco)
        ncco.append({
            'action': 'record',
            'format': 'mp3',
            'endOnKey': '#',
            'beepStart': True,
            'timeOut': 120,
            'eventUrl': [vm_recording_url],
            'eventMethod': 'POST',
        })

    def _vonage_run_step(self, callflow, ncco, request, params):
        # Stored names are the same in every Odoo series. Odoo 15 needs the
        # leading underscore to keep the renderers off RPC.
        method = getattr(self, '_' + callflow.method, None) or getattr(self, callflow.method)
        method(ncco, request, params)

    def _render_vonage(self, request={}, params={}):
        """Render the next user callflow step as an NCCO list."""
        self.ensure_one()
        request = dict(request or {})
        params = dict(params or {})
        call = self._resolve_call(request)
        ncco = []
        if call:
            steps = self.env['connect.vonage.user_callflow_call'].sudo().search(
                [('call', '=', call.id)])
            if not params.get('trigger'):
                # Only a failed leg continues the flow. A new or a retried
                # request starts it from the first step.
                own_steps = steps.filtered(lambda s: s.callflow.user == self)
                steps -= own_steps
                own_steps.unlink()
            done_callflow_ids = steps.callflow.ids
            if not done_callflow_ids and self.greeting_message:
                self.vonage_get_greeting_message(ncco)
            next_call_flow = self.env['connect.vonage.user_callflow'].sudo().search(
                [('user', '=', self.id), ('id', 'not in', done_callflow_ids)],
                order='prio', limit=1)
            if next_call_flow:
                self.env['connect.vonage.user_callflow_call'].sudo().create({
                    'call': call.id,
                    'callflow': next_call_flow.id,
                    'trigger': params.get('trigger'),
                })
                self._vonage_run_step(next_call_flow, ncco, request, params)
                debug(self, json.dumps(ncco, indent=2))
                return ncco
            else:
                self.env['connect.vonage.user_callflow_call'].sudo().search(
                    [('call', '=', call.id)]).unlink()
                # An empty NCCO terminates the call. A user without any
                # callflow still plays the greeting.
                return ncco
        else:
            # The call is not logged yet. Render only the first step:
            # _on_vonage_call_action() continues with the next one.
            if not params.get('trigger') and self.greeting_message:
                self.vonage_get_greeting_message(ncco)
            first_flow = self.env['connect.vonage.user_callflow'].sudo().search(
                [('user', '=', self.id)], order='prio', limit=1)
            if first_flow:
                self._vonage_run_step(first_flow, ncco, request, params)
            return ncco

    def vonage_get_client_identity(self):
        return self.vonage_username

    @api.model
    def vonage_get_client_token(self):
        """Web phone bootstrap: mint a Client SDK JWT for the current user.

        Returns the dict consumed by static/src/js/main.js; {'token': False}
        disables the widget, {'error': ...} surfaces a startup problem.
        """
        try:
            has_user_group = self.env.user.has_group('connect.group_user')
            has_admin_group = self.env.user.has_group('connect.group_admin')
            if not (has_user_group or has_admin_group):
                return {'token': False}
            user = self.search([('user', '=', self.env.user.id)])
            if not user:
                logger.info('User %s not found!', self.env.user.id)
                return {'token': False}
            if not user.vonage_username or not user.vonage_client_enabled:
                logger.info(
                    'Client for user %s not enabled!', self.env.user.id)
                return {'token': False}
            ttl = 3600
            jwt_client = self.env['connect.settings']._vonage_get_jwt_client()
            token = jwt_client.generate_application_jwt({
                'sub': user.vonage_username,
                'exp': int(time.time()) + ttl,
                'acl': {'paths': CLIENT_ACL_PATHS},
            })
            if isinstance(token, bytes):
                token = token.decode('utf-8')
            return {
                'token': token,
                'ttl': ttl,
                'username': user.vonage_username,
            }
        except Exception as e:
            logger.exception('Error getting Vonage JWT:')
            return {'error': str(e)}

    @api.constrains('vonage_client_enabled', 'vonage_username')
    def _vonage_manage_client_callflow(self):
        for user in self:
            user._vonage_manage_channel_callflow(
                'client', user.vonage_client_enabled and user.vonage_username)

    @api.constrains('voicemail_enabled', 'vonage_username')
    def _vonage_manage_voicemail_enabled(self):
        for user in self:
            user._vonage_manage_channel_callflow(
                'voicemail', user.voicemail_enabled and user.vonage_username)

    def _vonage_manage_channel_callflow(self, channel, enable):
        if enable:
            callflow = self.env['connect.vonage.user_callflow'].search(
                [('user', '=', self.id), ('callflow_type', '=', channel)])
            if not callflow:
                self.env['connect.vonage.user_callflow'].create({
                    'user': self.id,
                    'callflow_type': channel,
                    'prio': 10 if channel == 'voicemail' else 1,
                    'method': 'vonage_render_{}'.format(channel),
                })
        else:
            self.env['connect.vonage.user_callflow'].search(
                [('user', '=', self.id),
                 ('callflow_type', '=', channel)]).unlink()

    @api.model
    def _vonage_on_client_call(self, params):
        """Answer webhook for a call placed from the Client SDK web phone.

        Builds the outbound NCCO (optional record + connect to the dialed
        number) and pre-creates the client leg channel so the call gets
        the outbound-api direction.
        """
        user = self.sudo().search(
            [('vonage_username', '=', params.get('from_user'))], limit=1)
        if not user:
            logger.error('Unknown client user %s!', params.get('from_user'))
            return [{'action': 'talk', 'text': 'Unknown user. Goodbye!'}]
        custom_data = params.get('custom_data') or {}
        if isinstance(custom_data, str):
            # A GET request carries it as JSON text.
            try:
                custom_data = json.loads(custom_data)
            except ValueError:
                custom_data = {}
        if not isinstance(custom_data, dict):
            custom_data = {}
        number = custom_data.get('to') or params.get('to')
        if not number:
            return [{'action': 'talk', 'text': 'No destination. Goodbye!'}]
        dialed = re.sub(r'[\s().\-]', '', str(number))
        number = to_e164(dialed)
        exten = self.env['connect.vonage.exten'].sudo().search(
            [('number', 'in', [dialed, number])], limit=1)
        if exten:
            # A long extension is not a phone number.
            number = exten.number
        elif number.startswith('+'):
            # This also drops the zero of +44 (0)20. to_e164() puts a + before
            # every long number, but no country code starts with 0.
            digits = number.lstrip('+')
            try:
                number = self.env['connect.settings']._vonage_dial_number(
                    digits if digits.startswith('0') else number,
                    user.user.company_id.partner_id)
            except ValidationError:
                # No country to complete the number. It is refused below.
                number = digits
        channels = self.env['connect.channel'].sudo()
        sid = params.get('uuid')
        if not sid:
            return [{'action': 'talk', 'text': 'Missing call ID.'}]
        lock_vonage_webhook(self.env.cr, 'channel', sid)
        channel_data = {
            'technical_direction': 'outbound-api',
            'caller_user': user.user.id,
            'caller_pbx_user': user.id,
            'caller': 'client:{}@vonage'.format(user.vonage_username),
            'called': number,
        }
        if params.get('conversation_uuid'):
            channel_data['conversation_uuid'] = params['conversation_uuid']
        channel = channels.search([('sid', '=', sid)], order='id asc', limit=1)
        if channel:
            # A status event can arrive first. It does not know the
            # dialed number.
            channel.write(channel_data)
        else:
            channels.create(dict(channel_data, sid=sid))
        if exten:
            return exten._render(request=params)
        if not re.match(r'^(\+[1-9]\d*|\d{1,4})$', number):
            # A national number without a country cannot be dialed. Without its
            # * and # a service code is somebody's phone number.
            return [{'action': 'talk', 'text': 'Invalid number. Goodbye!'}]
        if user.vonage_outgoing_callerid:
            callerId = user.vonage_outgoing_callerid.number
        else:
            default_number = self.env['connect.vonage.outgoing_callerid'].sudo().search(
                [('is_default', '=', True)], limit=1)
            callerId = default_number.number
        if not callerId:
            return [{'action': 'talk',
                     'text': 'You must configure a default number for '
                             'caller ID!'}]
        settings = self.env['connect.settings']
        ncco = []
        if user.record_calls:
            ncco.append(user._vonage_make_record_action())
        ncco.append({
            'action': 'connect',
            'endpoint': [{
                'type': 'phone',
                'number': to_vonage_number(number),
            }],
            'from': to_vonage_number(callerId),
            'limit': settings._vonage_call_limit(),
            'eventUrl': [settings.get_vonage_webhook_url('event')],
            'eventMethod': 'POST',
        })
        return ncco

    @api.model
    def _on_vonage_call_action(self, record_id, request):
        """Synchronous connect event handler (the Twilio Dial action analog).

        Failure statuses return the next callflow step's NCCO; any other
        event returns None so the controller replies with an empty body
        and the call continues normally.
        """
        user = self.browse(record_id)
        # Record the connect leg state: its events are delivered here
        # instead of the application event_url.
        self.env['connect.call']._vonage_on_voice_event(request)
        if request.get('status') in VONAGE_FAIL_STATUSES:
            call = user._resolve_call(request)
            steps = self.env['connect.vonage.user_callflow_call'].sudo().search([
                ('call', '=', call.id), ('callflow.user', '=', user.id)])
            leg = '{}:'.format(request.get('uuid'))
            trigger = leg + request['status']
            step = steps.filtered(lambda s: (s.trigger or '').startswith(leg))[:1]
            if step:
                if step.trigger != trigger:
                    # Another final status of a leg that was already handled.
                    return None
                # Vonage repeats an event whose answer it did not receive.
                ncco = []
                user._vonage_run_step(step.callflow, ncco, request, {})
                return ncco
            # The first step is not tracked when it was rendered before the
            # call was logged. Track it now, or the same phone rings again.
            client_flow = self.env['connect.vonage.user_callflow'].sudo().search(
                [('user', '=', user.id), ('callflow_type', '=', 'client')],
                limit=1)
            if call and client_flow and client_flow not in steps.callflow:
                steps.create({'call': call.id, 'callflow': client_flow.id})
            return user._render_vonage(request, {'trigger': trigger})
        return None
