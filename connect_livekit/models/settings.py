# -*- coding: utf-8 -*-
import asyncio
import datetime
import json
import logging
import re
import secrets
import uuid
from urllib.parse import urlsplit, urlunsplit

from odoo import api, fields, models, release
from odoo.exceptions import AccessError, ValidationError

import aiohttp
from livekit import api as lk_api

from odoo.addons.connect.models.settings import debug


logger = logging.getLogger(__name__)

MAX_EXTEN_LEN = 4


class LivekitNotFound(ValidationError):
    """The LiveKit resource no longer exists on the server."""


def strip_number(number):
    """Strip number formatting"""
    if not isinstance(number, str):
        return number
    pattern = r"[\s\(\)\-\+\./]"
    return re.sub(pattern, "", number).lstrip("0")

LIVEKIT_PROTECTED_FIELDS = [
    "display_livekit_api_secret",
    "display_deepgram_api_key",
    "display_elevenlabs_api_key",
]

# SIP resource → its create request, delete method and delete request.
LIVEKIT_SIP_RESOURCES = {
    "inbound_trunk": (
        lambda info: lk_api.CreateSIPInboundTrunkRequest(trunk=info),
        "sip.delete_trunk",
        lambda resp: lk_api.DeleteSIPTrunkRequest(
            sip_trunk_id=resp.sip_trunk_id)),
    "outbound_trunk": (
        lambda info: lk_api.CreateSIPOutboundTrunkRequest(trunk=info),
        "sip.delete_trunk",
        lambda resp: lk_api.DeleteSIPTrunkRequest(
            sip_trunk_id=resp.sip_trunk_id)),
    "dispatch_rule": (
        lambda info: lk_api.CreateSIPDispatchRuleRequest(dispatch_rule=info),
        "sip.delete_dispatch_rule",
        lambda resp: lk_api.DeleteSIPDispatchRuleRequest(
            sip_dispatch_rule_id=resp.sip_dispatch_rule_id)),
}

# SIP resource → the model and field that keep its SID, and the SID of a
# create response.
LIVEKIT_SIP_OWNERS = {
    "inbound_trunk": ("connect.livekit.trunk", "inbound_trunk_sid",
                      lambda resp: resp.sip_trunk_id),
    "outbound_trunk": ("connect.livekit.trunk", "outbound_trunk_sid",
                       lambda resp: resp.sip_trunk_id),
    "dispatch_rule": ("connect.livekit.number", "dispatch_rule_sid",
                      lambda resp: resp.sip_dispatch_rule_id),
}


def _livekit_request(url, api_key, api_secret, path, *args):
    """Run one SDK call in a private event loop. Needs no database."""
    service_name, method_name = path.split(".")

    async def _run():
        client = lk_api.LiveKitAPI(url, api_key, api_secret)
        try:
            return await getattr(
                getattr(client, service_name), method_name)(*args)
        finally:
            await client.aclose()

    return asyncio.run(_run())


