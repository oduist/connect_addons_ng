# -*- coding: utf-8 -*-
import logging
import re
from urllib.parse import urljoin

import httpx

from odoo import fields, models, api
from odoo.exceptions import AccessError, ValidationError

from odoo.addons.connect.models.res_partner import format_number
from odoo.addons.connect.models.settings import debug

from .user import bird_e164


logger = logging.getLogger(__name__)

MAX_EXTEN_LEN = 4

# Bird developer platform (platform.bird.com). Regional hosts; the region
# is encoded in the access key prefix (bk_{region}_...).
BIRD_HOST_TEMPLATE = 'https://{region}.platform.bird.com'
BIRD_DEFAULT_REGION = 'eu1'

BIRD_PROTECTED_FIELDS = [
    'display_bird_access_key',
    'display_bird_webhook_signing_key',
]

# Events requested when registering the webhook endpoint, from the published
# catalog (bird.com/docs/guides/webhooks). One unknown name makes Bird refuse
# the whole list, and _register_webhook_endpoint() then falls back to SMS.
BIRD_WEBHOOK_EVENTS_SAFE = [
    'sms.accepted',
    'sms.sent',
    'sms.delivered',
    'sms.undelivered',
    'sms.failed',
    'sms.rejected',
    'sms.expired',
    'sms.received',
]
BIRD_WEBHOOK_EVENTS = BIRD_WEBHOOK_EVENTS_SAFE + [
    'whatsapp.received',
    'whatsapp.accepted',
    'whatsapp.sent',
    'whatsapp.delivered',
    'whatsapp.read',
    'whatsapp.failed',
    'whatsapp.rejected',
    'voice_call.initiated',
    'voice_call.answered',
    'voice_call.ended',
]

# How long Bird rings the destination once the agent has answered (1-120).
BIRD_DESTINATION_RING_TIMEOUT = 60
# Bird refuses calls with an agent ring timeout outside this range.
BIRD_AGENT_RING_TIMEOUT_RANGE = (5, 120)


def strip_number(number):
    """Strip number formatting"""
    if not isinstance(number, str):
        return number
    pattern = r"[\s\(\)\-\+]"
    return re.sub(pattern, "", number).lstrip("0")


