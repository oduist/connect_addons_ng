import functools
import inspect
import json
import logging
import os
import re
import string
import random

import httpx
import openai
from odoo import fields, models, api, release
from odoo.exceptions import ValidationError, UserError
from odoo.tools import html_sanitize

from odoo.addons.connect.system_parameters import get_system_param, set_system_param


logger = logging.getLogger(__name__)

MAX_EXTEN_LEN = 4
DEFAULT_CALL_DURATION_LIMIT = 7200
PROTECTED_FIELDS = [
    "display_openai_api_key",
]


def debug(rec, message, level="info"):
    caller_module = inspect.stack()[1][3]
    if level == "info":
        fun = logger.info
    elif level == "warning":
        fun = logger.warning
        fun("++++++ {}: {}".format(caller_module, message))
    elif level == "error":
        fun = logger.error
        fun("++++++ {}: {}".format(caller_module, message))
    if rec.env["connect.settings"].sudo().get_param("debug_mode"):
        rec.env["connect.debug"].sudo().create(
            {
                "model": str(rec),
                "message": caller_module + ": " + message,
            }
        )
        if level == "info":
            fun("++++++ {}: {}".format(caller_module, message))


def format_connect_response(text):
    if not isinstance(text, str):
        text = str(text)
    symbol_pattern = re.compile(r"(\x08.)|\x08")
    text = symbol_pattern.sub("", text)
    color_pattern = re.compile(r"\x1b\[[\d;]+m")
    text = color_pattern.sub("", text)
    return text


def generate_password():
    characters = [
        random.choice(string.ascii_lowercase),
        random.choice(string.ascii_uppercase),
        random.choice(string.digits),
    ]
    characters += random.choices(string.ascii_letters + string.digits, k=20)
    random.shuffle(characters)
    return "".join(characters)


def strip_number(number):
    if not isinstance(number, str):
        return number
    pattern = r"[\s\(\)\-\+]"
    return re.sub(pattern, "", number).lstrip("0")


