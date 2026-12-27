# -*- coding: utf-8 -*-
import logging
import re
import secrets
import socket
import ssl
import xml.etree.ElementTree as ET
import xmlrpc.client

from odoo import api, fields, models
from odoo.addons.connect.models.settings import PROTECTED_FIELDS

from ..constants import FREESWITCH_XMLRPC_PUBLIC_PORT, FREESWITCH_XMLRPC_USER


# Mask the firewall service token the same way the core module masks openai_api_key.
if "display_firewall_service_token" not in PROTECTED_FIELDS:
    PROTECTED_FIELDS.append("display_firewall_service_token")
if "display_freeswitch_webhook_token" not in PROTECTED_FIELDS:
    PROTECTED_FIELDS.append("display_freeswitch_webhook_token")

logger = logging.getLogger(__name__)


# Longer than the 30 second ring of an originate, which answers only afterwards.
XMLRPC_TIMEOUT = 60


class TimeoutTransport(xmlrpc.client.SafeTransport):
    """HTTPS transport that cannot block a worker on a silent server."""

    def make_connection(self, host):
        connection = super().make_connection(host)
        connection.timeout = XMLRPC_TIMEOUT
        return connection


class Settings(models.Model):
    _inherit = "connect.settings"

    freeswitch_socket_url = fields.Char(
        string="FreeSWITCH Socket URL",
        help="WebSocket URL for FreeSWITCH connection",
    )
    freeswitch_domain = fields.Char(
        string="FreeSWITCH Domain",
        help="SIP domain for FreeSWITCH registrations and routing. "
             "Used in sofia profile (force-register-domain) and directory XML.",
    )
    freeswitch_ice_servers = fields.Text(
        string="ICE Servers",
        default="stun:stun.l.google.com:19302\n"
                "stun:stun1.l.google.com:19302\n"
                "stun:stun.cloudflare.com:3478\n"
                "stun:stun.nextcloud.com:443",
        help="STUN/TURN server URIs for WebRTC, one per line. "
             "Example: stun:stun.example.com:3478 or "
             "turn:turn.example.com:3478?transport=udp",
    )
    freeswitch_log_level = fields.Selection(
        selection=[
            ('alert', 'ALERT'),
            ('crit', 'CRIT'),
            ('err', 'ERR'),
            ('warning', 'WARNING'),
            ('notice', 'NOTICE'),
            ('info', 'INFO'),
            ('debug', 'DEBUG'),
        ],
        string="Log Level",
        default='info',
        help="FreeSWITCH core and console log level. "
             "Pass as FS_LOG_LEVEL env var to the container.",
    )
    freeswitch_sofia_log_level = fields.Selection(
        selection=[
            ('0', '0 - Minimal'),
            ('1', '1'),
            ('2', '2'),
            ('3', '3'),
            ('4', '4'),
            ('5', '5'),
            ('6', '6'),
            ('7', '7'),
            ('8', '8'),
            ('9', '9 - Maximum'),
        ],
        string="Sofia Log Level",
        default='0',
        help="Sofia SIP module log verbosity (0-9). "
             "Pass as FS_SOFIA_LOG_LEVEL env var to the container.",
    )
    freeswitch_xmlrpc_host = fields.Char(
        string="XML-RPC Host",
        help="Public host of the Traefik TLS endpoint that fronts FreeSWITCH "
             "mod_xml_rpc (e.g. fs.example.com). Odoo always connects to it "
             "over verified HTTPS on port 443. Changing the host rotates the "
             "internal XML-RPC password; restart FreeSWITCH afterwards.",
    )
    freeswitch_xmlrpc_password = fields.Char(
        string="XML-RPC Password",
        groups="connect.group_admin",
        default=lambda self: secrets.token_urlsafe(32),
        help="Automatically generated FreeSWITCH mod_xml_rpc password. This "
             "control-plane credential is never shown or edited in the UI.",
    )
    # Shared secret authenticating every FreeSWITCH -> Odoo HTTP call
    # (/freeswitch/xml, /freeswitch/webhook/*). Auto-generated so the
    # endpoints are locked by default (fail-closed); see ADR-025.
    freeswitch_webhook_token = fields.Char(
        string="FreeSWITCH Webhook Token (stored)",
        groups="connect.group_admin",
        default=lambda self: secrets.token_urlsafe(32),
    )
    display_freeswitch_webhook_token = fields.Char(
        string="FreeSWITCH Webhook Token",
        help="Shared secret used by FreeSWITCH to authenticate against the "
             "Odoo XML curl / CDR / recording / parking endpoints. Generate "
             "a fresh value (≥24 chars, [A-Za-z0-9_-]) and copy it into the "
             "FS_WEBHOOK_TOKEN env var of the FreeSWITCH container before "
             "saving — the value is masked back to **** immediately "
             "afterwards. Visible only to administrators.",
    )

    # Status fields (populated by check_freeswitch_status button)
    freeswitch_status = fields.Char(string="Server Status", readonly=True)
    freeswitch_uptime = fields.Char(string="Uptime", readonly=True)
    freeswitch_calls = fields.Char(string="Active Calls", readonly=True)
    freeswitch_registrations = fields.Char(string="Registered Endpoints", readonly=True)
    freeswitch_gateway_statuses = fields.Text(string="Gateway Statuses", readonly=True)

    # Firewall settings
    firewall_enabled = fields.Boolean(
        string="Firewall Enabled",
        default=False,
        help="Enable the FreeSWITCH firewall service for SIP brute-force protection.",
    )
    firewall_service_url = fields.Char(
        string="Firewall Service URL",
        default="http://host.docker.internal:8081",
        help="Base URL of the firewall service. Odoo posts sync notifications "
             "to <url>/firewall/sync. For Docker hosts, use host.docker.internal; "
             "otherwise the LAN IP of the host where the service container runs.",
    )
    firewall_service_token = fields.Char(
        string="Firewall Service Token (stored)",
        groups="connect.group_admin",
    )
    display_firewall_service_token = fields.Char(
        string="Firewall Service Token",
        help="Shared secret used by Odoo and the firewall service to "
             "authenticate each other. Generate a fresh value (≥24 chars, "
             "[A-Za-z0-9_-]) and copy it into the AGENT_TOKEN env var of "
             "the service before saving — the value is masked back to "
             "**** immediately afterwards. Visible only to administrators.",
    )
    firewall_heartbeat_interval = fields.Integer(
        string="Heartbeat Interval (sec)",
        default=60,
        help="How often the firewall service reports its status to Odoo.",
    )
    firewall_event_retention_days = fields.Integer(
        string="Event Retention (days)",
        default=30,
        help="How long firewall security events are kept in the database.",
    )
    firewall_tcp_ports = fields.Char(
        string="Firewall TCP Ports",
        default="5060,5061,5080,5081",
        help="Comma-separated TCP ports to protect (SIP, SIPS, WSS).",
    )
    firewall_udp_ports = fields.Char(
        string="Firewall UDP Ports",
        default="5060,5061,5080,5081",
        help="Comma-separated UDP ports to protect (SIP).",
    )
    firewall_banned_timeout = fields.Integer(
        string="Auto-ban TTL (sec)",
        default=86400,
        help="How long an automatically banned IP stays in the banned ipset.",
    )
    firewall_authenticated_timeout = fields.Integer(
        string="Trust TTL (sec)",
        default=604800,
        help="How long an IP stays trusted after a successful authentication.",
    )
    firewall_expire_short_timeout = fields.Integer(
        string="Challenge Window (sec)",
        default=30,
        help="Time given to a new IP to respond to a SIP 401 challenge.",
    )
    firewall_expire_long_timeout = fields.Integer(
        string="Default-Deny TTL (sec)",
        default=86400,
        help="Default-deny duration after a challenge is sent but not answered.",
    )

    _TOKEN_MIN_LEN = 24
    _TOKEN_ALLOWED_CHARS = set(
        "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-"
    )

    @api.model
    def _normalize_freeswitch_xmlrpc_host(self, host):
        """Return the canonical DNS hostname used by the managed TLS edge."""
        return (host or "").strip().lower().rstrip(".")

    @api.constrains("freeswitch_xmlrpc_host")
    def _check_freeswitch_xmlrpc_host(self):
        """Reject URLs, ports, and malformed labels in the host-only field."""
        from odoo.exceptions import ValidationError

        for rec in self:
            host = rec.freeswitch_xmlrpc_host or ""
            if not host:
                continue
            labels = host.split(".")
            if (len(host) > 253 or any(
                    not label or len(label) > 63
                    or not re.match(
                        r"^[a-z0-9](?:[a-z0-9-]*[a-z0-9])?$", label
                    )
                    for label in labels)):
                raise ValidationError(
                    "XML-RPC Host must be a DNS hostname without a scheme, "
                    "path, or port (for example, fs.example.com)."
                )

    @api.constrains("firewall_tcp_ports", "firewall_udp_ports")
    def _check_firewall_ports(self):
        """Reject port lists that the firewall service refuses to install.

        Mirrors apply_baseline in the service: iptables multiport takes up
        to 15 slots and a range such as 5060:5080 uses two of them.
        """
        from odoo.exceptions import ValidationError

        for rec in self:
            for value in (rec.firewall_tcp_ports, rec.firewall_udp_ports):
                items = [item.strip() for item in (value or "").split(",")]
                ranges = [item.split(":") for item in items if item]
                valid = sum(map(len, ranges)) <= 15 and all(
                    len(bounds) <= 2
                    and all(re.fullmatch(r"[0-9]{1,5}", port)
                            and 1 <= int(port) <= 65535 for port in bounds)
                    and int(bounds[0]) <= int(bounds[-1])
                    for bounds in ranges
                )
                if not valid:
                    raise ValidationError(
                        "Invalid firewall ports '{}'. Enter up to 15 "
                        "comma-separated ports between 1 and 65535. A range "
                        "such as 5060:5080 counts as two.".format(value)
                    )

    @api.model
    def _generate_freeswitch_xmlrpc_password(self):
        """Generate a URL-safe credential for the managed XML-RPC edge."""
        return secrets.token_urlsafe(32)

    @api.model
    def _rotate_freeswitch_xmlrpc_password(self):
        """Rotate and return the hidden XML-RPC credential."""
        password = self._generate_freeswitch_xmlrpc_password()
        self.sudo().set_param("freeswitch_xmlrpc_password", password)
        return password

    @api.model
    def _get_freeswitch_xmlrpc_password(self):
        """Return the hidden credential, creating it for legacy databases."""
        password = self.sudo().get_param("freeswitch_xmlrpc_password")
        return password or self._rotate_freeswitch_xmlrpc_password()

    @api.model
    def _validate_firewall_secret(self, value, label="Firewall Service Token"):
        """Raise ValidationError on a weak / malformed shared-secret token."""
        from odoo.exceptions import ValidationError
        if value in (False, None):
            return
        value = value.strip()
        if not value:
            return
        if len(value) < self._TOKEN_MIN_LEN:
            raise ValidationError(
                "{} must be at least {} characters long.".format(
                    label, self._TOKEN_MIN_LEN
                )
            )
        bad = sorted({c for c in value if c not in self._TOKEN_ALLOWED_CHARS})
        if bad:
            raise ValidationError(
                "{} can only contain letters, digits, '_' and '-'; "
                "remove: {}".format(label, " ".join(bad))
            )

    @api.model_create_multi
    def create(self, vals_list):
        normalized_vals = []
        for vals in vals_list:
            vals = dict(vals)
            if "freeswitch_xmlrpc_host" in vals:
                host = self._normalize_freeswitch_xmlrpc_host(
                    vals["freeswitch_xmlrpc_host"]
                )
                vals["freeswitch_xmlrpc_host"] = host or False
                if host and "freeswitch_xmlrpc_password" not in vals:
                    vals["freeswitch_xmlrpc_password"] = (
                        self._generate_freeswitch_xmlrpc_password()
                    )
            normalized_vals.append(vals)
        return super().create(normalized_vals)

    def write(self, vals):
        vals = dict(vals)
        if "freeswitch_xmlrpc_host" in vals:
            new_host = self._normalize_freeswitch_xmlrpc_host(
                vals["freeswitch_xmlrpc_host"]
            )
            old_hosts = {
                self._normalize_freeswitch_xmlrpc_host(host)
                for host in self.mapped("freeswitch_xmlrpc_host")
            }
            vals["freeswitch_xmlrpc_host"] = new_host or False
            if old_hosts != {new_host}:
                vals["freeswitch_xmlrpc_password"] = (
                    self._generate_freeswitch_xmlrpc_password()
                    if new_host else False
                )

        # The core settings.write() does a second-pass write under the
        # 'skip_protected_fields' context to replace the displayed
        # secret with asterisks. Skip our validation in that pass so we
        # don't reject the masked value.
        if not self.env.context.get("skip_protected_fields"):
            for name in ("display_firewall_service_token", "display_freeswitch_webhook_token"):
                # The services send their token without surrounding spaces.
                if vals.get(name):
                    vals[name] = vals[name].strip()
            if "display_firewall_service_token" in vals:
                self._validate_firewall_secret(
                    vals["display_firewall_service_token"]
                )
            if "display_freeswitch_webhook_token" in vals:
                self._validate_firewall_secret(
                    vals["display_freeswitch_webhook_token"],
                    label="FreeSWITCH Webhook Token",
                )
        res = super().write(vals)
        if "freeswitch_domain" in vals and self.env['connect.fs_fifo'].sudo().search([], limit=1):
            self.env['connect.fs_fifo']._trigger_fifo_reload()
        # Notify the firewall service that settings changed.
        if any(k.startswith("firewall_") or k == "display_firewall_service_token"
               for k in vals):
            self.env["connect.firewall.agent"]._trigger_sync("settings")
        return res

    @api.model
    def originate_call(self, number, res_model=None, res_id=None, user=None, **kwargs):
        # Dispatch by the user's click-to-call provider; fall through to
        # other installed telephony modules when it is not FreeSWITCH.
        if self._get_originate_provider(user) != 'freeswitch':
            return super().originate_call(
                number, res_model=res_model, res_id=res_id, user=user, **kwargs)
        return self.env['connect.call'].originate_call(
            number, res_model=res_model, res_id=res_id)

    @api.model
    @api.private
    def get_recording_webhook_url(self):
        """Recording upload base URL including the auth token path segment.

        record_session derives the file format from the URL extension, so
        the token rides as a path segment instead of a query string
        (ADR-025). Returns '' when web.base.url or the token is missing —
        callers then leave recording disabled (fail-closed).
        """
        base_url = self.env['ir.config_parameter'].sudo().get_param(
            'web.base.url') or ''
        token = self.sudo().get_param('freeswitch_webhook_token') or ''
        if not base_url or not token:
            return ''
        return '{}freeswitch/webhook/recording/{}'.format(
            base_url if base_url.endswith('/') else base_url + '/', token)

    @api.model
    @api.private
    def get_voicemail_webhook_url(self):
        """Voicemail upload base URL including the auth token path segment."""
        base_url = self.env['ir.config_parameter'].sudo().get_param(
            'web.base.url') or ''
        token = self.sudo().get_param('freeswitch_webhook_token') or ''
        if not base_url or not token:
            return ''
        return '{}freeswitch/webhook/voicemail/{}'.format(
            base_url if base_url.endswith('/') else base_url + '/', token)

    @api.model
    def _freeswitch_rpc(self, command, args=''):
        """Low-level mod_xml_rpc call that classifies the failure mode.

        Returns a ``(result, error)`` tuple:
        - on success ``(response_string, None)``;
        - on failure ``(None, error)`` where ``error`` is one of
          ``NOT CONFIGURED`` / ``UNREACHABLE`` / ``AUTH FAILED`` /
          ``INVALID RESPONSE``.

        Errors are logged but never raised, so callers are never blocked
        by FS connectivity issues.
        """
        host = self.get_param('freeswitch_xmlrpc_host')
        if not host:
            logger.warning("FreeSWITCH XML-RPC host not configured")
            return None, 'NOT CONFIGURED'
        password = self._get_freeswitch_xmlrpc_password()
        # mod_xml_rpc has no native TLS: Traefik terminates HTTPS in front of
        # it and proxies to the internal plain-HTTP port. Always connect over
        # https so the Basic Auth credential never travels in cleartext.
        url = "https://{}:{}@{}:{}/RPC2".format(
            FREESWITCH_XMLRPC_USER,
            password,
            host,
            FREESWITCH_XMLRPC_PUBLIC_PORT,
        )
        context = ssl.create_default_context()
        try:
            server = xmlrpc.client.ServerProxy(
                url, transport=TimeoutTransport(context=context), context=context)
            result = server.freeswitch.api(command, args)
            logger.debug("FreeSWITCH API %s completed", command)
            return result, None
        except xmlrpc.client.ProtocolError as e:
            # HTTP-level error from mod_xml_rpc; 401 means bad credentials.
            error = 'AUTH FAILED' if e.errcode == 401 else 'INVALID RESPONSE'
            logger.error("FreeSWITCH XML-RPC protocol error (%s): %s",
                         e.errcode, e.errmsg)
            return None, error
        except OSError as e:
            # socket.timeout, ConnectionError, ConnectionRefusedError,
            # socket.gaierror (DNS) — host configured but not reachable.
            logger.error("FreeSWITCH XML-RPC unreachable: %s", e)
            return None, 'UNREACHABLE'
        except Exception as e:
            # xmlrpc.client.Fault, malformed XML, parse errors, etc.
            logger.error("FreeSWITCH XML-RPC invalid response: %s", type(e).__name__)
            return None, 'INVALID RESPONSE'

    @api.model
    @api.private
    def freeswitch_api(self, command, args=''):
        """Execute a FreeSWITCH API command via mod_xml_rpc.

        Returns the command response string, or False on failure.
        Errors are logged but never raised to avoid blocking callers.
        Use :meth:`_freeswitch_rpc` directly when the specific failure
        mode is needed (e.g. to surface it in the status field).
        """
        result, error = self._freeswitch_rpc(command, args)
        return result if error is None else False

    def check_freeswitch_status(self):
        """Fetch live status from FreeSWITCH and update display fields."""
        self.ensure_one()
        down_vals = {
            'freeswitch_status': '',
            'freeswitch_uptime': '',
            'freeswitch_calls': '',
            'freeswitch_registrations': '',
            'freeswitch_gateway_statuses': '',
        }

        # 1. Basic status — surface the specific failure mode (NOT
        # CONFIGURED / UNREACHABLE / AUTH FAILED / INVALID RESPONSE)
        # instead of a single misleading "DOWN" string.
        status_response, status_error = self._freeswitch_rpc('status')
        if status_error is not None:
            down_vals['freeswitch_status'] = status_error
            self.write(down_vals)
            return

        fs_version = ''
        fs_uptime = ''
        for line in status_response.splitlines():
            line = line.strip()
            if line.startswith('UP '):
                fs_uptime = line[3:]
            version_match = re.search(
                r'FreeSWITCH \(Version ([^)]+)\)', line)
            if version_match:
                fs_version = version_match.group(1)

        fs_status = 'UP'
        if fs_version:
            fs_status = 'UP — {}'.format(fs_version)

        # 2. Active calls
        fs_calls = '0'
        calls_response = self.freeswitch_api('show', 'calls count')
        if calls_response:
            m = re.search(r'(\d+)\s+total', calls_response)
            if m:
                fs_calls = m.group(1)

        # 3. Registered endpoints
        fs_registrations = '0'
        reg_response = self.freeswitch_api(
            'sofia', 'xmlstatus profile external reg')
        if reg_response and not reg_response.startswith('-ERR'):
            try:
                root = ET.fromstring(reg_response)
                regs = root.findall('.//registration')
                fs_registrations = str(len(regs))
            except ET.ParseError:
                fs_registrations = 'parse error'

        # 4. Gateway statuses
        gateways = self.env['connect.freeswitch.gateway'].search(
            [('active', '=', True)])
        status_map = {
            'REGED': 'UP (Registered)',
            'NOREG': 'UP (No Registration)',
            'UNREGED': 'DOWN (Unregistered)',
            'TRYING': 'TRYING',
            'FAIL_WAIT': 'DOWN (Failed)',
        }
        gateway_lines = []
        for gw in gateways:
            gw_response = self.freeswitch_api(
                'sofia', 'xmlstatus gateway {}'.format(gw.name))
            gw_status = 'Unknown'
            if not gw_response:
                gw_status = 'Unreachable'
            elif gw_response.startswith('-ERR'):
                gw_status = 'Not loaded'
            elif gw_response.lstrip().startswith('<'):
                try:
                    gw_root = ET.fromstring(gw_response)
                    raw = gw_root.findtext('status', 'Unknown').strip()
                    gw_status = status_map.get(raw, raw)
                except ET.ParseError:
                    gw_status = 'Parse error'
            else:
                # Sofia returns plain text like "Invalid Gateway!" when the
                # gateway failed to load (e.g. missing password while
                # register=true). Surface the first line verbatim so the
                # admin can act on the actual reason.
                gw_status = 'Not loaded ({})'.format(
                    gw_response.splitlines()[0].strip())
            gateway_lines.append('{}: {}'.format(gw.name, gw_status))

        self.write({
            'freeswitch_status': fs_status,
            'freeswitch_uptime': fs_uptime,
            'freeswitch_calls': fs_calls,
            'freeswitch_registrations': fs_registrations,
            'freeswitch_gateway_statuses': '\n'.join(gateway_lines)
            if gateway_lines else 'No active gateways',
        })

    @api.model
    def get_webrtc_config(self):
        """
        Get WebRTC configuration for the current user.
        Returns credentials and FreeSWITCH socket URL if user has
        a connect.user record with WebRTC enabled.
        """
        user = self.env.user

        connect_user = self.env['connect.user'].search([
            ('user', '=', user.id),
            ('webrtc_enabled', '=', True),
            ('active', '=', True)
        ], limit=1)

        if not connect_user:
            return {'enabled': False, 'reason': 'no_webrtc_user'}

        socket_url = self.get_param('freeswitch_socket_url')
        domain = self.get_param('freeswitch_domain')

        if not socket_url:
            return {'enabled': False, 'reason': 'no_socket_url'}

        ice_servers_text = self.get_param('freeswitch_ice_servers') or ''
        ice_servers = []
        for line in ice_servers_text.splitlines():
            url = line.strip()
            if url:
                ice_servers.append({'urls': url})

        # The Verto login is built as <login-local-part><res.users.id> (e.g.
        # "litnimax42"). The '@'-stripping keeps mod_verto happy (it splits
        # the JSON-RPC login on '@' to derive the realm); the trailing id
        # makes the login globally unique even when two res.users share the
        # same email local part across domains. See
        # specs/decisions/016-verto-login-uses-user-id.md.
        #
        # Rotate the WebRTC password on every config issuance so a leaked
        # password self-invalidates on the next softphone boot. The returned
        # value (not a re-read of the field) is delivered to the client, which
        # immediately registers with it against FreeSWITCH. See ADR-141.
        password = connect_user._rotate_webrtc_password()
        return {
            'enabled': True,
            'socketUrl': socket_url,
            'domain': domain,
            'login': connect_user._get_verto_login(),
            'password': password,
            'callerName': connect_user.name,
            'callerNumber': connect_user.freeswitch_exten_number or user.login,
            'displayMode': connect_user.phone_display_mode or 'dropdown',
            'iceServers': ice_servers,
        }