class Settings(models.Model):
    _inherit = "connect.settings"

    # LiveKit server connection. The WS URL is what browsers and the agent
    # worker connect to; the HTTP API URL is derived from it unless set
    # explicitly (e.g. when the server sits behind a different ingress).
    livekit_ws_url = fields.Char(string="LiveKit WS URL")
    livekit_api_url = fields.Char(
        string="LiveKit API URL",
        help="Optional HTTP(S) URL of the LiveKit server API. When empty it "
             "is derived from the WS URL (ws → http, wss → https).")
    # Never grant these to connect.group_webhook: the webhook user is the
    # identity of all public webhook controllers, and get_param() returns
    # groups-restricted fields to group members (ADR-025).
    livekit_api_key = fields.Char(
        string="LiveKit API Key", groups="base.group_erp_manager")
    livekit_api_secret = fields.Char(groups="base.group_erp_manager")
    display_livekit_api_secret = fields.Char(string="LiveKit API Secret")
    # Address of the livekit-sip service, shown to the admin for configuring
    # the SIP trunk on the carrier side. Odoo itself does not dial it.
    livekit_sip_uri = fields.Char(string="LiveKit SIP URI")
    livekit_verify_webhooks = fields.Boolean(
        default=True, string="Verify LiveKit Webhooks")
    livekit_auto_sync = fields.Boolean(default=True)
    # Shared secret for the agent worker / recording uploader sidecar
    # (Bearer auth on /livekit/api/* and /livekit/webhook/recording/*).
    livekit_agent_token = fields.Char(groups="base.group_erp_manager")
    # Written by the worker heartbeat route.
    livekit_worker_last_seen = fields.Char(readonly=True)
    # AI provider keys for the voice-agent worker. Named without the
    # livekit_ prefix on purpose: like openai_api_key in core these are
    # vendor keys, not LiveKit resources (ADR-148).
    deepgram_api_key = fields.Char(groups="base.group_erp_manager")
    display_deepgram_api_key = fields.Char(string="Deepgram API Key")
    elevenlabs_api_key = fields.Char(groups="base.group_erp_manager")
    display_elevenlabs_api_key = fields.Char(string="ElevenLabs API Key")

    @api.model
    def _livekit_api_url(self):
        api_url = self.sudo().get_param("livekit_api_url")
        if api_url:
            return api_url
        ws_url = self.sudo().get_param("livekit_ws_url")
        if not ws_url:
            raise ValidationError("Set the LiveKit WS URL first!")
        parts = urlsplit(ws_url)
        scheme = {"ws": "http", "wss": "https"}.get(parts.scheme, parts.scheme)
        return urlunsplit((scheme, parts.netloc, parts.path, "", ""))

    @api.model
    def _livekit_credentials(self):
        # connect.settings is admin-only; credentials are read with sudo()
        # so no caller-level model access check is needed here.
        api_key = self.sudo().get_param("livekit_api_key")
        api_secret = self.sudo().get_param("livekit_api_secret")
        if not api_key or not api_secret:
            raise ValidationError("Set the LiveKit API key and secret first!")
        return api_key, api_secret

    @api.model
    def _livekit_api_call(self, path, *args):
        """Run one LiveKit server API call from synchronous Odoo code.

        ``path`` is ``"<service>.<method>"`` on ``livekit.api.LiveKitAPI``
        (e.g. ``"room.create_room"``, ``"sip.create_sip_participant"``).
        The SDK is asyncio-only, so every call runs a private event loop:
        only use this from threaded HTTP/cron workers, never from the
        gevent websocket worker where a loop may already be running.
        """
        api_key, api_secret = self._livekit_credentials()
        url = self._livekit_api_url()
        try:
            return _livekit_request(url, api_key, api_secret, path, *args)
        except RuntimeError as exc:
            raise ValidationError(
                "LiveKit API calls must run in a threaded worker "
                "(no active event loop): {}".format(exc)) from exc
        except lk_api.TwirpError as exc:
            if exc.code == "not_found":
                raise LivekitNotFound(
                    "LiveKit API error (not_found): {}".format(exc.message)
                ) from exc
            # Rejected credentials arrive as plain text, so the SDK reports
            # an unknown code and an empty message. The status explains it.
            raise ValidationError(
                "LiveKit API error ({}, HTTP {}): {}".format(
                    exc.code, getattr(exc, "status", "?"), exc.message)
            ) from exc
        except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
            raise ValidationError(
                "Cannot reach the LiveKit server: {}".format(
                    str(exc) or type(exc).__name__)) from exc

    @api.model
    def _livekit_undo_on_rollback(self, path, make_request, is_kept=None):
        """Undo a remote change if this transaction does not commit.

        Read the credentials now: the cursor is unusable in the callback.
        A file import rolls back to a savepoint and then commits. Pass
        ``is_kept`` to check after the commit that the change was saved.
        """
        api_key, api_secret = self._livekit_credentials()
        url = self._livekit_api_url()

        def undo():
            try:
                _livekit_request(
                    url, api_key, api_secret, path, make_request())
            except Exception as exc:
                logger.warning('LiveKit rollback %s: %s', path, exc)

        def undo_if_lost():
            if not is_kept():
                undo()

        self.env.cr.postrollback.add(undo)
        if is_kept:
            self.env.cr.postcommit.add(undo_if_lost)

    @api.model
    def _livekit_push_sip(self, resource, sid, info):
        """Update a SIP resource in place, or create it.

        Replacing it by delete and create would lose the new SID on a
        rollback. LiveKit would then refuse every later push, because the
        orphan already uses the same numbers.
        """
        if sid:
            try:
                return self._livekit_api_call(
                    "sip.update_{}".format(resource), sid, info)
            except LivekitNotFound as exc:
                logger.warning('LiveKit %s %s is recreated: %s',
                               resource, sid, exc)
        create_request, delete_path, delete_request = \
            LIVEKIT_SIP_RESOURCES[resource]
        resp = self._livekit_api_call(
            "sip.create_{}".format(resource), create_request(info))
        model, field, get_sid = LIVEKIT_SIP_OWNERS[resource]
        self._livekit_undo_on_rollback(
            delete_path, lambda: delete_request(resp),
            is_kept=lambda: self._livekit_sid_saved(
                model, field, get_sid(resp)))
        return resp

    @api.model
    def _livekit_sid_saved(self, model, field, sid):
        env = self.env
        if env.cr.closed:
            # Odoo 20 closes the request cursor before the commit hooks run.
            with env.registry.cursor() as cr:
                return bool(env(cr=cr)[model].sudo().search_count(
                    [(field, '=', sid)]))
        return bool(env[model].sudo().search_count([(field, '=', sid)]))

    @api.model
    def _livekit_create_token(self, identity, room_name, name=None, ttl=3600):
        """Mint a LiveKit room access JWT. Pure-sync, no server round-trip."""
        api_key, api_secret = self._livekit_credentials()
        token = lk_api.AccessToken(api_key, api_secret).with_identity(identity)
        if name:
            token = token.with_name(name)
        grants = lk_api.VideoGrants(room_join=True, room=room_name)
        return (
            token.with_grants(grants)
            .with_ttl(datetime.timedelta(seconds=ttl))
            .to_jwt()
        )

    @api.model
    def _livekit_require_admin(self):
        if not self.env.su and not self.env.user.has_group('connect.group_admin'):
            raise AccessError('Only Connect administrators can manage LiveKit.')

    def livekit_sync(self):
        self._livekit_require_admin()
        api_url_check = self.check_api_url()
        if api_url_check:
            raise ValidationError(api_url_check)
        try:
            # Connectivity + credentials check.
            self._livekit_api_call("room.list_rooms", lk_api.ListRoomsRequest())
            # Trunk sync includes caller IDs and dependent dispatch rules.
            self.env["connect.livekit.trunk"].sync()
            self.connect_notify(
                "LiveKit server synced successfully", title="Sync Complete")
        except ValidationError as e:
            # A phone number or a SID in the message can contain 401 too.
            if 'unauthorized' in str(e).lower() or 'HTTP 401' in str(e):
                raise ValidationError(
                    'Error authenticating requests to the LiveKit API! '
                    'Check your API key and secret!')
            raise

    @api.model
    def originate_call(self, number, res_model=None, res_id=None, user=None,
                       **kwargs):
        # Dispatch by the user's click-to-call provider; fall through to
        # other installed telephony modules when it is not LiveKit.
        if self._get_originate_provider(user) != 'livekit':
            return super().originate_call(
                number, res_model=res_model, res_id=res_id, user=user,
                **kwargs)
        if not user:
            user = self.env.user
        connect_user = user.connect_user
        if not connect_user:
            raise ValidationError('User does not have a PBX user defined!')
        if (not connect_user.sudo().livekit_client_enabled
                or not self.sudo().get_param('livekit_ws_url')
                or not user.sudo().has_group('connect.group_user')):
            raise ValidationError('LiveKit web phone is not enabled!')
        number = strip_number(number)
        if not isinstance(number, str) or not re.fullmatch(r'[0-9]+', number):
            raise ValidationError('Enter a valid phone number.')
        if len(number) > MAX_EXTEN_LEN:
            number = '+{}'.format(number)
        partner_id = False
        caller_name = ''
        obj = self.env[res_model].browse(res_id) if res_model and res_id \
            else False
        if res_model == 'res.partner' and obj:
            partner_id = res_id
            caller_name = obj.display_name
        elif obj and hasattr(obj, 'partner_id') and obj.partner_id:
            partner_id = obj.partner_id.id
            caller_name = obj.partner_id.display_name
        elif obj and hasattr(obj, 'partner') and obj.partner:
            partner_id = obj.partner.id
            caller_name = obj.partner.display_name
        callerid = connect_user.sudo().livekit_outgoing_callerid
        if not callerid:
            callerid = self.env[
                'connect.livekit.outgoing_callerid'].sudo().search(
                    [('is_default', '=', True)], limit=1)
        if not callerid:
            raise ValidationError(
                'No LiveKit outgoing caller ID is configured!')
        trunk = callerid.trunk
        if not trunk.outbound_trunk_sid:
            trunk._push_outbound()
        if not trunk.outbound_trunk_sid or not trunk.outbound_address:
            raise ValidationError(
                'The LiveKit outbound trunk is not configured: set the '
                'outbound address and at least one outgoing caller ID on '
                'trunk "{}"!'.format(trunk.name))
        room_name = 'out-{}'.format(uuid.uuid4().hex[:8])
        # Participant webhooks can arrive before this transaction commits.
        self.env['connect.call']._livekit_lock_room(room_name)
        # A failure after dialing must not leave the callee's phone ringing
        # without a call in Odoo. Deleting the room ends the carrier leg.
        self._livekit_undo_on_rollback(
            'room.delete_room',
            lambda: lk_api.DeleteRoomRequest(room=room_name))
        self._livekit_api_call('room.create_room', lk_api.CreateRoomRequest(
            name=room_name,
            empty_timeout=300,
            metadata=json.dumps({
                'user_id': user.id,
                'partner_id': partner_id or False,
                'number': number,
            }),
        ))
        # Dial the PSTN leg; the sip.callID becomes the channel sid the
        # participant webhooks reconcile on.
        info = self._livekit_api_call(
            'sip.create_sip_participant',
            lk_api.CreateSIPParticipantRequest(
                sip_trunk_id=trunk.outbound_trunk_sid,
                sip_call_to=number,
                sip_number=callerid.number,
                room_name=room_name,
                participant_identity='sip-callee',
                participant_name=caller_name or number,
                krisp_enabled=trunk.krisp_enabled,
            ))
        call_vals = {
            'livekit_room_name': room_name,
            'partner': partner_id,
            'called': number,
            'caller': callerid.number,
            'status': 'initiated',
            'caller_pbx_user': connect_user.id,
            'caller_user': user.id,
            'direction': 'outgoing',
            'call_type': 'phone',
        }
        Call = self.env['connect.call'].sudo()
        call = Call.search([('livekit_room_name', '=', room_name)], limit=1)
        if call:
            write_vals = {
                key: value for key, value in call_vals.items()
                if value and not call[key]
            }
            if write_vals:
                call.with_context(tracking_disable=True).write(write_vals)
        else:
            call = Call.with_context(tracking_disable=True).create(call_vals)
        sid = getattr(info, 'sip_call_id', None) or getattr(
            info, 'participant_id', None)
        if sid:
            channel_vals = {
                'sid': sid,
                'call': call.id,
                'technical_direction': 'outbound-api',
                'caller_user': user.id,
                'caller_pbx_user': connect_user.id,
                'partner': partner_id,
                'called': number,
                'caller': callerid.number,
                'status': 'in-progress',
            }
            Channel = self.env['connect.channel'].sudo()
            channel = Channel.search([('sid', '=', sid)], limit=1)
            if channel:
                channel.with_context(tracking_disable=True).write({
                    key: value for key, value in channel_vals.items()
                    if value and key not in ('sid', 'status')
                })
            else:
                Channel.with_context(tracking_disable=True).create(
                    channel_vals)
        else:
            debug(self, 'LiveKit originate returned no sip_call_id; the '
                        'participant webhook will create the channel.',
                  level='warning')
        payload = {
            'action': 'join',
            'room_name': room_name,
            'number': number,
            'name': caller_name,
        }
        # A dial from the widget belongs to that tab. A regular click-to-call
        # still relies on the user's private bus channel.
        if kwargs.get('livekit_web_phone'):
            return payload
        self.env['bus.bus']._sendone(
            user.partner_id, 'connect_livekit.call', payload)
        return True

    def action_generate_livekit_agent_token(self):
        self._livekit_require_admin()
        self.sudo().set_param(
            "livekit_agent_token", secrets.token_urlsafe(32))
        self.connect_notify(
            "LiveKit agent token regenerated. Update the worker environment!",
            title="LiveKit")

    def write(self, vals):
        if self.env.context.get("skip_protected_fields"):
            return super(Settings, self).write(vals)
        res = super(Settings, self).write(vals)
        changed_fields = {}
        for field_name in LIVEKIT_PROTECTED_FIELDS:
            if field_name in vals:
                secret = (vals[field_name] or "").strip()
                if secret and not secret.strip("*"):
                    # The mask itself was sent back, the secret is unchanged.
                    continue
                # An emptied field removes the stored secret as well.
                changed_fields[
                    field_name.replace("display_", "")] = secret or False
                changed_fields[field_name] = "*" * len(secret) or False
        if changed_fields:
            self.with_context(
                skip_protected_fields=True
            ).sudo().write(changed_fields)
        if release.version_info[0] >= 20:
            self.env.transaction.invalidate_ormcache()
        elif release.version_info[0] >= 17:
            self.env.registry.clear_cache()
        else:
            self.clear_caches()
        return res