class Settings(models.Model):
    _name = "connect.settings"
    _description = "Settings"

    name = fields.Char(compute="_get_name")
    debug_mode = fields.Boolean()
    openai_api_key = fields.Char(groups="base.group_erp_manager")
    display_openai_api_key = fields.Char()
    number_search_operation = fields.Selection(
        [("=", "Equal"), ("like", "Like")], default="=", required=True
    )
    proxy_recordings = fields.Boolean(
        help="Re-stream recordings using Odoo user auth.", default=True
    )
    transcript_calls = fields.Boolean()
    delete_recording_after_transcription = fields.Boolean(
        help=(
            "Delete the Odoo recording and its attachment after a successful "
            "transcription and summary. The transcript and summary remain on "
            "the linked call."
        ),
    )
    transcript_provider = fields.Selection(
        selection=[('openai', 'Open AI')], default='openai', required=True
    )
    openai_summary_model = fields.Selection(
        selection=[
            ('gpt-5.4-mini', 'GPT-5.4 mini'),
            ('gpt-4o', 'GPT-4o'),
        ],
        default='gpt-5.4-mini',
        required=True,
    )
    summary_prompt = fields.Text(
        required=True, default="Summarise this phone call"
    )
    register_summary = fields.Boolean(
        default=True, help="Register summary at partner of reference chat."
    )
    api_url = fields.Char("API URL", compute="_get_instance_data")
    api_fallback_url = fields.Char("API Fallback URL")
    web_base_url = fields.Char(compute="_get_instance_data", string="Odoo URL")
    call_duration_limit = fields.Integer(compute="_get_instance_data", string="Call Duration Limit (seconds)")

    def _get_instance_data(self):
        for rec in self:
            rec.api_url = (
                get_system_param(self.env, "connect.api_url")
            )
            rec.web_base_url = (
                get_system_param(self.env, "web.base.url")
            )
            limit = get_system_param(
                self.env, "connect.call_duration_limit", DEFAULT_CALL_DURATION_LIMIT
            )
            try:
                rec.call_duration_limit = int(limit)
            except ValueError:
                # A typo in the parameter must not block the settings and calls.
                logger.warning("Invalid connect.call_duration_limit: %s", limit)
                rec.call_duration_limit = DEFAULT_CALL_DURATION_LIMIT

    @api.model
    def connect_notify(
        self, message, title="Connect", notify_uid=None, sticky=False, warning=False
    ):
        if not notify_uid:
            notify_uid = self.env.uid
        # Browsers render the message as HTML and any user can call this method
        # for another user. Text already escaped by the caller stays as it is.
        message = str(message or "")
        if "<" in message:
            message = str(html_sanitize(message, sanitize_attributes=True))

        if release.version_info[0] < 15:
            self.env["bus.bus"].sendone(
                "connect_actions_{}".format(notify_uid),
                {
                    "action": "notify",
                    "message": message,
                    "title": title,
                    "sticky": sticky,
                    "warning": warning,
                },
            )
        else:
            self.env["bus.bus"]._sendone(
                "connect_actions_{}".format(notify_uid),
                "connect_notify",
                {
                    "message": message,
                    "title": title,
                    "sticky": sticky,
                    "warning": warning,
                },
            )

        return True

    @api.model
    def connect_reload_view(self, model):
        if release.version_info[0] < 15:
            msg = {
                "action": "reload_view",
                "model": model,
            }
            self.env["bus.bus"].sendone("connect_actions", json.dumps(msg))
        else:
            msg = {"model": model}
            self.env["bus.bus"]._sendone("connect_actions", "reload_view", msg)

    @api.model
    def set_defaults(self):
        api_url = self.get_param("api_url")
        if not api_url:
            web_base_url = (
                get_system_param(self.env, "web.base.url")
            )
            set_system_param(self.env, "connect.api_url", web_base_url)

    @api.model
    def _get_name(self):
        for rec in self:
            rec.name = "General Settings"

    def open_settings_form(self, view_xmlid="connect.connect_settings_form", name="General Settings"):
        rec = self.search([])
        if not rec:
            rec = self.sudo().with_context(no_constrains=True).create({})
        else:
            rec = rec[0]
        return {
            "type": "ir.actions.act_window",
            "res_model": "connect.settings",
            "res_id": rec.id,
            "name": name,
            "view_mode": "form",
            "view_id": self.env.ref(view_xmlid).id,
            "target": "current",
        }

    def _register_hook(self):
        """Wrap the final originate_call() so every provider records where
        the click-to-call came from.

        Provider modules override originate_call() and the one that handles
        the call never reaches this base class, so the origin cannot be
        captured in the method body. The fully composed class is patched
        once per registry instead (the same technique base_automation uses);
        functools.wraps keeps the method's api decorations for call_kw.
        """
        res = super()._register_hook()
        cls = type(self)
        original = cls.originate_call
        if getattr(original, '_connect_remembers_origin', False):
            return res

        @functools.wraps(original)
        def originate_call(self, number=None, res_model=None, res_id=None,
                           *args, **kwargs):
            user = kwargs.get('user') or (args[0] if args else None)
            self._remember_originate_origin(number, res_model, res_id, user)
            return original(self, number, res_model, res_id, *args, **kwargs)

        originate_call._connect_remembers_origin = True
        cls.originate_call = originate_call
        return res

    @api.model
    def _remember_originate_origin(self, number, res_model, res_id, user=None):
        """Remember the record a click-to-call was started from, so the
        outgoing call can post its log and summary to that record's chatter
        (connect.call._assign_originate_origin)."""
        try:
            if not (number and res_model and res_id) or res_model not in self.env:
                return
            record = self.env[res_model].browse(int(res_id)).exists()
            if not record or not hasattr(record, 'message_post') or not record.has_access('read'):
                return
            if isinstance(user, int):
                user = self.env['res.users'].browse(user)
            connect_user = (user or self.env.user).sudo().connect_user[:1]
            if not connect_user:
                return
            connect_user._set_originate_origin({
                'model': res_model,
                'res_id': record.id,
                'number': connect_user._originate_digits(number),
                'at': fields.Datetime.to_string(fields.Datetime.now()),
            })
        except Exception:
            logger.exception('Cannot remember the click-to-call origin')

    @api.model
    def originate_call(self, number, res_model=None, res_id=None, user=None, **kwargs):
        """Dispatch click-to-call to the telephony provider chosen on the
        connect.user (originate_provider). With a single provider module
        installed the choice is implicit. Provider modules override this
        method: handle the call when _get_originate_provider(user) returns
        their key, otherwise fall through to super().
        """
        raise UserError(
            'No telephony module can handle this call. Install a telephony '
            'module (Twilio, FreeSWITCH, Asterisk) and select a click-to-call '
            'provider on the Connect user.')

    @api.model
    def _get_originate_provider(self, user=None):
        """Resolve the provider key used to originate calls for the user."""
        odoo_user = user or self.env.user
        connect_user = self.env['connect.user'].sudo().search(
            [('user', '=', odoo_user.id)], limit=1)
        provider = connect_user.originate_provider
        if provider:
            return provider
        options = self.env['connect.user']._fields['originate_provider'].get_values(self.env)
        if len(options) == 1:
            return options[0]
        if not options:
            raise UserError('No telephony module is installed.')
        raise UserError(
            'Several telephony modules are installed. Select a click-to-call '
            'provider on the Connect user (Connect > Users).')

    @api.model
    def _get_message_provider(self, user=None):
        """Resolve the provider key used to send messages for the user."""
        odoo_user = user or self.env.user
        connect_user = self.env['connect.user'].sudo().search(
            [('user', '=', odoo_user.id)], limit=1)
        provider = connect_user.message_provider
        if provider:
            return provider
        options = self.env['connect.user']._fields['message_provider'].get_values(self.env)
        if len(options) == 1:
            return options[0]
        if not options:
            raise UserError('No messaging module is installed.')
        raise UserError(
            'Several messaging modules are installed. Select a messaging '
            'provider on the Connect user (Connect > Users).')

    @api.private
    @api.model
    def get_media_auth(self, media_url):
        """Credentials for fetching provider media, or None for anonymous.

        Provider modules override this: a recording URL often needs the
        provider's own API credentials, and without them the media proxy
        silently answers 404 and the browser reports a 0-second recording.
        """
        return None

    @api.model
    def get_param(self, param, default=False):
        # Sudo-find the singleton so config reads do not require the caller to
        # hold connect.settings model access (the model is admin-only). Secret
        # parameters stay protected: a field carrying a ``groups=`` restriction
        # is only returned to a member of those groups (or to a sudo/internal
        # caller), never to a plain user reaching get_param over RPC.
        data = self.sudo().search([])
        if not data:
            data = self.sudo().with_context(no_constrains=True).create({})
        else:
            data = data[0]
        field = self._fields.get(param)
        if field is not None and field.groups and not self.env.su:
            allowed = any(
                self.env.user.has_group(group.strip())
                for group in field.groups.split(',')
                if group.strip() and not group.strip().startswith('!')
            )
            if not allowed:
                return default
        return getattr(data, param, default)

    @api.model
    def set_param(self, param, value):
        data = self.search([])
        if not data:
            data = self.sudo().with_context(no_constrains=True).create({})
        else:
            data = data[0]
        setattr(data, param, value)

    @api.model_create_multi
    def create(self, vals_list):
        if release.version_info[0] >= 20:
            self.env.transaction.invalidate_ormcache()
        elif release.version_info[0] >= 17:
            self.env.registry.clear_cache()
        else:
            self.clear_caches()
        vals_list = [self._drop_masked_secrets(vals) for vals in vals_list]
        records = super(Settings, self).create(vals_list)
        for record, vals in zip(records, vals_list):
            record._store_protected_fields(vals)
        return records

    @api.model
    def _drop_masked_secrets(self, vals):
        """Copy vals without placeholders, which must never replace a secret."""
        return {
            name: value for name, value in vals.items()
            if not (name in PROTECTED_FIELDS and value and not value.strip("*"))
        }

    def _store_protected_fields(self, vals):
        """Move submitted secrets to their real fields and mask the display.

        An emptied display field removes the stored secret.
        """
        changed_fields = {}
        for field_name in PROTECTED_FIELDS:
            if field_name in vals:
                value = vals[field_name] or False
                changed_fields[field_name.replace("display_", "", 1)] = value
                changed_fields[field_name] = "*" * len(value) if value else False
        if changed_fields:
            # The caller was authorized on the display fields. Only the
            # matching secrets need elevated access.
            self.with_context(skip_protected_fields=True).sudo().write(changed_fields)

    def write(self, vals):
        if self.env.context.get("skip_protected_fields"):
            return super(Settings, self).write(vals)
        vals = self._drop_masked_secrets(vals)
        if vals.get("display_openai_api_key") and not self.sudo().openai_api_key:
            # The first key turns transcription on unless the same save says otherwise.
            vals.setdefault("transcript_calls", True)
        res = super(Settings, self).write(vals)
        self._store_protected_fields(vals)
        if release.version_info[0] >= 20:
            self.env.transaction.invalidate_ormcache()
        elif release.version_info[0] >= 17:
            self.env.registry.clear_cache()
        else:
            self.clear_caches()
        return res

    @api.model
    def get_openai_client(self):
        api_key = self.sudo().get_param('openai_api_key')
        if not api_key:
            return False
        # OPENAI_PROXY is both the switch and the proxy URL. The previous
        # code gated on OPENAI_PROXY but built the client from HTTPS_PROXY,
        # so setting only the documented OPENAI_PROXY produced proxy=None
        # and traffic egressed directly.
        openai_proxy = os.environ.get('OPENAI_PROXY')
        if openai_proxy:
            client = openai.OpenAI(
                api_key=api_key, http_client=httpx.Client(proxy=openai_proxy))
        else:
            client = openai.OpenAI(api_key=api_key)
        return client

    def check_api_url(self):
        message = None
        api_url = self.get_param("api_url") or ""
        if not api_url:
            message = "API URL is not set! Set the connect.api_url system parameter first!"
        if re.match(r"^http://", api_url):
            message = "Invalid api url! Please use HTTPS instead of HTTP to ensure a secure connection!"
        if re.match(
            r"(http|https)://(localhost|127\.0\.0\.\d)(:\d+)?",
            api_url,
        ):
            message = "Invalid api url! Localhost is not allowed! Please use a valid and secure domain!"
        if message:
            logger.warning(message)
        return message

    def reformat_numbers_button(self):
        for rec in self.env["res.partner"].search([]):
            vals = {}
            for field_name in ("phone", "mobile"):
                number = rec._normalize_phone(rec[field_name])
                if number != rec[field_name]:
                    vals[field_name] = number
            if vals:
                rec.write(vals)

    @api.onchange("transcript_calls")
    def _require_openai_key(self):
        if not self.transcript_calls or self.transcript_provider != "openai":
            return
        if not (self.display_openai_api_key or self.sudo().get_param("openai_api_key")):
            raise ValidationError("You must set OpenAI key first!")

    def action_open_system_parameters(self):
        if release.version_info[0] >= 18:
            view_mode = "list,form"
        else:
            view_mode = "tree,form"
        return {
            "type": "ir.actions.act_window",
            "name": "System Parameters",
            "res_model": "ir.config_parameter",
            "view_mode": view_mode,
            "target": "current",
            "context": {"search_default_key": "connect.api_url"},
        }
