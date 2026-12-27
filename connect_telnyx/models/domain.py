# -*- coding: utf-8 -*-

import logging
import random
import re
import string
from odoo import fields, models, api, release
if release.version_info[0] >= 19:
    from odoo.models import Constraint
from odoo.exceptions import ValidationError
from .utils import callback_url
from odoo.addons.connect.models.settings import debug
from .settings import format_connect_response
from .texml_response import Dial, VoiceResponse, pretty_xml


logger = logging.getLogger(__name__)


class Domain(models.Model):
    """The Telnyx analog of a Twilio SIP domain (ADR-032).

    One record manages two Telnyx resources:
    - a credential connection (`sid`) hosting per-user telephony
      credentials (SIP registration + WebRTC clients);
    - the routing TeXML application (`application`) whose
      inbound.sip_subdomain is this record's subdomain, so calls dialed
      to sip:<dst>@<subdomain>.sip.telnyx.com from the account's own
      connections are routed by Odoo (route_call).
    """
    _name = "connect.telnyx.domain"
    _rec_name = "friendly_name"
    _description = "Telnyx Domain"
    _order = "friendly_name"

    sid = fields.Char("Credential Connection ID", readonly=True)
    application = fields.Many2one(
        "connect.telnyx.texml",
        ondelete="restrict",
        required=True,
        default=lambda self: self.get_domain_app(),
    )
    connection_username = fields.Char(
        readonly=True,
        help="Connection-level SIP username generated for the Telnyx "
             "credential connection. Users register with their own "
             "telephony credentials, not with this account.")
    subdomain = fields.Char(required=True)
    domain_name = fields.Char(compute="_get_domain_name")
    friendly_name = fields.Char(required=True)
    sip_registration = fields.Boolean("SIP Registration", readonly=True, default=True)
    delete_protection = fields.Boolean(default=True)

    if release.version_info[0] >= 19:
        _uniq_subdomain = Constraint(
            'UNIQUE(subdomain)', 'This subdomain is already used!')
    else:
        _sql_constraints = [
            ("uniq_subdomain", "UNIQUE(subdomain)", "This subdomain is already used!")
        ]

    @api.depends("subdomain")
    def _get_domain_name(self):
        for rec in self:
            if rec.subdomain:
                rec.domain_name = rec.subdomain + ".sip.telnyx.com"
            else:
                rec.domain_name = ''

    def get_domain_app(self):
        # Domain must be created.
        app = self.env["connect.telnyx.texml"].search(
            [
                ("code_type", "=", "model_method"),
                ("model", "=", "connect.telnyx.domain"),
                ("method", "=", "route_call"),
            ],
            limit=1,
        )
        if not app:
            # Who removed that!?
            app = self.env["connect.telnyx.texml"].create(
                {
                    "model": "connect.telnyx.domain",
                    "method": "route_call",
                    "code_type": "model_method",
                    "name": "SIP Domains calls",
                    "description": "Required application!",
                }
            )
        return app

    @staticmethod
    def _generate_connection_credentials(subdomain):
        username = '{}{}'.format(
            re.sub(r'[^a-zA-Z0-9]', '', subdomain)[:20],
            ''.join(random.choices(string.digits, k=6)))
        password_chars = [
            random.choice(string.ascii_lowercase),
            random.choice(string.ascii_uppercase),
            random.choice(string.digits),
        ]
        all_chars = string.ascii_letters + string.digits
        password_chars += random.choices(all_chars, k=16 - len(password_chars))
        random.shuffle(password_chars)
        return username, ''.join(password_chars)

    def _set_app_subdomain(self, client, subdomain=None):
        """Push the SIP subdomain onto the routing TeXML application."""
        self.ensure_one()
        self.env['connect.settings']._telnyx_check_binding()
        app = self.application
        if not app.sid:
            app.update_telnyx_app(client)
        subdomain = subdomain if subdomain is not None else self.subdomain
        try:
            self._push_app_subdomain(client, app, subdomain)
        except Exception as e:
            if 'already been taken' not in str(e):
                raise
            # The application this domain used before still holds the name.
            holder = self._find_released_app(client, subdomain)
            if not holder:
                raise
            self._push_app_subdomain(client, holder, '')
            try:
                self._push_app_subdomain(client, app, subdomain)
            except Exception:
                # Odoo rolls back to the previous application.
                try:
                    self._push_app_subdomain(client, holder, subdomain)
                except Exception:
                    logger.exception('Cannot return SIP subdomain %s to TeXML app %s', subdomain, holder.sid)
                raise

    @staticmethod
    def _push_app_subdomain(client, app, subdomain):
        client.texml_applications.update(
            app.sid,
            friendly_name=app.name,
            voice_url=app.voice_url,
            inbound={
                'sip_subdomain': subdomain,
                'sip_subdomain_receive_settings': 'only_my_connections',
            },
        )

    def _find_released_app(self, client, subdomain):
        """Return our application that holds the subdomain but serves no domain."""
        apps = self.env['connect.telnyx.texml'].sudo()
        for remote in client.texml_applications.list():
            if getattr(remote.inbound, 'sip_subdomain', None) == subdomain:
                app = apps.search([('sid', '=', remote.id)], limit=1)
                if app and not self.sudo().search_count([('application', '=', app.id)], limit=1):
                    return app
        return apps

    def _connection_outbound_params(self):
        """Outbound settings a credential connection needs to dial out.

        A connection without an outbound voice profile registers fine and
        then has every outgoing INVITE rejected by Telnyx, before any
        webhook reaches Odoo.
        """
        profile_id = self.env[
            'connect.settings']._ensure_telnyx_outbound_voice_profile()
        return {'outbound_voice_profile_id': profile_id} if profile_id else None

    @api.private
    def create_telnyx_domain(self, client):
        self.ensure_one()
        self.env['connect.settings']._telnyx_check_binding()
        # A linked phone would reject the new connection ID after the remote POST.
        users = self.env['connect.user'].with_context(active_test=False).search([('telnyx_domain', '=', self.id)])
        users._check_linked_telnyx_devices()
        username, password = self._generate_connection_credentials(self.subdomain)
        create_params = {
            'connection_name': self.friendly_name,
            'user_name': username,
            'password': password,
            # Odoo rings a user's phone at sip:<credential>@sip.telnyx.com;
            # Telnyx answers 403 to such a call until SIP URI calling is
            # allowed. 'internal' keeps the credentials unreachable from
            # outside the account.
            'sip_uri_calling_preference': 'internal',
        }
        outbound = self._connection_outbound_params()
        if outbound:
            create_params['outbound'] = outbound
        connection = client.credential_connections.create(**create_params)
        if self.sid and self.sid != connection.data.id:
            # A replacement connection cannot use the old account's credentials.
            for user in users:
                user._clear_telnyx_credentials(('sip', 'client'))
        self.write(
            {
                "sid": connection.data.id,
                "connection_username": username,
            }
        )
        try:
            self._set_app_subdomain(client)
        except Exception:
            # Odoo rolls back and forgets the new connection.
            try:
                client.credential_connections.delete(connection.data.id)
            except Exception:
                logger.exception('Cannot remove unused Telnyx connection %s', connection.data.id)
            raise
        debug(self, "Domain {} was created".format(self.friendly_name))

        # Create telephony credentials for existing users in this domain
        self._create_user_credentials_for_domain(client)

        return connection.data

    def _create_user_credentials_for_domain(self, client=None):
        """Create telephony credentials in Telnyx for all connect.user
        records related to this domain."""
        self.ensure_one()
        if not self.sid:
            debug(self, "Cannot create user credentials: domain not properly created in Telnyx")
            return

        client = client or self.env["connect.settings"].get_telnyx_client()

        domain_users = self.env['connect.user'].search([
            ('telnyx_domain', '=', self.id),
            '|',
            ('telnyx_sip_enabled', '=', True),
            ('telnyx_client_enabled', '=', True),
        ])

        debug(self, "Found {} Telnyx-enabled users for domain {}".format(
            len(domain_users), self.friendly_name))

        for user in domain_users:
            try:
                user._ensure_telnyx_credentials(client=client)
            except Exception as e:
                if self.env.context.get('telnyx_switch_account'):
                    raise
                debug(self, "Error creating Telnyx credential for user {}: {}".format(
                    user.name, str(e)), level="error")

    @api.private
    def create_domain(self, client):
        self.ensure_one()
        try:
            # Create the credential connection and set the subdomain.
            self.create_telnyx_domain(client)
        except Exception as e:
            if "already exists" in str(e) or "must be unique" in str(e):
                raise ValidationError('The subdomain is already used in Telnyx!')
            else:
                ret = format_connect_response(e)
                raise ValidationError(ret)

    @api.constrains('application')
    def _check_domain_application(self):
        for rec in self:
            if self.search_count([
                ('application', '=', rec.application.id), ('id', '!=', rec.id),
            ]):
                raise ValidationError(
                    'Each SIP domain needs a separate routing TeXML application.')

    @api.model_create_multi
    def create(self, vals_list):
        records = super().create(vals_list)
        if not self.env.context.get("no_telnyx_create"):
            client = self.env["connect.settings"].get_telnyx_client()
            for rec in records:
                rec.create_domain(client)
        return records

    def unlink(self):
        for rec in self:
            if rec.delete_protection and not self.env.context.get('force_delete'):
                raise ValidationError("Remove delete protection to delete the domain!")
        users = self.env['connect.user'].with_context(active_test=False).search([('telnyx_domain', 'in', self.ids)])
        users._check_linked_telnyx_devices()
        if any(user.telnyx_sip_enabled or user.telnyx_client_enabled for user in users):
            raise ValidationError('Disable the Telnyx phones on this domain first.')
        for user in users:
            user._clear_telnyx_credentials(('sip', 'client'))
        if not self.env["connect.settings"].get_param("telnyx_auto_sync"):
            return super().unlink()

        self.env['connect.settings']._telnyx_check_binding()
        client = self.env["connect.settings"].get_telnyx_client()
        for rec in self:
            # A missing application says nothing about the credential connection.
            try:
                rec._set_app_subdomain(client, subdomain='')
            except Exception as e:
                if getattr(e, 'status_code', None) != 404:
                    raise ValidationError(format_connect_response(e)) from e
            if rec.sid:
                try:
                    client.credential_connections.delete(rec.sid)
                except Exception as e:
                    if getattr(e, 'status_code', None) != 404:
                        raise ValidationError(format_connect_response(e)) from e
            debug(self, "Domain removed.")
        return super().unlink()

    @api.private
    def update_telnyx_domain(self, client):
        self.ensure_one()
        self.env['connect.settings']._telnyx_check_binding()
        update_params = {
            'connection_name': self.friendly_name,
            'sip_uri_calling_preference': 'internal',
        }
        outbound = self._connection_outbound_params()
        if outbound:
            update_params['outbound'] = outbound
        try:
            client.credential_connections.update(self.sid, **update_params)
        except Exception as e:
            if getattr(e, 'status_code', None) != 404:
                raise
            logger.warning("Telnyx domain %s not found, creating.", self.friendly_name)
            return self.create_domain(client)
        try:
            self._set_app_subdomain(client)
        except Exception as e:
            if "already exists" in str(e) or "must be unique" in str(e):
                raise ValidationError("This subdomain is already used in Telnyx!") from e
            raise ValidationError(format_connect_response(e)) from e
        debug(self, "Domain {} updated".format(self.friendly_name))

    def write(self, vals):
        if 'sid' in vals:
            moved = self.filtered(lambda domain: domain.sid != vals['sid'])
            self.env['connect.user'].sudo().with_context(active_test=False).search([
                ('telnyx_domain', 'in', moved.ids)])._check_linked_telnyx_devices()
        if self.env.context.get('skip_telnyx_sync') or not self.env["connect.settings"].get_param("telnyx_auto_sync"):
            return super().write(vals)
        # Update only Telnyx fields.
        if not (
            set(["friendly_name", "domain_name", "subdomain", "application"]) & set(vals.keys())
        ):
            return super().write(vals)
        res = super().write(vals)
        client = self.env["connect.settings"].get_telnyx_client()
        # Iterate over records and update Telnyx.
        try:
            for rec in self:
                # Skip records not yet created in Telnyx: an update needs a
                # credential-connection sid. During create() the required
                # `application` default is written before the connection
                # exists, so syncing here would call the API with sid=False.
                if rec.sid:
                    rec.update_telnyx_domain(client)
        except Exception as e:
            raise ValidationError(format_connect_response(e))
        return res

    @api.model
    def sync(self):
        """Sync domains between Odoo and Telnyx.

        Rules:
        1. Do NOT import records that exist only in Telnyx
        2. Create in Telnyx what exists only in Odoo (handles account migration)
        3. Update what exists in both
        """
        client = self.env["connect.settings"].get_telnyx_client()
        self.env['connect.settings']._telnyx_require_admin()
        self.env['connect.settings']._telnyx_check_binding()
        telnyx_records = list(client.credential_connections.list())
        telnyx_sids = set([k.id for k in telnyx_records])
        odoo_records = self.search([])
        odoo_sids = {sid for sid in set(odoo_records.mapped("sid")) if sid}

        for domain in odoo_records.filtered(lambda rec: not rec.sid):
            domain.create_domain(client)
        only_in_telnyx = telnyx_sids - odoo_sids
        debug(self, "Only in Telnyx connection IDs (ignoring): {}".format(only_in_telnyx))
        only_in_odoo = odoo_sids - telnyx_sids
        debug(self, "Only in Odoo connection IDs: {}".format(only_in_odoo))
        common_recs = odoo_sids & telnyx_sids
        debug(self, "Common connection IDs: {}".format(common_recs))

        for sid in only_in_odoo:
            odoo_domain = self.search([("sid", "=", sid)])
            if odoo_domain:
                debug(self, "Creating domain {} in Telnyx account...".format(odoo_domain.friendly_name))
                try:
                    old_sid = sid
                    odoo_domain.create_telnyx_domain(client)
                    debug(self, "Domain {} migrated: old ID {}, new ID {}".format(
                        odoo_domain.friendly_name, old_sid, odoo_domain.sid))
                except Exception as e:
                    raise ValidationError("Error creating domain {} in Telnyx: {}".format(
                        odoo_domain.friendly_name, format_connect_response(str(e))))

        for sid in common_recs:
            odoo_domain = self.search([("sid", "=", sid)])
            if odoo_domain:
                odoo_domain.update_telnyx_domain(client)
                # A previous sync may have created the connection but failed
                # to issue one of its phones. A 404 replacement already did this.
                if odoo_domain.sid == sid:
                    odoo_domain._create_user_credentials_for_domain(client)

    @api.model
    @api.private
    def route_call(self, request, params={}):
        to_val = request.get("To") or ''
        # Extract the dialed number from the SIP URI
        found = re.search(
            r"^(?:sip:)?(.+?)@(.+)\.sip\.telnyx\.com$", to_val)
        if (found and found.group(1).startswith('*97*')
                and not self.env['connect.telnyx.exten'].sudo().search_count([
                    ('number', '=', found.group(1))], limit=1)):
            return self.env['connect.channel']._dial_consultation(found.group(1), found.group(2), request)
        debug(self, "Domain call to %s" % request.get("To"))
        if not self.env['connect.call']._telnyx_route_active(request):
            return '<Response><Hangup/></Response>'
        if found:
            found_num = found.group(1)
        else:
            found_num = to_val
            # Numbers created before the number application existed are
            # still attached to this domain application, so an inbound
            # PSTN leg lands here. Route it as a number call instead of
            # treating the dialled DID as an outgoing destination.
            # A paused DID can be archived while an E.164 extension remains.
            # Let the number router enforce the pause before extension fallback.
            number = self.env["connect.telnyx.number"].sudo().with_context(active_test=False).search([
                ("phone_number", "=", found_num), "|", ("active", "=", True),
                ("inbound_paused", "=", True),
            ], limit=1)
            if number:
                return self.env["connect.telnyx.number"].sudo().render_inbound(
                    request, params=params)
        # A credential URI arriving here means a leg meant for a phone was
        # routed back into the subdomain application; ringing it again
        # would loop forever.
        if '@' in found_num or self.env['connect.user'].get_user_by_telnyx_uri(
                to_val if to_val.startswith('sip:') else 'sip:' + to_val):
            logger.error(
                'Telnyx routed a credential leg (%s) back into the subdomain '
                'application: ring credentials at sip.telnyx.com instead.',
                to_val)
            return ("<Response><Say>Call routing loop detected. "
                    "Check the Telnyx configuration. Goodbye!</Say></Response>")
        exten = self.env["connect.telnyx.exten"].sudo().search([("number", "=", found_num)])
        if not exten and found and found_num.startswith('*98*'):
            return self.env['connect.telnyx.mailbox']._mailbox_dial_code(
                found_num, found.group(2), request)
        if not exten and found and found_num.startswith('*7'):
            command = self.env['connect.telnyx.queue']._agent_dial_code(
                found_num, found.group(2), request)
            if command is not None:
                return command
        if not exten:
            # Get all extensions and match by pattern.
            all_extensions = self.env["connect.telnyx.exten"].sudo().search([])
            # Old invalid patterns must not interrupt unrelated external calls.
            matching_extensions = all_extensions.filtered(lambda line: line._matches_number(found_num))
            if len(matching_extensions) > 1:
                logger.error(
                    "Multiple extensions %s found for number %s",
                    matching_extensions,
                    found_num,
                )
                return "<Response><Say>Multiple extensions found. Check your dialplan. Goodbye! </Say></Response>"
            elif len(matching_extensions) == 1:
                exten = matching_extensions[0]
        if exten:
            # Render extensions dialplan
            res = exten.render(request=request, params=params)
            return res
        elif isinstance(found_num, str) and found_num.startswith("+"):
            # Only our own PBX users may dial out through this app; an
            # inbound PSTN leg must never re-originate a call. Telnyx
            # identifies the SIP caller by its credential URI, reported
            # as `From` for a hardphone and as `Caller` for the web
            # phone, with or without the sip: scheme.
            caller_uri = self.env['connect.user']._telnyx_caller(request)
            if not self.env['connect.user'].get_user_by_telnyx_uri(caller_uri):
                debug(self, "Refusing to dial out for unknown caller %s" % caller_uri)
                return "<Response><Say>Extension not found. Goodbye! </Say></Response>"
            return self.originate_external_call(found_num, request, params=params)
        else:
            return "<Response><Say>Extension not found. Goodbye! </Say></Response>"

    @api.private
    def originate_external_call(self, number, request, params={}):
        debug(self, "Outgoing call to %s" % number)
        default_number = self.env["connect.telnyx.outgoing_callerid"].search(
            [("is_default", "=", True)], limit=1
        )
        caller_uri = self.env["connect.user"]._telnyx_caller(request)
        user = self.env["connect.user"].get_user_by_telnyx_uri(caller_uri)
        if user and user.telnyx_outgoing_callerid:
            callerId = user.telnyx_outgoing_callerid.number
        else:
            callerId = default_number.number if default_number else False
        if not callerId:
            return "<Response><Say>You must select a default number for caller ID!</Say></Response>"
        response = VoiceResponse()
        api_url = self.env["connect.settings"].get_param("api_url")
        status_url = callback_url(api_url, "telnyx/webhook/callstatus")
        settings = self.env['connect.settings']
        call_duration_limit = int(settings.get_param('call_duration_limit'))
        sid = request.get('CallSid')
        parent = self.env['connect.channel'].sudo().search([('sid', '=', sid)], limit=1) if sid else None
        if parent and parent.telnyx_capture_policy == 'legacy':
            # The employee's route preference can change before a retry.
            parent.telnyx_capture_policy = 'mandatory' if user.record_calls else 'off'
        dial = Dial(timeout=60, callerId=callerId, timeLimit=call_duration_limit,
                    **settings._telnyx_dial_recording(user.record_calls, 'record-from-answer', parent=parent))
        dial.number(
            number,
            statusCallback=status_url,
            statusCallbackEvent="initiated answered completed",
            **self.env['connect.channel']._voice_check_attributes(user, number, request),
        )
        response.append(dial)
        debug(self, "Originate external: %s" % pretty_xml(str(response)))
        return response
