# -*- coding: utf-8 -*-
from jinja2.exceptions import TemplateError
from jinja2.sandbox import SandboxedEnvironment
import logging
import secrets
import re
import string
from urllib.parse import urljoin

from odoo import fields, models, api, release
from odoo.exceptions import UserError, ValidationError
if release.version_info[0] >= 19:
    from odoo.models import Constraint
from twilio.jwt.access_token import AccessToken
from twilio.jwt.access_token.grants import VoiceGrant
from twilio.twiml.voice_response import Client, Dial, VoiceResponse

from odoo.addons.connect.compat import invalidate_read_access
from odoo.addons.connect.models.settings import debug
from odoo.addons.connect.models.shared_defaults import install_column_defaults
from .settings import (
    MAX_EXTEN_LEN, TWILIO_EDGES)
from .twilio_api import account_sid, read_pages, region, request as api_request, require_admin, valid_sid

logger = logging.getLogger(__name__)

SIP_TWILIO_EDGES = TWILIO_EDGES.copy()
SIP_TWILIO_EDGES.insert(0, ['roaming', 'Global Low-latency Roaming'])


class PromptEnvironment(SandboxedEnvironment):
    """Let a prompt read record fields, but not call ORM methods or reach the environment."""

    def is_safe_attribute(self, obj, attr, value):
        if isinstance(obj, models.BaseModel):
            return attr in obj._fields
        return super().is_safe_attribute(obj, attr, value)


