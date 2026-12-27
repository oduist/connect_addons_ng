import logging
import re
import secrets
from xml.sax.saxutils import escape as xml_escape

from jinja2.sandbox import SandboxedEnvironment
from markupsafe import Markup
from odoo import models, fields, api

from .exten import plain_number

logger = logging.getLogger(__name__)


class PromptEnvironment(SandboxedEnvironment):
    """Let a prompt read record fields, but not call ORM methods or reach the environment."""

    def is_safe_attribute(self, obj, attr, value):
        if isinstance(obj, models.BaseModel):
            return attr in obj._fields
        return super().is_safe_attribute(obj, attr, value)


class User(models.Model):
    _inherit = 'connect.user'

    originate_provider = fields.Selection(
        selection_add=[('freeswitch', 'FreeSWITCH')],
        ondelete={'freeswitch': 'set null'},
    )
    freeswitch_exten = fields.Many2one(
        'connect.freeswitch.exten', ondelete='set null', readonly=True, copy=False,
        string='FreeSWITCH Extension')
    freeswitch_exten_number = fields.Char(
        related='freeswitch_exten.number', store=True,
        string='FreeSWITCH Extension Number')
    freeswitch_outgoing_callerid = fields.Many2one(
        'connect.freeswitch.outgoing_callerid', ondelete='set null',
        string='FreeSWITCH Outgoing CallerID')
    freeswitch_endpoint_ids = fields.One2many(
        'connect.freeswitch.endpoint', 'connect_user_id', string='FreeSWITCH Endpoints')
    freeswitch_endpoint_count = fields.Integer(compute='_compute_freeswitch_endpoint_count')
    webrtc_enabled = fields.Boolean(string='WebRTC Enabled', default=False)

    def _compute_freeswitch_endpoint_count(self):
        for rec in self:
            rec.freeswitch_endpoint_count = len(rec.freeswitch_endpoint_ids)

    @api.model
    def _pbx_number_fields(self):
        return super()._pbx_number_fields() + ['freeswitch_exten_number']

    def create_freeswitch_extension(self):
        self.ensure_one()
        return self.env['connect.freeswitch.exten'].create_extension(
            self, 'connect.user', current_exten=self.freeswitch_exten)
    originate_ring = fields.Boolean(string='Originate Ring', default=True,
        help='Include WebRTC client when originating click-to-call calls.')
    phone_display_mode = fields.Selection(
        [('dropdown', 'Dropdown'), ('float', 'Floating Panel')],
        string='Phone Display',
        default='dropdown',
    )
    # Field-level groups keep the webhook identity (which has model read
    # on connect.user for the FS directory render) from pulling WebRTC
    # secrets over plain ORM; the directory render and get_webrtc_config
    # reach it via sudo / the own-record rule. The owning user still reads
    # their own credential for the softphone.
    webrtc_password = fields.Char(
        string='WebRTC Password', readonly=True, copy=False,
        groups="connect.group_admin,connect.group_user")

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get('webrtc_enabled') and not vals.get('webrtc_password'):
                vals['webrtc_password'] = secrets.token_urlsafe(16)
        return super().create(vals_list)

    def write(self, vals):
        result = super().write(vals)
        if vals.get('webrtc_enabled'):
            # One secret per user, without replacing an existing one.
            for rec in self.filtered(lambda user: not user.webrtc_password):
                super(User, rec).write({'webrtc_password': secrets.token_urlsafe(16)})
        if 'freeswitch_exten' in vals or 'active' in vals:
            self.env['connect.fs_fifo']._refresh_consumers(self)
        return result

    def unlink(self):
        self.env['connect.fs_fifo']._refresh_consumers(self)
        return super().unlink()

    def _rotate_webrtc_password(self):
        """Generate, store and broadcast a fresh WebRTC/Verto password.

        Called at credential-issuance time (``get_webrtc_config``) so the
        delivered value equals the value FreeSWITCH checks via ``/freeswitch/xml``
        equals the value the JS client sends. A previously leaked password is
        invalidated the next time the softphone fetches its config. FreeSWITCH
        re-authenticates every Verto registration live against the DB value, so
        no FS reload is needed (see issue #36, ADR-141).

        ``sudo()``: ``webrtc_password`` is readonly and ``group_user`` has
        ``perm_write=False`` on ``connect.user``; ``get_webrtc_config`` runs as
        the logged-in (non-admin) user.

        Broadcasts the new credentials to the user's *private* bus channel so
        other open tabs of the same user update their Verto client password in
        place (no forced re-register; active calls survive).
        """
        self.ensure_one()
        new_password = secrets.token_urlsafe(16)
        self.sudo().write({'webrtc_password': new_password})
        if self.user:
            # Private per-user target — NOT the shared 'connect_actions' string
            # channel, which is global and would leak the secret to other users.
            self.env['bus.bus']._sendone(
                self.user.partner_id,
                'connect_freeswitch.verto_credentials',
                {'login': self._get_verto_login(), 'password': new_password},
            )
        return new_password

    def _get_verto_login(self):
        """Return the Verto JSON-RPC login for this user's res.users.

        Format: ``<login-local-part><res.users.id>`` (e.g. ``litnimax42``).
        Built from the local part of ``res.users.login`` (the slice before
        ``@``) concatenated with the numeric user id. Guaranteed not to
        contain ``@`` (mod_verto splits the login string on ``@`` to derive
        the SIP realm). See specs/decisions/016-verto-login-uses-user-id.md.
        """
        self.ensure_one()
        if not self.user:
            return ''
        return self._verto_login_for_user(self.user)

    @api.model
    def _verto_login_for_user(self, user):
        # The login is part of originate and bridge strings, where a space,
        # quote or comma would break the call.
        local = re.sub(r'[^\w.+-]', '', (user.login or '').split('@', 1)[0]) or 'user'
        if local[-1].isdigit():
            # The trailing underscore distinguishes these logins from every
            # legacy login while separating a numeric local suffix from the ID.
            return '{}_{}_'.format(local, user.id)
        return '{}{}'.format(local, user.id)

    @api.model
    def _resolve_verto_login(self, login_str):
        """Resolve only canonical Verto logins (ADR-016)."""
        users = self.env['res.users']
        match = re.search(r'(?:_([0-9]{1,10})_|(?<=\D)([0-9]{1,10}))$', login_str or '')
        if not match:
            return users
        uid = int(match.group(1) or match.group(2))
        if not 0 < uid <= 2147483647:
            return users
        user = users.sudo().browse(uid).exists()
        if user and user.active and self._verto_login_for_user(user) == login_str:
            return user
        return users

    @api.private
    def generate_dialplan(self, params, exten=None):
        """Generate FreeSWITCH dialplan to bridge to this user's endpoints."""
        self.ensure_one()
        bridge_number = exten.number if exten else self.freeswitch_exten_number
        if not bridge_number:
            return ''
        number = exten._dialed_number(params) if exten else bridge_number
        bridge_number = self._bridge_address(bridge_number)

        recording_url = ''
        already_recording = self.env['connect.freeswitch.exten']._already_recording(params)
        # A running recording keeps its own path, which Stop and voicemail need.
        if self.record_calls and not already_recording:
            recording_url = self.env['connect.settings'].get_recording_webhook_url()

        fs_domain = self.env['connect.settings'].sudo().get_param('freeswitch_domain') or '${domain}'
        voicemail_recording_url = ''
        voicemail_prompt = ''
        if self.voicemail_enabled:
            voicemail_recording_url = (
                self.env['connect.settings'].get_voicemail_webhook_url())
            if voicemail_recording_url:
                voicemail_prompt = self._render_freeswitch_voicemail_prompt()

        return self.env['connect.freeswitch.template'].render('dialplan_user_bridge', {
            'number': re.escape(number),
            'bridge_number': bridge_number,
            'user_id': self.id,
            'exten_id': exten.id if exten else None,
            'record_calls': self.record_calls,
            'recording_url': recording_url,
            'record_now': self.env['connect.freeswitch.exten']._record_now(params),
            'already_recording': already_recording,
            'fs_domain': fs_domain,
            'voicemail_enabled': bool(voicemail_recording_url),
            'voicemail_prompt': voicemail_prompt,
            'voicemail_lang': self.language or 'en-US',
            'voicemail_recording_url': voicemail_recording_url,
        })

    def _bridge_address(self, number=None):
        """Directory name that rings this user, empty without an extension.

        An extension pattern such as 1001|1002 or 10[0-9]{2,3} contains the
        characters that separate the targets of a bridge string.
        """
        self.ensure_one()
        number = number or self.freeswitch_exten_number
        if number and re.search(r'[,|]', number):
            return 'fs_user+{}+'.format(self.id)
        return number or ''

    def _parallel_device_legs(self, fs_domain):
        """Bridge legs for the devices of this user in a call to several users.

        When `user/<extension>` is one of several parallel targets, FreeSWITCH
        dials only the first device behind it and fails if that one is offline.
        """
        self.ensure_one()
        number = self.freeswitch_exten_number
        if not number:
            return []
        targets = ['fs_ep+{}+'.format(endpoint.id) for endpoint in self.freeswitch_endpoint_ids
                   if endpoint.active and endpoint.auth_user]
        if self.webrtc_enabled and self.user:
            targets.append(self._get_verto_login())
        # Busy lamps watch the extension, not the device. A pattern has none.
        presence = ''
        if plain_number(number):
            presence = '[presence_id={}@{}]'.format(number, fs_domain)
        return ['{}user/{}@{}'.format(presence, target, fs_domain)
                for target in targets or [self._bridge_address()]]

    def _render_freeswitch_voicemail_prompt(self):
        """Render and XML-escape the prompt for use in a dialplan attribute."""
        self.ensure_one()
        # Rendering runs as superuser, but Connect administrators edit the text.
        environment = PromptEnvironment(autoescape=False)
        try:
            template = environment.from_string(self.voicemail_prompt or '')
            prompt = template.render({'user': self})
        except Exception as exc:
            # A broken prompt must not make the extension unreachable. Expressions
            # also raise plain Python errors, such as TypeError.
            logger.error('Voicemail prompt of Connect user %s failed (%s)',
                         self.id, type(exc).__name__)
            return Markup('')
        # FreeSWITCH expands ${...} in action data, including API calls, and
        # users can edit their own name.
        prompt = re.sub(r'\$+(?=\{)', '', prompt)
        return Markup(xml_escape(prompt, {'"': '&quot;', "'": '&apos;'}))