class Settings(models.Model):
    _inherit = 'connect.settings'

    # Never grant this to connect.group_webhook: the webhook user is the
    # identity of all public webhook controllers, and get_param() returns
    # groups-restricted fields to group members. Signature validation in
    # the controller reads the signing secret via sudo() and is not affected.
    bird_access_key = fields.Char(groups="base.group_erp_manager")
    display_bird_access_key = fields.Char()
    # Signing secret (whsec_...) issued by Bird when the webhook endpoint
    # is registered. Returned by the API exactly once.
    bird_webhook_signing_key = fields.Char(groups="base.group_erp_manager")
    display_bird_webhook_signing_key = fields.Char()
    bird_verify_requests = fields.Boolean(
        default=True, string='Verify Bird Requests')
    bird_signature_tolerance = fields.Integer(
        default=300, string='Signature Timestamp Tolerance (seconds)')
    bird_sms_category = fields.Char(
        default='transactional', string='SMS Category',
        help='Content classification sent with outgoing SMS '
             '(e.g. transactional, marketing, authentication). Controls '
             'opt-out policy and compliance on the Bird side.')
    bird_ring_timeout = fields.Integer(
        default=30, string='Agent Ring Timeout (seconds)',
        help='How long Bird rings the agent phone on click-to-call.')

    @api.model
    def _get_bird_base_url(self):
        """Regional API base. The region is taken from the access key
        prefix (bk_{region}_...); ir.config_parameter connect.bird_api_url
        overrides the whole base for debugging.
        """
        override = self.env['ir.config_parameter'].sudo().get_param(
            'connect.bird_api_url')
        if override:
            return override.rstrip('/')
        access_key = self.sudo().get_param('bird_access_key') or ''
        match = re.match(r'^bk_([a-z0-9]+)_', access_key)
        region = match.group(1) if match else BIRD_DEFAULT_REGION
        return BIRD_HOST_TEMPLATE.format(region=region)

    @api.model
    def _bird_request(self, method, path, payload=None, params=None,
                      timeout=15, raise_exc=True):
        """Single entry point for Bird platform API calls.

        ``path`` is relative to /v1, e.g. '/sms/messages'. Returns the
        decoded JSON body ({} for empty responses) or False when the
        request failed and ``raise_exc`` is not set.
        """
        access_key = self.sudo().get_param('bird_access_key')
        if not access_key:
            raise ValidationError('Set Bird access key first!')
        url = '{}/v1{}'.format(self._get_bird_base_url(), path)
        headers = {
            'Authorization': 'Bearer {}'.format(access_key),
            'Content-Type': 'application/json',
        }
        try:
            res = httpx.request(
                method, url, json=payload, params=params,
                headers=headers, timeout=timeout)
        except UnicodeEncodeError as e:
            # For example a key copied while Bird showed it masked.
            message = 'The Bird access key contains invalid characters.'
            logger.error(message)
            if raise_exc:
                raise ValidationError(message) from e
            return False
        except httpx.HTTPError as e:
            message = 'Bird API connection error: {}'.format(e)
            logger.error(message)
            if raise_exc:
                raise ValidationError(message) from e
            return False
        debug(self, 'Bird {} {} -> {}'.format(method, path, res.status_code))
        if res.status_code in (200, 201, 202, 204):
            if not res.content:
                return {}
            try:
                return res.json()
            except ValueError:
                return {}
        message = self._format_bird_error(res)
        logger.error('Bird API error: %s %s -> %s', method, path, message)
        if raise_exc:
            raise ValidationError('Bird API error: {}'.format(message))
        return False

    @staticmethod
    def _format_bird_error(res):
        """Compact human message from a Bird error response.

        Platform errors come as {"error": {"message", "code",
        "details": [{"param", "message"}], "remediation"}}; some
        endpoints answer with a flat {"code", "message"}.
        """
        try:
            data = res.json()
            if isinstance(data, dict):
                error = data.get('error') if isinstance(
                    data.get('error'), dict) else data
                parts = []
                if error.get('message'):
                    parts.append(error['message'])
                for detail in error.get('details') or []:
                    if isinstance(detail, dict) and detail.get('message'):
                        parts.append('{}: {}'.format(
                            detail.get('param', ''), detail['message']))
                if error.get('remediation'):
                    parts.append(error['remediation'])
                if parts:
                    return '{} ({})'.format(' '.join(parts), res.status_code)
        except ValueError:
            pass
        return '{} {}'.format(res.status_code, (res.text or '')[:200])

    @api.model
    def _bird_paginate(self, path, params=None):
        """Iterate a cursor-paginated collection (data / next_cursor)."""
        params = dict(params or {})
        params.setdefault('limit', 100)
        while True:
            data = self._bird_request('GET', path, params=params,
                                      raise_exc=False)
            if not isinstance(data, dict) or not isinstance(data.get('data'), list):
                raise ValidationError('Incomplete Bird collection: {}'.format(path))
            yield from data['data']
            cursor = data.get('next_cursor')
            if not cursor:
                return
            params['starting_after'] = cursor

    @api.model
    def _check_bird_admin(self):
        if not self.env.su and not self.env.user.has_group('connect.group_admin'):
            raise AccessError('Only Connect administrators can manage Bird settings.')

    # Deliberately NOT named sync(): other providers (connect_twilio)
    # override connect.settings.sync() without chaining, so with
    # co-installation the last-loaded module would shadow it.
    def sync_bird(self):
        self._check_bird_admin()
        if not self.sudo().get_param('bird_access_key'):
            raise ValidationError('You must set the Bird access key!')
        api_url_check = self.check_api_url()
        if api_url_check:
            raise ValidationError(api_url_check)
        numbers_ok = self.env['connect.bird.number'].sync()
        templates_ok = self.env['connect.bird.message_template'].sync()
        if not (numbers_ok and templates_ok):
            return self.connect_notify(
                'Some Bird collections could not be synced. Check API scopes and logs.',
                title='Bird Sync Incomplete', sticky=True, warning=True)
        self.connect_notify(
            'Bird account synced successfully', title='Sync Complete')

    def _register_webhook_endpoint(self, url, events):
        """POST /v1/webhooks with a fallback to the known-safe event
        subset when the platform rejects event names it does not know.
        Returns the created endpoint object (with the one-time secret).
        """
        res = self._bird_request('POST', '/webhooks', {
            'url': url,
            'events': events,
        }, raise_exc=False)
        if res is False and events != BIRD_WEBHOOK_EVENTS_SAFE:
            logger.warning(
                'Bird webhook registration with the full event list '
                'failed; retrying with the known-safe SMS subset.')
            res = self._bird_request('POST', '/webhooks', {
                'url': url,
                'events': BIRD_WEBHOOK_EVENTS_SAFE,
            })
        elif res is False:
            raise ValidationError(
                'Bird webhook registration failed, check the Odoo log.')
        return res

    def _store_bird_signing_key(self, secret):
        self.sudo().with_context(skip_protected_fields=True).write({
            'bird_webhook_signing_key': secret,
            'display_bird_webhook_signing_key': '*' * len(secret),
        })

    @api.model
    def _mark_replaced_bird_webhooks(self, endpoint):
        """Only the secret of one endpoint is stored. The setup needs a new
        secret when the API URL returns to the address of another one."""
        self.env['connect.bird.webhook'].search(
            [('id', '!=', endpoint.id)]).write({'status': 'replaced'})

    def setup_bird_webhooks(self):
        """Register the single webhook endpoint (idempotent).

        Bird returns the signing secret (whsec_...) exactly once, in the
        creation response — it is stored on connect.settings immediately.
        """
        self.ensure_one()
        self._check_bird_admin()
        api_url = self.sudo().get_param('api_url')
        api_url_check = self.check_api_url()
        if api_url_check:
            raise ValidationError(api_url_check)
        url = urljoin(api_url, 'bird/webhook')
        existing = self.env['connect.bird.webhook'].search(
            [('url', '=', url)], limit=1)
        rotated = False
        if existing.sid and (
                existing.status == 'replaced'
                or not self.sudo().get_param('bird_webhook_signing_key')):
            # A second endpoint would leave the first one sending every event
            # with a secret that is no longer known. An error stops the setup.
            rotated = self._bird_request(
                'POST', '/webhooks/{}/rotate-secret'.format(existing.sid))
            if rotated.get('secret'):
                self._store_bird_signing_key(rotated['secret'])
                self._mark_replaced_bird_webhooks(existing)
        if existing and self.sudo().get_param('bird_webhook_signing_key'):
            subscribed = [name.strip() for name in (existing.events or '').split(',')
                          if name.strip()]
            missing = [name for name in BIRD_WEBHOOK_EVENTS if name not in subscribed]
            if existing.sid:
                # The endpoint can be registered by an earlier version or with
                # the SMS fallback. Bird also pauses an endpoint that keeps
                # failing and never resumes it by itself. An error must not
                # roll back a new secret, which Bird shows only once.
                res = self._bird_request(
                    'PATCH', '/webhooks/{}'.format(existing.sid),
                    {'status': 'active', 'events': subscribed + missing},
                    raise_exc=not rotated)
                if res is False:
                    self.connect_notify(
                        'The signing secret was replaced, but the Bird webhook '
                        'endpoint could not be updated. Run the setup again.',
                        title='Webhooks Setup', sticky=True, warning=True)
                    return
                existing.write({
                    'status': res.get('status') or existing.status,
                    'events': ', '.join(res.get('events') or subscribed + missing),
                })
                if missing:
                    self.connect_notify(
                        'Bird webhook endpoint updated. New events: {}.'.format(
                            ', '.join(missing)),
                        title='Webhooks Setup')
                    return
            self.connect_notify(
                'Bird webhook endpoint already registered for this URL.',
                title='Webhooks Setup')
            return
        res = self._register_webhook_endpoint(url, BIRD_WEBHOOK_EVENTS)
        secret = res.get('secret')
        if secret:
            self._store_bird_signing_key(secret)
        values = {
            'sid': res.get('id'),
            'url': url,
            'status': res.get('status'),
            'events': ', '.join(res.get('events') or []),
        }
        if existing:
            existing.write(values)
        else:
            existing = self.env['connect.bird.webhook'].create(values)
        if secret:
            self._mark_replaced_bird_webhooks(existing)
        events = res.get('events') or []
        problems = []
        if not secret:
            problems.append(
                'Bird returned no signing secret. Rotate it in Bird and paste '
                'it into the Webhook Signing Key field, or all events will be '
                'rejected.')
        missing = [name for name in BIRD_WEBHOOK_EVENTS if name not in events]
        if events and missing:
            problems.append(
                'Bird did not accept these events: {}. Check the access key '
                'and run the setup again to add them.'.format(
                    ', '.join(missing)))
        self.connect_notify(
            ' '.join(['Bird webhook endpoint registered ({} events).'.format(
                len(events))] + problems),
            title='Webhooks Setup', sticky=bool(problems),
            warning=bool(problems))

    @api.model
    def _build_bird_originate_payload(self, agent_number, from_number,
                                      destination):
        """Two-leg callback originate: dial the agent first, then connect
        to the destination with an inline voice sequence
        (bird.com/docs/guides/voice/create-calls). Bird reports the call to
        the registered webhook endpoint.
        """
        shortest, longest = BIRD_AGENT_RING_TIMEOUT_RANGE
        ring_timeout = int(self.sudo().get_param('bird_ring_timeout') or 30)
        return {
            'to': agent_number,
            'from': from_number,
            'ringing_timeout_seconds': max(shortest, min(ring_timeout, longest)),
            'sequence': {
                'entry_node_id': 'start',
                'trigger_data': {},
                'definition': {
                    'schema_version': 1,
                    'expression_environment': 'bird.cel.v1',
                    'nodes': [{
                        'id': 'start',
                        'type': 'trigger.start_call',
                        'type_version': 1,
                        'config': {},
                        'input': {},
                        'connections': {
                            'event': {'node_id': 'dial', 'port': 'input'}},
                    }, {
                        'id': 'dial',
                        'type': 'voice.dial',
                        'type_version': 3,
                        'config': {},
                        'input': {
                            'type': 'pstn',
                            'pstn': {'dest': destination, 'orig': from_number},
                            'timeout_seconds': BIRD_DESTINATION_RING_TIMEOUT,
                        },
                        'connections': {},
                    }],
                },
            },
        }

    @api.model
    def _bird_dial_number(self, number, partner):
        """E.164 for a dialed phone number. A national number needs the
        country of the contact or of the company."""
        number = re.sub(r'[\s().\-/]', '', number)
        if number.startswith('00'):
            number = '+' + number[2:]
        number = format_number(self, number, partner._get_country())
        if number.startswith('0'):
            raise ValidationError(
                'Add the country code to the phone number, or set the '
                'country of the contact or of your company.')
        number = bird_e164(number)
        if not number:
            raise ValidationError('Enter a phone number to call.')
        return number

    @api.model
    def originate_call(self, number, res_model=None, res_id=None, user=None,
                       **kwargs):
        # Dispatch by the user's click-to-call provider; fall through to
        # other installed telephony modules when it is not Bird.
        if self._get_originate_provider(user) != 'bird':
            return super().originate_call(
                number, res_model=res_model, res_id=res_id, user=user,
                **kwargs)
        dialed = strip_number(number) if isinstance(number, str) else ''
        if not dialed:
            raise ValidationError('Enter a phone number to call.')
        if not user:
            user = self.env.user
        connect_user = user.connect_user
        if not connect_user:
            raise ValidationError('User is not a Connect user!')
        if not connect_user.bird_phone_number:
            raise ValidationError(
                'Set the agent phone number (Bird) on the Connect user!')
        agent_phone = bird_e164(connect_user.bird_phone_number)
        if not agent_phone.startswith('+'):
            raise ValidationError(
                'Add the country code to the agent phone number (Bird) on the '
                'Connect user!')
        from_number = connect_user.bird_voice_number
        if (not from_number or from_number.status == 'removed'
                or not from_number.has_capability('voice')):
            from_number = self.env['connect.bird.number'].get_default_number('voice')
        partner_id = False
        obj = self.env[res_model].browse(res_id) if res_model and res_id else False
        if res_model == 'res.partner' and obj:
            partner_id = res_id
        elif obj and hasattr(obj, 'partner_id') and obj.partner_id:
            partner_id = obj.partner_id.id
        elif obj and hasattr(obj, 'partner') and obj.partner:
            partner_id = obj.partner.id
        if len(dialed) > MAX_EXTEN_LEN:
            number = self._bird_dial_number(
                number, self.env['res.partner'].browse(partner_id or []))
        else:
            number = dialed
        payload = self._build_bird_originate_payload(
            agent_phone, from_number.number, number)
        debug(self, 'Bird originate payload: {}'.format(payload))
        res = self._bird_request('POST', '/voice/calls', payload)
        # Voice events identify the leg. The call identifier is shared by all
        # legs and addresses the recordings.
        sid = res.get('initial_leg_id') or res.get('id')
        if not sid:
            raise ValidationError('Bird did not return a call identifier.')
        # Pre-create the agent leg so the voice webhooks update it instead
        # of creating a technical_direction-less duplicate. The destination
        # is stored at once: the bridged leg arrives later with its own id.
        ch = self.env['connect.channel'].sudo().process_channel_event({
            'sid': sid,
            'caller': from_number.number,
            'called': number,
            'to': agent_phone,
            'technical_direction': 'outbound-api',
            'status': 'initiated',
            'caller_pbx_user_id': connect_user.id,
        })
        # Several contacts can share the number. Keep the one that was called.
        if partner_id and (res_model == 'res.partner' or not ch.partner):
            ch.partner = partner_id
        self.env['connect.call'].sudo().process_call_event(ch)
        if ch.call:
            ch.call.bird_call_id = res.get('id') or sid

    @api.model
    def _drop_masked_secrets(self, vals):
        return {
            name: value for name, value in super()._drop_masked_secrets(vals).items()
            if not (name in BIRD_PROTECTED_FIELDS and value
                    and not value.strip().strip('*'))
        }

    def _store_protected_fields(self, vals):
        super()._store_protected_fields(vals)
        changed_fields = {}
        for field_name in BIRD_PROTECTED_FIELDS:
            if field_name in vals:
                # A pasted key can carry a line break, which breaks the header.
                value = (vals[field_name] or '').strip()
                changed_fields[field_name.replace('display_', '', 1)] = value or False
                changed_fields[field_name] = '*' * len(value) or False
        if changed_fields:
            self.with_context(
                skip_protected_fields=True
            ).sudo().write(changed_fields)