class User(models.Model):
    _inherit = 'connect.user'

    def init(self):
        super().init()
        install_column_defaults(self, (
            'sip_priority', 'client_priority', 'sip_ring_timeout', 'client_ring_timeout', 'twilio_edge',
        ))

    # Not field-level required: with several telephony modules installed a
    # user may have no Twilio account at all. Username/domain become
    # mandatory only when a Twilio phone (SIP or web client) is enabled.
    username = fields.Char()

    if release.version_info[0] >= 19:
        _username_uniq = Constraint('UNIQUE(username)', 'This PBX username is already defined!')
    else:
        _sql_constraints = [
            ('username_uniq', 'UNIQUE(username)', 'This PBX username is already defined!'),
        ]

    @api.constrains('username')
    def _check_username(self):
        for rec in self:
            if rec.username and not rec.username.isalnum():
                raise ValidationError('Username must be alphanumeric!')

    @api.constrains('sip_enabled', 'client_enabled', 'username', 'domain')
    def _check_twilio_account(self):
        for rec in self:
            if (rec.sip_enabled or rec.client_enabled) and not (rec.username and rec.domain):
                raise ValidationError(
                    'Username and SIP domain are required to enable the '
                    'Twilio SIP or web phone for user {}!'.format(rec.name))

    @api.model
    def _twilio_is_only_provider(self):
        """True when connect_twilio is the only telephony module installed."""
        providers = self._fields['originate_provider'].get_values(self.env)
        return not set(providers).difference({'twilio'})

    @api.model
    def _pbx_number_fields(self):
        return super()._pbx_number_fields() + ['twilio_exten_number']

    originate_provider = fields.Selection(
        selection_add=[('twilio', 'Twilio')],
        ondelete={'twilio': 'set null'},
    )
    message_provider = fields.Selection(
        selection_add=[('twilio', 'Twilio')],
        ondelete={'twilio': 'set null'},
    )
    twilio_exten = fields.Many2one('connect.twilio.exten', ondelete='set null', readonly=True, string='Twilio Extension')
    twilio_exten_number = fields.Char(
        related='twilio_exten.number', store=True,
        string='Twilio Extension Number')
    twilio_outgoing_callerid = fields.Many2one(
        'connect.twilio.outgoing_callerid', ondelete='set null',
        # Twilio rejects every call from an external number it has not verified.
        domain=['|', ('callerid_type', '=', 'number'), ('status', '=', 'validated')],
        string='Twilio Outgoing CallerID')

    def create_twilio_extension(self):
        self.ensure_one()
        return self.env['connect.twilio.exten'].create_extension(
            self, 'connect.user', current_exten=self.twilio_exten)

    def twilio_caller_id(self):
        """Caller ID to present for calls this user places.

        The extension is the identity a colleague should see. Without one,
        fall back to a real number -- the user's own outgoing caller ID,
        else the default one -- and only then to the client identity: an empty
        caller ID makes Twilio substitute an arbitrary number of its own,
        which reaches the callee's phone and the ledger as a bogus caller.
        """
        self.ensure_one()
        if self.twilio_exten.number:
            return self.twilio_exten.number
        callerid = self.env['connect.twilio.outgoing_callerid'].sudo()._active(self.twilio_outgoing_callerid).number
        if not callerid and self.username and self.domain:
            callerid = 'client:{}'.format(self.get_client_identity())
        logger.warning('No Twilio extension for PBX user %s. Caller ID available: %s', self.id, bool(callerid))
        return callerid or ''

    @api.model
    def get_user_by_uri(self, userinfo):
        """Lookup connect.user by SIP/client URI using username."""
        if not userinfo:
            return super().get_user_by_uri(userinfo)
        # Other providers pass their own addresses here, such as
        # client:alice@infobip. The same name there can be another employee.
        re_call_uri = re.compile(r'^(?:sip|client):([^@]+)@[^@:;?]+\.twilio\.com(?:[:;?]|$)')
        found_username = re_call_uri.search(userinfo)
        if found_username:
            user = self.env['connect.user'].search([
                ('username', '=', found_username.group(1))])
            if user:
                debug(self, 'Found PBX user by Twilio URI')
                return user
        return super().get_user_by_uri(userinfo)

    sid = fields.Char('SID', readonly=True, copy=False)
    twilio_sip_managed = fields.Boolean('Credential created by Connect', readonly=True, copy=False)
    password = fields.Char(
        groups="connect.group_admin,connect.group_user"
    )
    domain = fields.Many2one(
        'connect.twilio.domain',
        ondelete='restrict',
        default=lambda self: self._default_twilio_domain(),
    )

    @api.model
    def _default_twilio_domain(self):
        # During module installation on a database with existing
        # connect.user rows the new column is initialized before the
        # domain table exists — return no default in that case.
        self.env.cr.execute(
            "SELECT 1 FROM information_schema.tables"
            " WHERE table_name = 'connect_twilio_domain'")
        if not self.env.cr.fetchone():
            return False
        return self.env['connect.twilio.domain'].search(
            [('subdomain', 'not like', 'byoc')], limit=1)
    twilio_sip_auto_answer = fields.Boolean(
        'SIP Auto Answer', help='Request X-AUTOANSWER on your own SIP click-to-call leg only.')
    twilio_mobile_fallback = fields.Boolean('Mobile fallback')
    twilio_mobile_number = fields.Char('Mobile number', help='International number, including + and country code.')
    twilio_mobile_timeout = fields.Integer('Mobile ring timeout', default=25)
    sip_enabled = fields.Boolean('SIP Phone Enabled')
    sip_priority = fields.Selection(
        [('1', '1'), ('2', '2')], required=True, default='2'
    )
    # Enabled out of the box only when Twilio is the sole telephony module;
    # in multi-provider databases the admin enables the Twilio web phone
    # explicitly per user.
    client_enabled = fields.Boolean(
        'Web Phone Enabled',
        default=lambda self: self._twilio_is_only_provider())
    client_priority = fields.Selection(
        [('1', '1'), ('2', '2')], required=True, default='1'
    )
    sip_ring_timeout = fields.Integer(
        required=True, default=30, string='SIP ring timeout'
    )
    client_ring_timeout = fields.Integer(
        required=True, default=10, string='Web client ring timeout'
    )
    uri = fields.Char('SIP URI', compute='_get_sip_uri')
    connect_uri = fields.Char(
        'SIP Connect URI', compute='_get_sip_uri'
    )
    application = fields.Many2one('connect.twilio.twiml')
    whatsapp_sender_id = fields.Many2one(
        'connect.whatsapp_sender',
        string='WhatsApp Sender',
        ondelete='set null',
        domain=[('no_sync', '=', False), ('status', '=', 'ONLINE')],
    )
    twilio_edge = fields.Selection(
        selection=SIP_TWILIO_EDGES,
        required=True,
        default='roaming',
    )

    @api.depends('username', 'domain.subdomain', 'twilio_edge')
    def _get_sip_uri(self):
        settings = self.env['connect.settings']
        default_edge = settings.get_param('twilio_edge') or 'roaming'
        for rec in self:
            edge = rec.twilio_edge or default_edge
            rec.uri = '{}@{}'.format(
                rec.username, rec.domain.domain_name
            )
            if edge == 'roaming':
                rec.connect_uri = '{}@{}'.format(
                    rec.username, rec.domain.domain_name
                )
            else:
                rec.connect_uri = '{}@{}.sip.{}.twilio.com'.format(
                    rec.username, rec.domain.subdomain, edge
                )

    def _sip_credentials(self, *, change=False):
        self.ensure_one()
        require_admin(self)
        domain = self.domain
        settings = self.env['connect.settings']
        if (not domain or not valid_sid(domain.cred_list_sid, 'CL') or not valid_sid(domain.sid, 'SD')
                or domain.twilio_account_sid and domain.twilio_account_sid != account_sid(self.env)):
            raise ValidationError('Link a SIP domain from this account before managing credentials.')
        if change and not settings.get_param('twilio_auto_sync'):
            raise ValidationError('Enable managed changes in Twilio settings before managing SIP credentials.')
        return settings.get_client().sip.credential_lists(domain.cred_list_sid).credentials

    def _validate_sip_credential(self, row):
        if (not row or row.account_sid != account_sid(self.env) or not valid_sid(row.sid, 'CR')
                or row.credential_list_sid != self.domain.cred_list_sid or row.username != self.username
                or self.sid and self.sid != row.sid):
            raise ValidationError('Check the username, list and credential in the active Twilio account.')
        return row.sid

    def action_twilio_link_credential(self):
        credentials = self._sip_credentials()
        if self.sid or not self.sip_enabled or not self.username:
            raise ValidationError('Select an enabled SIP user without an assigned credential.')
        matches = [row for row in read_pages(credentials, 'SIP credentials') if row.username == self.username]
        if len(matches) != 1:
            raise ValidationError('No unique SIP credential matches this username.')
        self._bind_sip_credential(self._validate_sip_credential(matches[0]))
        return True

    def _bind_sip_credential(self, sid, managed=False):
        super(User, self).write({'sid': sid, 'twilio_sip_managed': managed})

    def _save_sip_password(self, password):
        credentials = self._sip_credentials(change=True)
        if not self.sip_enabled or not self.username:
            raise ValidationError('Enable the SIP phone before setting a password.')
        if (len(password) < 12 or not any(c.isdigit() for c in password)
                or not any(c.islower() for c in password) or not any(c.isupper() for c in password)):
            raise ValidationError('Use at least 12 characters with uppercase and lowercase letters and a digit.')
        if self.sid:
            if not valid_sid(self.sid, 'CR'):
                raise ValidationError('Invalid SIP credential SID.')
            endpoint = credentials(self.sid)
            self._validate_sip_credential(api_request('SIP credential', endpoint.fetch))
            self._validate_sip_credential(api_request('SIP password change', endpoint.update, password=password))
        else:
            row = api_request('SIP credential creation', credentials.create,
                              username=self.username, password=password)
            self._bind_sip_credential(self._validate_sip_credential(row), managed=True)

    def delete_sip_account(self):
        credentials = self._sip_credentials(change=True)
        if not self.twilio_sip_managed or not valid_sid(self.sid, 'CR'):
            raise ValidationError('Only a credential created by Connect can be removed here.')
        endpoint = credentials(self.sid)
        row = api_request('SIP credential', endpoint.fetch, allow_missing=True)
        # A credential already removed in Twilio must not keep the employee bound to it.
        if row is not None:
            self._validate_sip_credential(row)
            if not api_request('SIP credential removal', endpoint.delete):
                raise ValidationError('Verify the credential in Twilio before retrying.')
        self._bind_sip_credential(False)
        super(User, self).write({'password': False})
        return True

    @staticmethod
    def generate_twilio_password():
        random = secrets.SystemRandom()
        chars = [random.choice(group) for group in (string.ascii_lowercase, string.ascii_uppercase, string.digits)]
        chars += random.choices(string.ascii_letters + string.digits, k=13)
        random.shuffle(chars)
        return ''.join(chars)

    @api.model_create_multi
    def create(self, vals_list):
        if (any('twilio_sip_managed' in values or values.get('sid') for values in vals_list)
                or any(self.env.context.get('default_' + key) for key in ('twilio_sip_managed', 'sid', 'password'))):
            raise ValidationError('Use the Twilio credential actions to link an existing SIP user.')
        records = super().create([dict(values, password='****') if values.get('password') else values
                                  for values in vals_list])
        if not self.env.context.get('no_twilio_create') and not self.env.context.get('skip_create_credential'):
            for rec, values in zip(records, vals_list):
                if values.get('password'):
                    rec._save_sip_password(values['password'])
        return records

    def _twilio_foreign_credential(self):
        account = self.env['connect.settings'].get_param('account_sid')
        owner = self.domain.twilio_account_sid
        return bool(self.sid and account and owner and owner != account)

    def write(self, vals):
        if {'sid', 'twilio_sip_managed'}.intersection(vals):
            raise ValidationError('Use the Twilio credential actions to manage a SIP binding.')
        moved = self.filtered(lambda rec: 'domain' in vals and rec.sid and rec.domain.id != vals['domain'])
        if any(not rec._twilio_foreign_credential() for rec in moved):
            raise ValidationError('A SIP credential belongs to its original domain.')
        if 'username' in vals and any(
                rec.username and rec.username != vals['username'] for rec in self):
            raise ValidationError('Username cannot be changed!')
        if moved:
            # The active account cannot reach the old credential. Forget it here
            # so the employee can work in the new account. Twilio is unchanged.
            super(User, moved).write({'sid': False, 'twilio_sip_managed': False, 'password': False})
        password = vals.get('password')
        if password and password != '****':
            self.ensure_one()
            result = super().write(dict(vals, password='****'))
            self._save_sip_password(password)
        else:
            result = super().write(vals)
        if 'user' in vals:
            invalidate_read_access(self.env, 'connect.twilio.queue', 'connect.twilio.queue.entry')
        return result

    def unlink(self):
        result = super().unlink()
        invalidate_read_access(self.env, 'connect.twilio.queue', 'connect.twilio.queue.entry')
        return result

    @api.ondelete(at_uninstall=False)
    def _unlink_if_sip_managed(self):
        if self.filtered('twilio_sip_managed'):
            raise ValidationError('Remove the managed Twilio SIP credential before deleting this employee.')

    def render_client(self, response, request, params):
        caller_name = self._get_caller_name(request, params)
        callerId = self._get_caller_id(request, params)
        api_url = (
            self.env['connect.settings']
            .sudo()
            .get_param('api_url')
        )
        edge = (
            self.env['connect.settings']
            .sudo()
            .get_param('twilio_edge')
        )
        record_status_url = urljoin(
            api_url,
            'twilio/webhook/recordingstatus#e={}&rp=ct,rt,5xx&rc=2'.format(edge),
        )
        status_url = urljoin(
            api_url,
            'twilio/webhook/callstatus#e={}'.format(edge),
        )
        dial_client_kwargs = {
            'timeout': params.get('ring_timeout', self.client_ring_timeout),
            'callerId': callerId,
            'action': (
                params.get('dial_action_url') or self._get_dial_action_url()
            ),
        }
        if self.record_calls or params.get('record_calls'):
            dial_client_kwargs.update(
                {
                    'record': 'record-from-answer',
                    'recordingStatusCallbackEvent': 'completed absent',
                    'recordingStatusCallback': record_status_url,
                }
            )
        dial_client = Dial(**dial_client_kwargs)
        client = Client(
            statusCallbackEvent='initiated answered completed',
            statusCallback=status_url,
        )
        client.identity(self.get_client_identity())
        # Twilio E.164-prefixes a bare extension used as caller ID, so the
        # web phone is handed '+101' for a call from extension 101. Only that
        # case needs a hint -- the widget prefers this parameter over the From
        # Twilio reports, so every other caller ID is left to arrive as it is.
        if callerId and callerId.isdigit() and len(callerId) <= MAX_EXTEN_LEN:
            client.parameter(name='From', value=callerId)
        if caller_name:
            client.parameter(name='CallerName', value=caller_name)
        channels = self.env['connect.channel'].sudo()
        channel = (channels.search([('sid', '=', request['CallSid'])], limit=1)
                   if request.get('CallSid') else channels)
        call = channel.call
        if call and call.partner:
            partner_id = call.partner.id
            if not caller_name:
                # An address contact can have no name of its own.
                client.parameter(
                    name="CallerName", value=call.partner.name or call.partner.display_name
                )
        elif channel and channel.caller_user:
            partner_id = channel.caller_user.partner_id.id
            if not caller_name:
                client.parameter(
                    name="CallerName",
                    value=channel.caller_user.partner_id.name,
                )
        else:
            partner_id = False
        client.parameter(name='Partner', value=partner_id)
        dial_client.append(client)
        response.append(dial_client)

    def render_sip(self, response, request, params):
        callerId = self._get_caller_id(request, params)
        api_url = (
            self.env['connect.settings']
            .sudo()
            .get_param('api_url')
        )
        edge = self.env['connect.settings'].get_param('twilio_edge')
        record_status_url = urljoin(
            api_url,
            'twilio/webhook/recordingstatus#e={}&rp=ct,rt,5xx&rc=2'.format(edge),
        )
        status_url = urljoin(
            api_url,
            'twilio/webhook/callstatus#e={}'.format(edge),
        )
        dial_sip_kwargs = {
            'timeout': params.get('ring_timeout', self.sip_ring_timeout),
            'callerId': callerId,
            'action': (
                params.get('dial_action_url') or self._get_dial_action_url()
            ),
        }
        if self.record_calls or params.get('record_calls'):
            dial_sip_kwargs.update(
                {
                    'recordingStatusCallbackEvent': 'completed absent',
                    'recordingStatusCallback': record_status_url,
                    'record': 'record-from-answer-dual',
                }
            )
        dial_sip = Dial(**dial_sip_kwargs)
        dial_sip.sip(
            'sip:{}'.format(self.uri),
            statusCallbackEvent='initiated answered completed',
            statusCallback=status_url,
        )
        response.append(dial_sip)

    @api.constrains('twilio_mobile_fallback', 'twilio_mobile_number', 'twilio_mobile_timeout')
    def _manage_mobile_fallback(self):
        flows = self.env['connect.twilio.user_callflow']
        for user in self:
            mobile = flows.search([('user', '=', user.id), ('callflow_type', '=', 'mobile')])
            if not user.twilio_mobile_fallback:
                mobile.unlink()
                continue
            if not re.fullmatch(r'\+[1-9][0-9]{6,14}', user.twilio_mobile_number or ''):
                raise ValidationError('Enter the mobile fallback number in E.164 format, for example +12025550129.')
            if not 5 <= user.twilio_mobile_timeout <= 60:
                raise ValidationError('Mobile ring timeout must be between 5 and 60 seconds.')
            if not mobile:
                flows.create({'user': user.id, 'prio': 5, 'callflow_type': 'mobile',
                              'method': '_render_twilio_mobile'})

    def _mobile_caller_id(self, request, call):
        # Mobile forwarding is a separate PSTN call. Never loop it back
        # through a local DID or use it for WhatsApp.
        number = self.twilio_mobile_number
        addresses = [request.get(key) or '' for key in ('Caller', 'From', 'To', 'Called')]
        if (not self.twilio_mobile_fallback or not number or number in addresses
                or not self.env['connect.settings'].get_param('twilio_verify_requests')
                or call.call_type == 'whatsapp' or any(a.startswith('whatsapp:') for a in addresses)
                or self.env['connect.twilio.number'].sudo().search_count([('phone_number', '=', number)])):
            return False
        caller = self.env['connect.twilio.outgoing_callerid'].sudo()._active(self.twilio_outgoing_callerid).number
        return caller if caller != number else False

    def _render_twilio_mobile(self, response, request, params):
        settings = self.env['connect.settings']
        api_url = settings.get_param('api_url')
        edge = settings.get_param('twilio_edge')
        attrs = {
            'caller_id': params['mobile_caller_id'], 'timeout': self.twilio_mobile_timeout,
            'time_limit': int(settings.get_param('call_duration_limit')),
            'action': params.get('dial_action_url') or self._get_dial_action_url(),
        }
        if self.record_calls:
            attrs.update(record='record-from-answer-dual', recording_status_callback_event='completed absent', recording_status_callback=urljoin(
                api_url, 'twilio/webhook/recordingstatus#e=%s&rp=ct,rt,5xx&rc=2' % edge))
        response.dial(**attrs).number(
            self.twilio_mobile_number, status_callback_event='initiated ringing answered completed',
            status_callback=urljoin(api_url, 'twilio/webhook/callstatus#e=%s' % edge))

    def render_voicemail_prompt(self):
        self.ensure_one()
        environment = PromptEnvironment()
        template = environment.from_string(self.voicemail_prompt or '')
        return template.render({'user': self})

    def get_greeting_message(self, response):
        self.ensure_one()
        response.say(
            self.greeting_message,
            language=self.language or 'en-US',
            voice=self.voice or 'Woman',
        )

    def get_voicemail_prompt(self, response):
        self.ensure_one()
        try:
            voicemail_prompt = self.render_voicemail_prompt()
        except (TemplateError, UserError, ArithmeticError, AttributeError, LookupError, TypeError, ValueError) as exc:
            # A broken prompt must not cost the caller their message. Jinja
            # passes expression errors through, such as text plus an empty field.
            logger.error('Voicemail prompt of Connect user %s failed (%s)', self.id, type(exc).__name__)
            voicemail_prompt = ''
        if not voicemail_prompt.strip():
            # A cleared prompt still records after the tone.
            return
        response.say(
            voicemail_prompt,
            language=self.language or 'en-US',
            voice=self.voice or 'Woman',
        )

    def render_voicemail(self, response, request, params):
        api_url = (
            self.env['connect.settings']
            .sudo()
            .get_param('api_url')
        )
        edge = (
            self.env['connect.settings']
            .sudo()
            .get_param('twilio_edge')
        )
        voicemail_record_status_url = urljoin(
            api_url,
            'twilio/webhook/vm_recordingstatus#e={}&rp=ct,rt,5xx&rc=2'.format(edge),
        )
        self.get_voicemail_prompt(response)
        # Without an action Twilio posts the finishing key to the current
        # document. After an IVR choice that is the gather URL, which would
        # reject the key and play the menu again.
        response.record(
            action=params.get('dial_action_url') or self._get_dial_action_url(),
            method='POST',
            maxLength=120,
            finishOnKey='#',
            playBeep=True,
            recordingStatusCallbackEvent='completed absent', recordingStatusCallback=voicemail_record_status_url,
        )

    def render(self, request=None, params=None):
        self.ensure_one()
        request = request or {}
        params = dict(params or {})
        channels = self.env['connect.channel'].sudo()
        channel = (channels.search([('sid', '=', request['CallSid'])], limit=1)
                   if request.get('CallSid') else channels)
        call = channel.call
        params['mobile_caller_id'] = self._mobile_caller_id(request, call)
        destinations = [('user', '=', self.id)]
        if not params['mobile_caller_id']:
            destinations.append(('callflow_type', '!=', 'mobile'))
        response = VoiceResponse()
        if call:
            done_callflow_ids = (
                self.env['connect.twilio.user_callflow_call']
                .sudo()
                .search([('call', '=', call.id)])
                .mapped('callflow')
                .mapped('id')
            )
            if not done_callflow_ids and self.greeting_message:
                self.get_greeting_message(response)
            next_call_flow = (
                self.env['connect.twilio.user_callflow']
                .sudo()
                .search(
                    destinations + [('id', 'not in', done_callflow_ids)],
                    order='prio',
                    limit=1,
                )
            )
            if next_call_flow:
                self.env['connect.twilio.user_callflow_call'].sudo().create(
                    {
                        'call': call.id,
                        'callflow': next_call_flow.id,
                    }
                )
                getattr(self, next_call_flow.method)(
                    response, request, params
                )
                debug(self, 'Rendered Twilio user call flow')
                return response.to_xml()
            else:
                callflows = (
                    self.env['connect.twilio.user_callflow_call']
                    .sudo()
                    .search([('call', '=', call.id)])
                )
                callflows.sudo().unlink()
                response.hangup()
                return response.to_xml()
        else:
            # No ledger call to walk against: the click-to-call originate path
            # builds the dialplan before the channel exists. Only the first
            # callflow can ever run from here -- Twilio makes every verb after
            # a <Dial> with an action URL unreachable -- so render just that
            # one and carry the callflows already dialed in the action URL.
            # Without that the walk restarts on every action callback and
            # rings the very same device again.
            done_ids = self._parse_done_callflows(request)
            next_flow = (
                self.env['connect.twilio.user_callflow']
                .sudo()
                .search(
                    destinations + [('id', 'not in', done_ids)],
                    order='prio',
                    limit=1,
                )
            )
            if not next_flow:
                response.hangup()
                return response.to_xml()
            params = dict(params or {})
            params['dial_action_url'] = self._get_dial_action_url(
                done_ids + [next_flow.id]
            )
            getattr(self, next_flow.method)(response, request, params)
            debug(self, 'Rendered Twilio dial continuation')
            return response.to_xml()

    def _get_dial_action_url(self, done_callflows=None):
        """URL Twilio requests when a <Dial> of this user's callflow ends.

        ``done_callflows`` carries the ids already dialed, so the walk can
        resume correctly even before the ledger call exists.
        """
        self.ensure_one()
        settings = self.env['connect.settings'].sudo()
        api_url = settings.get_param('api_url')
        edge = settings.get_param('twilio_edge')
        path = 'twilio/webhook/connect.user/call_action/{}'.format(self.id)
        if done_callflows:
            path += '?done_callflows={}'.format(
                ','.join(str(flow_id) for flow_id in done_callflows)
            )
        return urljoin(api_url, '{}#e={}'.format(path, edge))

    @api.model
    def _parse_done_callflows(self, request):
        """Callflow ids the action URL reports as already dialed."""
        raw = str((request or {}).get('done_callflows') or '')
        return [
            int(chunk) for chunk in raw.split(',')
            if chunk.strip().isdigit()
        ]

    def get_client_identity(self):
        return '{}@{}'.format(
            self.username, self.domain.domain_name
        )

    @api.model
    def get_client_token(self):
        try:
            has_user_group = self.env.user.has_group(
                'connect.group_user'
            )
            has_admin_group = self.env.user.has_group(
                'connect.group_admin'
            )
            if not (has_user_group or has_admin_group):
                return {'token': False}
            user = self.search(
                [('user', '=', self.env.user.id)]
            )
            if not user:
                logger.info(
                    "User %s not found!", self.env.user.id
                )
                return {'token': False}
            if not user.client_enabled:
                logger.info(
                    "Client for user %s not enabled!",
                    self.env.user.id,
                )
                return {'token': False}
            if not (user.username and user.domain):
                logger.info(
                    "Twilio username/domain not set for user %s!",
                    self.env.user.id,
                )
                return {'token': False}
            account_sid = (
                self.env['connect.settings']
                .sudo()
                .get_param('account_sid')
            )
            api_key = (
                self.env['connect.settings']
                .sudo()
                .get_param('twilio_api_key')
            )
            api_secret = (
                self.env['connect.settings']
                .sudo()
                .get_param('twilio_api_secret')
            )
            if not (account_sid and api_key and api_secret):
                # The web client also asks during initial setup.
                return {'token': False}
            application = (user.application if user.application.sid else user.domain.application).sudo()
            if application.twilio_account_sid and application.twilio_account_sid != account_sid:
                return {'token': False}
            identity = user.get_client_identity()
            token = AccessToken(
                account_sid,
                api_key,
                api_secret,
                identity=identity,
                ttl=3600,
                region=self.env['connect.settings']
                .sudo()
                .get_param('twilio_region'),
            )
            voice_grant = VoiceGrant(
                outgoing_application_sid=application.sid,
                outgoing_application_params={},
                incoming_allow=True,
            )
            token.add_grant(voice_grant)
            return {
                'token': token.to_jwt(),
                # A fresh install has no published application. The phone then
                # registers and rings, but Twilio has no route for its own calls.
                'outgoing': bool(application.sid),
                'browser_whatsapp': region(self.env) == 'us1' and bool(
                    self.env['connect.settings'].sudo().get_param('twilio_browser_whatsapp')),
                'voice_messages': region(self.env) != 'au1' and bool(
                    self.env['connect.settings'].sudo().get_param('twilio_sdk_messages')),
                'edge': (
                    user.twilio_edge
                    or self.env['connect.settings']
                    .sudo()
                    .get_param('twilio_edge')
                ),
                # The softphone shows the recording state from this the moment
                # a call is answered. Twilio only lists the recording once the
                # far end picks up, so asking the API is always late; this flag
                # is what decides recording in every path the web phone uses --
                # outgoing (connect.settings.originate_call), the user's own
                # dial TwiML and the SIP domain handler -- so it is the right
                # answer to show immediately. The Twilio sync still runs and
                # corrects it if recording did not actually start.
                'record_calls': bool(user.record_calls),
                # Shown in the softphone header ("· ext 101") and under the
                # favourites grid ("Calls you place show +1 555 0100"), so the
                # user can see which identity the phone is and what the far
                # end will see, without leaving the panel.
                'exten': user.twilio_exten_number or '',
                'outgoing_callerid': (
                    self.env['connect.twilio.outgoing_callerid'].sudo()._active(user.twilio_outgoing_callerid).number
                    or ''
                ),
            }
        except Exception as e:
            logger.warning('Could not issue Twilio browser token (%s)', type(e).__name__)
            return {'error': 'Could not issue the web phone token. Check Twilio credentials and the phone application.'}

    def _get_caller_id(self, request, params):
        caller_user = self.env['connect.user'].get_user_by_uri(
            request.get('Caller')
        )
        if caller_user:
            callerId = caller_user.twilio_caller_id()
        else:
            # A later step of the same click-to-call reports extension 101 as +101.
            callerId = self.env['connect.channel']._twilio_strip_exten_plus(request.get('Caller'))
        return callerId

    def _get_caller_name(self, request, params):
        caller_user = self.env['connect.user'].get_user_by_uri(
            request.get('Caller')
        )
        caller_name = params.get('CallerName', False)
        if caller_user:
            caller_name = caller_user.name
        return caller_name

    # Installing Twilio over existing PBX users fills the switches without
    # running constraints. The username completes the account, so build the
    # call flow then as well.
    @api.constrains('sip_enabled', 'sip_priority', 'username')
    def _manage_sip_callflow(self):
        for user in self:
            user._manage_channel_callflow('sip', user.sip_enabled)

    @api.constrains('client_enabled', 'client_priority', 'username')
    def _manage_client_callflow(self):
        for user in self:
            user._manage_channel_callflow('client', user.client_enabled)

    @api.constrains('voicemail_enabled', 'username')
    def _manage_voicemail_enabled(self):
        flows = self.env['connect.twilio.user_callflow']
        for user in self:
            voicemail = flows.search([
                ('user', '=', user.id),
                ('callflow_type', '=', 'voicemail'),
            ])
            if not user.voicemail_enabled:
                voicemail.unlink()
            elif not voicemail:
                flows.create({
                    'user': user.id,
                    'prio': 10,
                    'callflow_type': 'voicemail',
                    'method': 'render_voicemail',
                })

    def _manage_channel_callflow(self, channel, enable):
        if enable:
            callflow = self.env['connect.twilio.user_callflow'].search(
                [
                    ('user', '=', self.id),
                    ('callflow_type', '=', channel),
                ]
            )
            if not callflow:
                self.env['connect.twilio.user_callflow'].create(
                    {
                        'user': self.id,
                        'callflow_type': channel,
                        'prio': int(
                            getattr(
                                self, '{}_priority'.format(channel)
                            )
                        ),
                        'method': 'render_{}'.format(channel),
                    }
                )
            else:
                callflow.prio = getattr(
                    self, '{}_priority'.format(channel)
                )
        else:
            self.env['connect.twilio.user_callflow'].search(
                [
                    ('user', '=', self.id),
                    ('callflow_type', '=', channel),
                ]
            ).unlink()

    @api.onchange('domain')
    def _restrict_sip_domain_change(self):
        if self.sip_enabled and self.sid and not self._origin._twilio_foreign_credential():
            raise ValidationError(
                'A SIP credential belongs to its original domain.'
            )

    @api.onchange('sip_enabled')
    def _make_blank_password(self):
        if self.sip_enabled:
            self.password = ''

    @api.model
    def on_call_action(self, record_id, request):
        user = self.browse(record_id)
        user._record_done_callflows(request)
        if user._is_call_action_final(request):
            user._clear_done_callflows(request)
            response = VoiceResponse()
            response.hangup()
            return response.to_xml()
        return user.render(request)

    def _clear_done_callflows(self, request):
        """Drop the walk bookkeeping once the call stops progressing."""
        self.ensure_one()
        if not request.get('CallSid'):
            return
        channel = self.env['connect.channel'].sudo().search(
            [('sid', '=', request['CallSid'])], limit=1
        )
        call = channel.call
        if not call:
            return
        self.env['connect.twilio.user_callflow_call'].sudo().search(
            [('call', '=', call.id)]
        ).unlink()

    def _record_done_callflows(self, request):
        """Log the callflows the originate path already dialed.

        connect.settings.originate_call renders the dialplan before the
        channel exists, so render() cannot log the callflows it used there.
        The action URL carries the ids instead; folding them into the ledger
        here keeps the stateful walk from ringing the same device twice.
        """
        self.ensure_one()
        callflow_ids = self._parse_done_callflows(request)
        if not callflow_ids or not request.get('CallSid'):
            return
        channel = self.env['connect.channel'].sudo().search(
            [('sid', '=', request['CallSid'])], limit=1
        )
        call = channel.call
        if not call:
            return
        done = self.env['connect.twilio.user_callflow_call'].sudo()
        already = done.search([('call', '=', call.id)]).mapped('callflow').ids
        missing = self.env['connect.twilio.user_callflow'].sudo().browse(
            [i for i in callflow_ids if i not in already]
        ).exists()
        if missing:
            done.create([
                {'call': call.id, 'callflow': flow.id} for flow in missing
            ])

    def _is_call_action_final(self, request):
        """Whether the callflow walk must stop at this <Dial> action callback.

        Twilio reports the parent leg in CallStatus -- still 'in-progress'
        while the caller is on the line -- and the outcome of the dialed leg
        in DialCallStatus. Only a leg that was never picked up may move on to
        the next device: one that was answered and then hung up has to end the
        call instead of ringing the rest of the callflow.
        """
        parent_status = request.get('CallStatus')
        if parent_status in ('completed', 'canceled', 'busy', 'failed',
                             'no-answer'):
            return True
        dial_status = request.get('DialCallStatus')
        if dial_status:
            return dial_status not in ('busy', 'no-answer', 'failed')
        return False
