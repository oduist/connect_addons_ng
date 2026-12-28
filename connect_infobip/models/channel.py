# -*- coding: utf-8 -*-
import logging
import re

from psycopg2.extensions import TransactionRollbackError

from odoo import fields, models, api

from odoo.addons.connect.models.call import CALL_END_STATUSES
from odoo.addons.connect.models.settings import debug

logger = logging.getLogger(__name__)

INFOBIP_STATUS_MAP = {
    'CALL_RECEIVED': 'ringing',
    'CALL_RINGING': 'ringing',
    'CALL_PRE_ESTABLISHED': 'ringing',
    'CALL_ANSWERED': 'in-progress',
    'CALL_ESTABLISHED': 'in-progress',
    'CALL_FINISHED': 'completed',
}

INFOBIP_FAIL_MAP = {
    'NO_ANSWER': 'no-answer',
    'BUSY': 'busy',
    'REJECTED': 'busy',
    'DECLINED': 'busy',
    'CANCELED': 'canceled',
    'CANCELLED': 'canceled',
}

INFOBIP_FINAL_STATES = dict(INFOBIP_FAIL_MAP, FINISHED='completed', FAILED='failed')

# An international number as Infobip sends it. Shorter values are extensions
# or service codes.
BARE_NUMBER_RE = re.compile(r'^[1-9][0-9]{6,}$')

# Infobip refuses a longer ring.
MAX_CONNECT_TIMEOUT = 60


