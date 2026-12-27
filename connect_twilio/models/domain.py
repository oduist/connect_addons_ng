# -*- coding: utf-8 -*-

import logging
import re
from urllib.parse import urljoin
from odoo import fields, models, api, release
if release.version_info[0] >= 19:
    from odoo.models import Constraint
from odoo.exceptions import AccessError, ValidationError
from twilio.twiml.voice_response import Dial, VoiceResponse
from odoo.addons.connect.models.settings import debug
from .settings import TWILIO_EDGES
from .twilio_api import (
    account_sid, callback_url, read_pages, reload_form, request as api_request, require_admin,
    valid_sid, verified_callbacks,
)
from .whatsapp import dial_whatsapp


logger = logging.getLogger(__name__)


class Domain(models.Model):
    _name = "connect.twilio.domain"
    _rec_name = "friendly_name"
    _description = "Twilio Domain"
    _order = "friendly_name"

    sid = fields.Char("SID", readonly=True, copy=False)
    twilio_account_sid = fields.Char(readonly=True, copy=False)
    twilio_provisioned = fields.Boolean('Created by Connect', readonly=True, copy=False)
    twilio_link_sid = fields.Char("Existing SIP domain SID", copy=False, groups='connect.group_admin')
    application = fields.Many2one(
        "connect.twilio.twiml",
        ondelete="restrict",
        required=True,
        default=lambda self: self.get_domain_app(),
    )
    cred_list_sid = fields.Char("Cred List SID", readonly=True, copy=False, groups="connect.group_admin")
    subdomain = fields.Char(required=True)
    domain_name = fields.Char(compute="_get_domain_name")
    edge_domains = fields.Text(compute="_get_domain_name")
    friendly_name = fields.Char(required=True)
    sip_registration = fields.Boolean("SIP Registration", readonly=True, default=True)
    delete_protection = fields.Boolean(default=True)
    twilio_remove_empty_list = fields.Boolean('Also remove the empty credential list', copy=False,
                                               groups='connect.group_admin')
    _binding_fields = frozenset({'sid', 'cred_list_sid', 'twilio_account_sid', 'twilio_provisioned'})

    # NB: this was misspelled `_sql_constrains` (no 't'), so the UNIQUE
    # constraint was never registered and duplicate subdomains slipped
    # through. Use the same version-conditional form as the other models.
    if release.version_info[0] >= 19:
        _uniq_subdomain = Constraint(
            'UNIQUE(subdomain)', 'This subdomain is already used!')
    else:
        _sql_constraints = [
            ("uniq_subdomain", "UNIQUE(subdomain)", "This subdomain is already used!")
        ]

    @api.depends('subdomain')
    def _get_domain_name(self):
        edges = [v[0] for v in TWILIO_EDGES if v[0] != 'roaming']
        for rec in self:
            if rec.subdomain:
                rec.domain_name = rec.subdomain + ".sip.twilio.com"
                rec.edge_domains = '\n'.join(['{}.sip.{}.twilio.com'.format(
                    rec.subdomain, edge) for edge in edges])
            else:
                rec.domain_name = ''
                rec.edge_domains = ''

    def get_domain_app(self):
        # Keep the built-in handler available even after a local draft was removed.
        app = self.env["connect.twilio.twiml"].search(
            [
                ("code_type", "=", "model_method"),
                ("model", "=", "connect.twilio.domain"),
                ("method", "=", "route_call"),
            ],
            limit=1,
        )
        if not app:
            app = self.env["connect.twilio.twiml"].with_context(twilio_local_draft=True).create(
                {
                    "model": "connect.twilio.domain",
                    "method": "route_call",
                    "code_type": "model_method",
                    "name": "SIP Domains calls",
                    "description": "Required application!",
                }
            )
        return app

    def _domain_account(self):
        self.ensure_one()
        require_admin(self)
        account = account_sid(self.env)
        if self.twilio_account_sid and self.twilio_account_sid != account:
            raise ValidationError('This SIP domain belongs to a different account.')
        if not re.fullmatch(r'[a-z0-9][a-z0-9-]*', self.subdomain or ''):
            raise ValidationError('Enter the lowercase SIP subdomain without a host suffix.')
        return account

    def _bind_domain(self, domain, account, credential_list, *, provisioned=False):
        if (domain.account_sid != account or not valid_sid(domain.sid, 'SD')
                or domain.domain_name != self.domain_name or not valid_sid(credential_list, 'CL')):
            raise ValidationError('Twilio returned another domain, account or credential list.')
        if self.search_count([('sid', '=', domain.sid), ('id', '!=', self.id)]):
            raise ValidationError('This domain is already linked in Odoo.')
        super().write({'sid': domain.sid, 'twilio_account_sid': account, 'twilio_provisioned': provisioned,
                       'cred_list_sid': credential_list, 'twilio_link_sid': False})

    def action_twilio_link_domain(self):
        """Read an explicit domain and attach one unambiguous, shared credential list."""
        account = self._domain_account()
        # Older releases stored the SID without its account. Verify and bind that same domain.
        link_sid = self.sid or self.twilio_link_sid
        if self.sid and self.twilio_account_sid or not valid_sid(link_sid, 'SD'):
            raise ValidationError('Enter an existing SIP domain SID on an unlinked domain.')
        client = self.env['connect.settings'].get_client()
        endpoint = client.sip.domains(link_sid)
        domain = api_request('SIP domain', endpoint.fetch)
        if (domain.sid != link_sid or domain.account_sid != account
                or domain.domain_name != self.domain_name):
            raise ValidationError('The SIP domain does not match the requested name and SID.')
        registers = read_pages(endpoint.auth.registrations.credential_list_mappings, 'SIP registrations')
        calls = read_pages(endpoint.auth.calls.credential_list_mappings, 'SIP invitations')
        if (len(registers) != 1 or len(calls) != 1 or registers[0].sid != calls[0].sid
                or registers[0].account_sid != account or calls[0].account_sid != account):
            raise ValidationError('Link exactly one common credential list for REGISTER and INVITE in Twilio.')
        credential_list = registers[0].sid
        if not valid_sid(credential_list, 'CL'):
            raise ValidationError('Invalid SIP credential list.')
        credentials = read_pages(client.sip.credential_lists(credential_list).credentials, 'SIP credentials')
        links = {}
        for credential in credentials:
            if (credential.account_sid != account or credential.credential_list_sid != credential_list
                    or not valid_sid(credential.sid, 'CR') or not credential.username or credential.username in links):
                raise ValidationError('Review the SIP credentials for this domain.')
            links[credential.username] = credential.sid
        users = self.env['connect.user'].search([('domain', '=', self.id), ('sip_enabled', '=', True)])
        if any(user.sid and links.get(user.username) != user.sid for user in users):
            raise ValidationError('An assigned SIP credential conflicts with this domain.')
        self._bind_domain(domain, account, credential_list)
        for user in users.filtered(lambda record: not record.sid and record.username in links):
            user._bind_sip_credential(links[user.username])
        return reload_form()

    def action_twilio_create_domain(self):
        """Explicit provisioning only. On a partial response, reconcile in Twilio first."""
        account = self._domain_account()
        settings = self.env['connect.settings']
        if self.sid or self.twilio_link_sid or not settings.sudo().get_param('twilio_allow_routing'):
            raise ValidationError('Enable routing changes and select an unlinked SIP domain.')
        verified_callbacks(self.env)
        self.application._check_binding()
        if self.application.twilio_linked:
            raise ValidationError('Publish the local TwiML application before using it on a SIP domain.')
        path = 'twiml/%s' % self.application.id
        fallback = settings.get_param('api_fallback_url')
        kwargs = {'friendly_name': self.friendly_name, 'domain_name': self.domain_name, 'sip_registration': True,
                  'voice_url': callback_url(self.env, path), 'voice_method': 'POST',
                  'voice_status_callback_url': callback_url(self.env, 'callstatus'),
                  'voice_status_callback_method': 'POST'}
        if fallback:
            kwargs.update(voice_fallback_url=callback_url(self.env, path, base=fallback), voice_fallback_method='POST')
        client = settings.get_client()
        domain = api_request('creating SIP domain', client.sip.domains.create, **kwargs)
        if domain.account_sid != account or not valid_sid(domain.sid, 'SD') or domain.domain_name != self.domain_name:
            raise ValidationError('Check the new SIP domain in Twilio before retrying.')
        credentials = api_request('creating SIP credential list', client.sip.credential_lists.create,
                                  friendly_name=domain.sid)
        if credentials.account_sid != account or not valid_sid(credentials.sid, 'CL'):
            raise ValidationError('Check the new SIP credential list in Twilio before retrying.')
        auth = client.sip.domains(domain.sid).auth
        for mapping in (auth.registrations, auth.calls):
            row = api_request('mapping SIP credential list', mapping.credential_list_mappings.create,
                              credential_list_sid=credentials.sid)
            if row.account_sid != account or row.sid != credentials.sid:
                raise ValidationError('Review the SIP credential mappings in Twilio before retrying.')
        self._bind_domain(domain, account, credentials.sid, provisioned=True)
        return reload_form()

    def action_twilio_retire_domain(self):
        account = self._domain_account()
        if (self.delete_protection or not self.twilio_provisioned or self.twilio_account_sid != account
                or not valid_sid(self.sid, 'SD') or not valid_sid(self.cred_list_sid, 'CL')
                or not self.env['connect.settings'].get_param('twilio_allow_routing')):
            raise ValidationError('Only a Connect-created, unprotected domain can be retired with routing enabled.')
        if self.env['connect.user'].sudo().with_context(active_test=False).search_count([('domain', '=', self.id)]):
            raise ValidationError('This domain still has assigned employees.')
        client = self.env['connect.settings'].get_client()
        endpoint = client.sip.domains(self.sid)
        remote = api_request('SIP domain', endpoint.fetch)
        if (remote.account_sid != account or remote.sid != self.sid or remote.domain_name != self.domain_name
                or remote.byoc_trunk_sid or 'IP_ACL' in str(remote.auth_type)):
            raise ValidationError('Check the current SIP domain ownership and authentication in Twilio.')
        self._check_sip_retirement(endpoint, account)
        auth = endpoint.auth
        for route in (auth.registrations, auth.calls):
            mappings = read_pages(route.credential_list_mappings, 'SIP mappings')
            if len(mappings) != 1 or mappings[0].sid != self.cred_list_sid or mappings[0].account_sid != account:
                raise ValidationError('SIP authentication has changed. Check the mappings in Twilio.')
        credentials = client.sip.credential_lists(self.cred_list_sid)
        if read_pages(credentials.credentials, 'SIP credentials'):
            raise ValidationError('This credential list is still in use.')
        if self.twilio_remove_empty_list:
            original = api_request('SIP credential list', credentials.fetch)
            domains = read_pages(client.sip.domains, 'SIP domains')
            if (original.account_sid != account or original.sid != self.cred_list_sid
                    or original.friendly_name != self.sid or len(domains) != 1
                    or domains[0].sid != self.sid or domains[0].account_sid != account
                    or read_pages(client.trunking.v1.trunks, 'SIP trunks')):
                raise ValidationError('Keep the list. Its exclusive use by this domain could not be verified.')
        operations = [route.credential_list_mappings(self.cred_list_sid).delete
                      for route in (auth.registrations, auth.calls)]
        operations.append(endpoint.delete)
        if self.twilio_remove_empty_list:
            operations.append(credentials.delete)
        for operation in operations:
            if not api_request('SIP domain retirement', operation):
                raise ValidationError('Check the domain, mappings and credential list before retrying.')
        super().write({'sid': False, 'cred_list_sid': False, 'twilio_provisioned': False,
                       'twilio_account_sid': False, 'twilio_remove_empty_list': False, 'delete_protection': True})
        return reload_form()

    @api.ondelete(at_uninstall=False)
    def _unlink_if_protected(self):
        if self.filtered('delete_protection'):
            raise ValidationError('Remove delete protection before removing a domain in Odoo.')

    @api.model_create_multi
    def create(self, vals_list):
        if (any(self._binding_fields.intersection(vals) for vals in vals_list)
                or any(self.env.context.get('default_' + key) for key in self._binding_fields)):
            raise AccessError('Use Link existing domain or Create in Twilio to bind a SIP domain.')
        return super().create(vals_list)

    def write(self, vals):
        if self._binding_fields.intersection(vals):
            raise AccessError('Use the SIP domain actions to change a binding.')
        if 'subdomain' in vals and any(rec.sid and rec.subdomain != vals['subdomain'] for rec in self):
            raise ValidationError('Keep the original subdomain on a linked Twilio domain.')
        return super().write(vals)

    @api.model
    def sync(self):
        require_admin(self)
        return self.env['connect.settings'].search([], limit=1).action_twilio_preview()

    @api.model
    def route_call(self, request, params={}):
        debug(self, 'Received Twilio domain call')
        # Create call + channel
        self.env["connect.call"].on_call_status(request)
        # A blind transfer points the other party's leg back at this same
        # application with the destination in `forward_to`, so that a
        # forwarded call is routed by exactly the rules below rather than by a
        # parallel implementation. Everything else about the request still
        # describes the live call, which is what the ledger wants.
        if request.get('forward_to') and any((request.get(key) or '').startswith('whatsapp:')
                                             for key in ('From', 'Caller', 'To', 'Called', 'forward_to')):
            return '<Response><Say>WhatsApp calls cannot be forwarded.</Say></Response>'
        to_val = request.get("forward_to") or request.get("To") or ''
        # Extract number for SIP or WhatsApp channels
        found = re.search(r"^sip:(.+)@(.+)\.sip\.((.+)\.)?twilio\.com", to_val)
        is_whatsapp = False
        if found:
            found_num = found.group(1)
        elif isinstance(to_val, str) and to_val.startswith('whatsapp:'):
            found_num = to_val.split(':', 1)[1]
            is_whatsapp = True
            if not (request.get('Caller') or request.get('From') or '').startswith('whatsapp:'):
                return self.originate_whatsapp_call(found_num, request)
        else:
            found_num = to_val
        exten = self.env["connect.twilio.exten"].sudo().search([("number", "=", found_num)])
        # Do not let whatsapp calls to go for external calling
        if not exten and is_whatsapp:
            # Fall back to the number's own destination. An inbound WhatsApp
            # call names one of our numbers, so it can be routed exactly like
            # the PSTN call that reaches the same number through
            # connect.twilio.number, without demanding a separate extension.
            number = self.env['connect.twilio.number'].sudo().search(
                [('phone_number', '=', found_num),
                 ('twilio_account_sid', 'in', [False, self.env['connect.settings'].get_param('account_sid')])], limit=2)
            if len(number) == 1:
                return number.render(request=request, params=params)
            return "<Response><Say>Oops</Say><Pause length='1'/><Say>Whatsapp Extension not found! Please create an extension for this Whatsapp number!</Say></Response>"
        if not exten:
            # Get all extensions and match by pattern.
            all_extensions = self.env["connect.twilio.exten"].sudo().search([])
            matching_extensions = all_extensions.filtered(
                lambda x: self._exten_matches(x, found_num))
            if len(matching_extensions) > 1:
                logger.error('Multiple Twilio extensions matched the dialed number')
                return "<Response><Say>Multiple extensions found. Check your dialplan. Goodbye! </Say></Response>"
            elif len(matching_extensions) == 1:
                exten = matching_extensions[0]
        if exten:
            # Render extensions dialplan
            res = exten.render(request=request, params=params)
            return res
        elif isinstance(found_num, str) and found_num.startswith("+"):
            return self.originate_external_call(found_num, request, params=params)
        else:
            return "<Response><Say>Extension not found. Goodbye! </Say></Response>"

    @api.model
    def _exten_matches(self, exten, number):
        """Match the whole number against an extension pattern."""
        # An extension number can be defined in E.164 form (with +).
        pattern = '\\' + exten.number if exten.number.startswith('+') else exten.number
        try:
            return bool(re.fullmatch(pattern, number))
        except re.error:
            # One malformed pattern must not break every other call.
            logger.warning('Twilio extension %s has an invalid number pattern', exten.id)
            return False

    def originate_external_call(self, number, request, params={}):
        debug(self, 'Routing outgoing Twilio call')
        user = self.env["connect.user"].get_user_by_uri(request.get("Caller"))
        callerId = self.env['connect.twilio.outgoing_callerid']._active(
            user.twilio_outgoing_callerid if user else None).number
        if not callerId:
            return "<Response><Say>You must select a default number for caller ID!</Say></Response>"
        response = VoiceResponse()
        api_url = self.env["connect.settings"].get_param("api_url")
        edge = self.env['connect.settings'].get_param('twilio_edge')
        status_url = urljoin(api_url, "twilio/webhook/callstatus#e={}".format(edge))
        record_status_url = urljoin(api_url, "twilio/webhook/recordingstatus#e={}&rp=ct,rt,5xx&rc=2".format(edge))
        call_duration_limit = int(self.env['connect.settings'].sudo().get_param('call_duration_limit'))
        if user.record_calls:
            dial = Dial(
                timeout=60,
                callerId=callerId,
                timeLimit=call_duration_limit,
                record="record-from-answer",
                recordingStatusCallbackEvent='completed absent', recordingStatusCallback=record_status_url,
            )
        else:
            dial = Dial(timeout=60, callerId=callerId, timeLimit=call_duration_limit)
        dial.number(number, **self.env['connect.settings']._twilio_number_options(status_url, number))
        response.append(dial)
        debug(self, 'Rendered TwiML for external call')
        return response

    @api.model
    def _whatsapp_sender(self, employee, number):
        verified_callbacks(self.env)
        if (not self.env['connect.settings'].sudo().get_param('twilio_browser_whatsapp')
                or len(employee) != 1 or not employee.client_enabled or not employee.user.active
                or not employee.username or not employee.domain):
            raise ValidationError('WhatsApp calling is unavailable on this device.')
        sender = self.env['connect.whatsapp_sender'].get_default_sender(employee)
        if not sender:
            raise ValidationError('Select an online WhatsApp sender.')
        self.env['connect.twilio.whatsapp.permission']._require_grant(sender.number, number)
        return sender

    @api.model
    def prepare_whatsapp_call(self, number):
        """Refuse before Device.connect, then check again on the signed request."""
        if not self.env.user.has_group('connect.group_user') and not self.env.user.has_group('connect.group_admin'):
            raise ValidationError('Only Connect employees can use the web phone.')
        sender = self._whatsapp_sender(self.env.user.connect_user, number)
        target = 'whatsapp:' + number
        return {'To': target, 'Called': target, 'ConnectWaSender': sender.number}

    def originate_whatsapp_call(self, number, request, params=None):
        denied = '<Response><Say>Check your browser, WhatsApp sender and calling permission.</Say></Response>'
        caller = request.get('Caller') or request.get('From') or ''
        # A SIP INVITE carries an endpoint-supplied From header. For a SIP
        # phone, start the employee leg through authenticated click-to-call.
        if (self.env.user != self.env.ref('connect.user_connect_webhook')
                or not caller.startswith('client:') or request.get('From', caller) != caller
                or request.get('forward_to') or request.get('SipDomainSid')
                or request.get('To') != 'whatsapp:' + number):
            return denied
        try:
            if request.get('AccountSid') != account_sid(self.env):
                return denied
            employee = self.env['connect.user'].sudo().get_user_by_uri(caller)
            sender = self._whatsapp_sender(employee, number)
            if (caller != 'client:' + employee.get_client_identity()
                    or request.get('ConnectWaSender') != sender.number):
                return denied
            options = {'timeout': 60}
            if employee.record_calls:
                options.update(record='record-from-answer',
                               recording_status_callback_event='completed absent', recording_status_callback=callback_url(self.env, 'recordingstatus') + '&rp=ct,rt,5xx&rc=2')
            return dial_whatsapp(self.env, sender, number, callback_url(self.env, 'callstatus'), **options)
        except ValidationError:
            return denied