class Channel(models.Model):
    """Infobip adapter of the shared channel ledger.

    One Infobip call leg = one channel, keyed by sid = callId. Infobip has
    no parent-call concept, so parent_sid is synthesized by whoever creates
    the child leg and echoed through the leg's customData; ring-machine
    state lives on the parent (inbound) channel (ADR-036).
    """
    _inherit = 'connect.channel'

    infobip_leg = fields.Boolean(readonly=True)
    infobip_dialog_id = fields.Char(readonly=True)
    infobip_route_number = fields.Many2one(
        'connect.infobip.number', ondelete='set null')
    infobip_route_user = fields.Many2one(
        'connect.user', ondelete='set null')
    infobip_route_step = fields.Integer(default=0)
    infobip_originate_dest = fields.Char(readonly=True)
    infobip_pending_say = fields.Char()
    infobip_pending_say_language = fields.Char()
    infobip_hangup_after_say = fields.Boolean()
    infobip_last_event_ts = fields.Char()

    @api.model
    def _infobip_event_call(self, event):
        """Extract the call object from an event envelope. The final events
        (CALL_FINISHED, CALL_FAILED) carry a callLog instead of a call."""
        properties = event.get('properties') or {}
        call = properties.get('call') or properties.get('callLog') or {}
        if not call and isinstance(event.get('call'), dict):
            call = event['call']
        return call

    @api.model
    def _map_infobip_params(self, event):
        """Map an Infobip voice event to the generic dict consumed by
        process_channel_event(). Returns None for non-status events."""
        call = self._infobip_event_call(event)
        custom = call.get('customData') or {}
        endpoint = call.get('endpoint') or {}
        etype = (event.get('type') or event.get('event') or '').upper()
        if etype == 'CALL_FAILED':
            code = ((event.get('properties') or {}).get('errorCode')
                    or call.get('errorCode') or {})
            if isinstance(code, str):
                code = {'name': code}
            status = INFOBIP_FAIL_MAP.get(
                (code.get('name') or '').upper(), 'failed')
        else:
            status = INFOBIP_STATUS_MAP.get(etype)
            if not status:
                return None

        is_webrtc = (endpoint.get('type') or '').upper() == 'WEBRTC'

        def e164(number):
            # The ledger and the contacts store phone numbers with the plus.
            # The caller of a web phone can be a long extension: keep it.
            if (not is_webrtc and isinstance(number, str)
                    and BARE_NUMBER_RE.match(number)):
                return '+' + number
            return number

        def endpoint_address(ep):
            if is_webrtc and ep.get('identity'):
                # client:{identity}@infobip parses through the core
                # _get_channel_numbers regex and our get_user_by_uri.
                return 'client:{}@infobip'.format(ep['identity'])
            return e164(ep.get('phoneNumber')) or ep.get('identity') or ''

        direction = (call.get('direction') or '').upper()
        if direction == 'OUTBOUND':
            caller = e164(call.get('from'))
            called = endpoint_address(endpoint) or e164(call.get('to'))
            tech_dir = custom.get('technical_direction') or 'outbound-dial'
        else:
            if is_webrtc:
                caller = endpoint_address(endpoint)
            else:
                caller = e164(call.get('from'))
            # A web phone calls the application, the dialed number is in
            # customData.
            called = custom.get('dialed_number') or e164(call.get('to'))
            tech_dir = 'inbound'
        params = {
            'sid': (event.get('callId') or call.get('id')
                    or call.get('callId')),
            'caller': caller,
            'called': called,
            'to': e164(call.get('to')),
            'technical_direction': tech_dir,
            'status': status,
            'call_type': 'phone',
        }
        # Trust duration only on terminal events; earlier events would
        # zero the counter (process_channel_event always writes it).
        if status in CALL_END_STATUSES:
            params['duration'] = int(call.get('duration') or 0)
        if custom.get('parent_sid'):
            params['parent_sid'] = custom['parent_sid']
        for key in ('caller_pbx_user_id', 'called_pbx_user_id'):
            if custom.get(key):
                try:
                    params[key] = int(custom[key])
                except (TypeError, ValueError):
                    pass
        return params

    @api.model
    def _on_infobip_event(self, event):
        """Feed an Infobip status event into the shared ledger.

        Return an empty recordset for ignored events so the dispatcher
        cannot run the corresponding call-control action again.
        """
        params = self._map_infobip_params(event)
        if not params or not params.get('sid'):
            debug(self, 'Infobip event without callId dropped.', level='warning')
            return self.browse()
        channel = self.sudo().search([('sid', '=', params['sid'])], limit=1)
        ts = event.get('timestamp') or ''
        etype = (event.get('type') or event.get('event') or '').upper()
        call = self._infobip_event_call(event)
        custom = call.get('customData') or {}
        if channel:
            if channel.status in CALL_END_STATUSES:
                return self.browse()
            if etype == 'CALL_RECEIVED' and (
                    channel.infobip_route_number or channel.infobip_route_user
                    or channel.infobip_dialog_id or channel.infobip_hangup_after_say):
                return self.browse()
            # A final event always counts. Without its Z, a time in whole
            # seconds sorts before the fractions of the same second.
            if (ts and channel.infobip_last_event_ts
                    and params['status'] not in CALL_END_STATUSES
                    and ts.rstrip('Z') < channel.infobip_last_event_ts.rstrip('Z')):
                debug(self, 'Dropping stale event for channel {}.'.format(
                    channel.id))
                return self.browse()
            for name in ('caller', 'called', 'to'):
                params[name] = params.get(name) or channel[name]
            if channel.technical_direction:
                params['technical_direction'] = channel.technical_direction
            if 'duration' not in params:
                params['duration'] = channel.duration
        # A webhook may be the first evidence of an outbound agent leg.
        # Keep the actual destination even when the endpoint is a PSTN phone.
        dest = channel.infobip_originate_dest
        if params['technical_direction'] == 'outbound-api':
            dest = dest or custom.get('originate_dest')
            if dest:
                params['called'] = dest
        logged = bool(channel)
        channel = self.process_channel_event(params)
        channel._infobip_set_bridged_partner()
        vals = {'infobip_leg': True}
        if dest:
            vals['infobip_originate_dest'] = dest
        if ts:
            vals['infobip_last_event_ts'] = ts
        if (params['technical_direction'] == 'outbound-api'
                and not (logged and channel.partner) and custom.get('Partner')):
            # Click-to-call started from this contact's record. Others can
            # share the number.
            try:
                partner = self.env['res.partner'].sudo().browse(
                    int(custom['Partner'])).exists()
                if partner:
                    vals['partner'] = partner.id
            except (TypeError, ValueError):
                pass
        channel.write(vals)
        return channel

    def _infobip_set_bridged_partner(self):
        """The leg to a user's external phone and a forwarded leg show our own
        number as the caller, which can belong to our own company, or reach a
        contact who only takes the call. The contact is on the first leg."""
        parent = self.parent_channel
        if parent and self.partner != parent.partner and (
                self.called_pbx_user
                or (parent.technical_direction == 'inbound' and not parent.caller_pbx_user)):
            self.partner = parent.partner

    def _infobip_lock(self):
        """Lock this leg before a REST action that must run once.

        If someone changed the leg or its call meanwhile, PostgreSQL refuses
        the lock and Odoo replays the event before anything is dialed.
        """
        self.ensure_one()
        # Without arguments Odoo 15 flushes every model.
        self.flush()
        self.env.cr.execute(
            'SELECT id FROM connect_channel WHERE id = %s FOR UPDATE', [self.id])
        if self.call:
            # The new leg updates the call after the dial.
            self.env.cr.execute(
                'SELECT id FROM connect_call WHERE id = %s FOR UPDATE', [self.call.id])

    # --- REST leg actions -------------------------------------------------

    def _infobip_answer_say_hangup(self, text, language='en'):
        """Answer (when needed), say the text, hang up. The chain is driven
        by CALL_ESTABLISHED -> say and SAY_FINISHED -> hangup events."""
        self.ensure_one()
        self.write({
            'infobip_pending_say': text,
            'infobip_pending_say_language': language,
            'infobip_hangup_after_say': True,
        })
        if self.status == 'in-progress':
            self._infobip_flush_pending_say()
        else:
            try:
                self.env['connect.settings']._infobip_api_request(
                    'POST', '/calls/1/calls/{}/answer'.format(self.sid), {})
            except Exception as e:
                logger.warning('Answer failed for %s: %s', self.sid, e)

    def _infobip_flush_pending_say(self):
        self.ensure_one()
        if not self.infobip_pending_say:
            return
        text = self.infobip_pending_say
        language = self.infobip_pending_say_language or 'en'
        self.infobip_pending_say = False
        self._infobip_lock()
        try:
            self.env['connect.settings']._infobip_api_request(
                'POST', '/calls/1/calls/{}/say'.format(self.sid),
                {'text': text, 'language': language})
        except Exception as e:
            logger.warning('Say failed for %s: %s', self.sid, e)
            if self.infobip_hangup_after_say:
                self._infobip_hangup()

    def _infobip_hangup(self):
        self.ensure_one()
        try:
            self.env['connect.settings']._infobip_api_request(
                'POST', '/calls/1/calls/{}/hangup'.format(self.sid), {})
        except Exception as e:
            logger.warning('Hangup failed for %s: %s', self.sid, e)

    def _infobip_hangup_parent(self):
        """The other party of a finished conversation must not stay on a
        silent line: our dialogs do not hang up the parent."""
        self.ensure_one()
        parent = self.parent_channel
        if parent and parent.status not in CALL_END_STATUSES:
            parent._infobip_hangup()

    def _infobip_create_dialog(self, endpoint, from_, custom_data,
                               connect_timeout=45, record=False,
                               called=None, called_pbx_user_id=None):
        """Bridge this leg to a new child leg via a Dialog.

        The platform keeps this leg ringing, answers it when the child
        answers, bridges media, and turns child no-answer/decline into
        CALL_FAILED + DIALOG_FAILED; the per-step timer is the platform's
        connectTimeout — no Odoo timers (ADR-036). Returns the child
        channel (may be empty when the response carries no child id yet).
        """
        self.ensure_one()
        self._infobip_lock()
        Settings = self.env['connect.settings']
        cfg = Settings.sudo().get_param('infobip_calls_configuration_id')
        request_from = from_
        if endpoint.get('type') == 'PHONE':
            # Infobip documents its phone numbers without the plus.
            endpoint = dict(endpoint, phoneNumber=(endpoint.get('phoneNumber') or '').lstrip('+'))
            request_from = (from_ or '').lstrip('+')
        custom_data = dict(custom_data or {})
        custom_data.setdefault('parent_sid', self.sid)
        custom_data.setdefault('technical_direction', 'outbound-dial')
        child_request = {
            'endpoint': endpoint,
            'from': request_from,
            'callsConfigurationId': cfg,
            'connectTimeout': min(connect_timeout, MAX_CONNECT_TIMEOUT),
            'customData': custom_data,
        }
        call_duration_limit = int(
            Settings.sudo().get_param('call_duration_limit') or 0)
        payload = {
            'parentCallId': self.sid,
            'childCallRequest': child_request,
            # By default the end of the child also ends the parent. An
            # unanswered caller must stay for the next step or the message.
            'propagationOptions': {'childCallHangup': False},
        }
        if self.technical_direction == 'inbound':
            # Otherwise the caller hears silence while the user's phone rings.
            payload['propagationOptions']['childCallRinging'] = True
        if call_duration_limit:
            # The limit belongs to the dialog, not to the child call.
            payload['maxDuration'] = call_duration_limit
        if record:
            payload['recording'] = {'recordingType': 'AUDIO'}
        resp = Settings._infobip_api_request('POST', '/calls/1/dialogs', payload)
        dialog_id = resp.get('id')
        self.infobip_dialog_id = dialog_id
        child_sid = (resp.get('childCallId')
                     or (resp.get('childCall') or {}).get('id'))
        child_channel = self.browse()
        if child_sid:
            params = {
                'sid': child_sid,
                'technical_direction': custom_data['technical_direction'],
                'caller': from_,
                'called': called or '',
                'status': 'initiated',
                'parent_sid': self.sid,
            }
            if called_pbx_user_id:
                params['called_pbx_user_id'] = called_pbx_user_id
            child_channel = self.sudo().process_channel_event(params)
            child_channel._infobip_set_bridged_partner()
            child_channel.write({
                'infobip_leg': True,
                'infobip_dialog_id': dialog_id,
            })
            self.env['connect.call'].process_call_event(child_channel)
        debug(self, 'Infobip dialog {} created: {} -> {}'.format(
            dialog_id, self.sid, child_sid))
        return child_channel

    # --- Ring machine -----------------------------------------------------

    def _infobip_start_user_ring(self, user):
        self.ensure_one()
        self.write({'infobip_route_user': user.id, 'infobip_route_step': 0})
        self._infobip_ring_step()

    def _infobip_ring_steps(self):
        """Ring steps of the routed user. A number or an extension can still
        point at an archived user, who is not called."""
        Flow = self.env['connect.infobip.user_callflow'].sudo()
        user = self.infobip_route_user
        if not user.active:
            return Flow
        return Flow.search([('user', '=', user.id)], order='prio, id')

    def _infobip_has_next_step(self, step_index=None):
        """Whether the routed user has a step after the given one. The ring
        may have moved on already when DIALOG_FAILED arrives first."""
        if step_index is None:
            step_index = self.infobip_route_step
        return step_index + 1 < len(self._infobip_ring_steps())

    def _infobip_ring_step(self):
        """Dial the current user_callflow step; called again by
        _infobip_advance_ring when the step's dialog fails."""
        self.ensure_one()
        if self.status in CALL_END_STATUSES:
            return
        user = self.infobip_route_user
        steps = self._infobip_ring_steps()
        index = self.infobip_route_step
        if index >= len(steps):
            self._infobip_ring_exhausted()
            return
        step = steps[index]
        if step.callflow_type == 'phone':
            endpoint = {
                'type': 'PHONE',
                'phoneNumber': user.infobip_phone_number,
            }
            called = user.infobip_phone_number
            # A PSTN leg must present an owned DID as its from number.
            from_ = ((self.infobip_route_number.phone_number
                      if self.infobip_route_number else '')
                     or self._infobip_default_callerid())
        else:
            endpoint = {
                'type': 'WEBRTC',
                'identity': user.infobip_identity,
            }
            called = 'client:{}@infobip'.format(user.infobip_identity)
            from_ = self.caller_number or self.caller or ''
        custom_data = {
            'called_pbx_user_id': str(user.id),
            # Echoed back on the child's events: guards against advancing
            # the machine twice for one step (CALL_FAILED + DIALOG_FAILED).
            'route_step': str(index),
            # Shown by the web phone as the calling party.
            'From': (self.caller_number or self.caller or '').replace('+', ''),
        }
        caller_user = self.caller_pbx_user
        if caller_user:
            # A colleague calls. The contact of this leg is the called party.
            custom_data['CallerName'] = caller_user.name or ''
            if caller_user.user:
                custom_data['Partner'] = str(caller_user.user.partner_id.id)
        elif self.partner:
            custom_data['Partner'] = str(self.partner.id)
            # An address can have no name, and customData accepts only strings.
            custom_data['CallerName'] = self.partner.display_name or ''
        elif self.caller_user:
            custom_data['CallerName'] = self.caller_user.name
        try:
            self._infobip_create_dialog(
                endpoint, from_, custom_data,
                connect_timeout=step.ring_timeout or 30,
                record=user.record_calls,
                called=called,
                called_pbx_user_id=user.id,
            )
        except TransactionRollbackError:
            raise
        except Exception as e:
            logger.warning(
                'Ring step %s failed for %s: %s', index, self.sid, e)
            self.write({
                'infobip_route_step': index + 1,
                'infobip_dialog_id': False,
            })
            self._infobip_ring_step()

    def _infobip_advance_ring(self, step_index=None, dialog_id=None):
        """Advance to the next ring step, exactly once per failed step."""
        self.ensure_one()
        self._infobip_lock()
        if self.status in CALL_END_STATUSES:
            return
        if not self.infobip_route_user:
            return
        current = self.infobip_route_step
        if step_index is not None:
            if step_index != current:
                return
        elif dialog_id:
            if dialog_id != self.infobip_dialog_id:
                return
        else:
            return
        self.write({
            'infobip_route_step': current + 1,
            'infobip_dialog_id': False,
        })
        self._infobip_ring_step()

    def _infobip_ring_exhausted(self):
        """All ring steps failed: recorded voicemail is deferred (ADR-036),
        so play the voicemail prompt or a generic apology and hang up."""
        self.ensure_one()
        user = self.infobip_route_user
        text = 'The user is unavailable. Please try again later. Goodbye!'
        language = 'en'
        if user and user.voicemail_enabled and user.voicemail_prompt:
            try:
                prompt = user.infobip_render_voicemail_prompt().strip()
                if prompt:
                    # An empty text would leave the caller on a silent line.
                    text = prompt
                    language = user.infobip_say_language()
            except Exception:
                logger.exception('Voicemail prompt render error:')
        self._infobip_answer_say_hangup(text, language=language)

    def _infobip_bridge_failed(self):
        """The only destination of this leg did not answer. Tell the waiting
        party and hang up, exactly once."""
        self.ensure_one()
        self._infobip_lock()
        if (self.status in CALL_END_STATUSES or self.infobip_route_user
                or self.infobip_hangup_after_say):
            return
        self._infobip_answer_say_hangup(
            'The call cannot be completed. Goodbye!')

    def _infobip_bridge_external(self, number):
        """Forward the inbound leg to the number's external destination."""
        self.ensure_one()
        if (number.external_callerid_mode == 'caller'
                and self.caller_number):
            from_ = self.caller_number
        else:
            from_ = number.phone_number
        try:
            # The administrator can type separators or a national number.
            dest = self.env['connect.settings']._infobip_dial_number(
                number.external_number, self.env.company.country_id.code)
            self._infobip_create_dialog(
                endpoint={'type': 'PHONE', 'phoneNumber': dest},
                from_=from_,
                custom_data={},
                connect_timeout=45,
                called=dest,
            )
        except TransactionRollbackError:
            raise
        except Exception as e:
            logger.warning(
                'External bridge failed for %s: %s', self.sid, e)
            self._infobip_answer_say_hangup(
                'The call cannot be completed. Goodbye!')

    # --- Click-to-call / web phone continuation ----------------------------

    def _infobip_on_established(self):
        """React to CALL_ESTABLISHED on this leg: flush a queued say, or
        bridge the click-to-call destination once the agent answered."""
        self.ensure_one()
        if self.infobip_pending_say:
            self._infobip_flush_pending_say()
            return
        # A repeated event must not dial again after a failed bridge.
        if (self.infobip_originate_dest and not self.infobip_dialog_id
                and not self.infobip_route_user
                and not self.infobip_hangup_after_say):
            self._infobip_bridge_originate_dest()

    def _infobip_bridge_originate_dest(self):
        self.ensure_one()
        dest = self.infobip_originate_dest
        exten = self.env['connect.infobip.exten'].sudo().search(
            [('number', '=', dest)], limit=1)
        if exten and exten.dst and exten.dst._name == 'connect.user':
            self._infobip_start_user_ring(exten.dst)
            return
        try:
            self._infobip_create_dialog(
                endpoint={'type': 'PHONE', 'phoneNumber': dest},
                # self.caller holds the callerId resolved at originate time.
                from_=self.caller,
                custom_data={},
                connect_timeout=45,
                record=(self.caller_pbx_user.record_calls
                        if self.caller_pbx_user else False),
                called=dest,
            )
        except TransactionRollbackError:
            raise
        except Exception as e:
            logger.warning(
                'Click-to-call bridge failed for %s: %s', self.sid, e)
            self._infobip_answer_say_hangup(
                'The call cannot be completed. Goodbye!')

    def _infobip_default_callerid(self):
        default = self.env['connect.infobip.outgoing_callerid'].sudo().search(
            [('is_default', '=', True)], limit=1)
        return default.number or ''

    # --- Webhook-loss safety net -------------------------------------------

    @api.model
    def infobip_close_stale(self):
        """Cron: reconcile long-non-terminal Infobip legs against the API
        and close the ones that ended without us seeing the webhook."""
        # Odoo 15 has no api.private. The cron runs as superuser.
        self.env['connect.settings']._infobip_require_admin()
        Settings = self.env['connect.settings']
        if not Settings.sudo().get_param('infobip_api_key'):
            return
        max_age = int(
            Settings.sudo().get_param('call_duration_limit') or 3600) + 900
        threshold = fields.Datetime.subtract(
            fields.Datetime.now(), seconds=max_age)
        stale = self.sudo().search([
            ('infobip_leg', '=', True),
            ('status', 'not in', CALL_END_STATUSES),
            ('create_date', '<', threshold),
        ], limit=20)
        for channel in stale:
            path = '/calls/1/calls/{}'.format(channel.sid)
            try:
                status = INFOBIP_FINAL_STATES.get(
                    (Settings._infobip_api_request('GET', path).get('state') or '').upper())
                if not status:
                    continue
            except Exception as e:
                # Other errors can contain the call id, which can include 404.
                if 'returned HTTP 404' in str(e):
                    status = ('completed' if channel.status == 'in-progress'
                              else 'no-answer')
                else:
                    logger.warning(
                        'Stale check failed for %s: %s', channel.sid, e)
                    continue
            data = {}
            try:
                # Only the history has the duration and outlives the call.
                data = Settings._infobip_api_request('GET', path + '/history')
                status = INFOBIP_FINAL_STATES.get((data.get('state') or '').upper(), status)
            except Exception as e:
                logger.info('No call history for %s: %s', channel.sid, e)
            updated = self.sudo().process_channel_event({
                'sid': channel.sid,
                'caller': channel.caller,
                'called': channel.called,
                'to': channel.to,
                'technical_direction': channel.technical_direction,
                'status': status,
                'duration': int(data.get('duration')
                                or channel.duration or 0),
            })
            self.env['connect.call'].process_call_event(updated)
            if status == 'completed':
                updated._infobip_hangup_parent()
            debug(self, 'Stale Infobip channel {} closed as {}.'.format(
                channel.id, status))
