# -*- coding: utf-8 -*-
from odoo.addons.connect import compat
import logging
import re

from markupsafe import escape

from odoo import fields, models, api
from odoo.exceptions import AccessError, ValidationError

from odoo.addons.connect.models.settings import debug
from odoo.addons.connect.models.call import CALL_END_STATUSES

from .ai_results import IDENTIFIER, ordered_turns, speech_text, split_insights
from .texml_response import VoiceResponse
from .schedule import HOURS, ROUTES
from .utils import DIAL_OUTCOMES, find_partner_matches, format_telnyx_debug_payload

logger = logging.getLogger(__name__)
_INLINE_ROUTE = object()

# Telnyx ends an AI conversation with a reason instead of an error code, and
# a failed conversation still reports the call itself as completed. Without
# this mapping such a call is only a suspiciously short entry in the history.
AI_CONVERSATION_ERROR_MESSAGES = {
    'greeting_error': (
        'The AI assistant could not generate its greeting audio, so the call '
        'ended immediately. Telnyx usually rejects the configured voice or a '
        'speaking speed the voice does not support.'
    ),
}


class Call(models.Model):
    _inherit = 'connect.call'

    telnyx_logged = fields.Boolean(copy=False, readonly=True)
    telnyx_attempt_at = fields.Datetime(
        'Attempted at', copy=False, readonly=True,
        help='Start time reported by Telnyx for a scheduled assistant call.')
    telnyx_hours_state = fields.Selection(
        HOURS, string='Working hours decision', readonly=True, copy=False, index=True,
        help='First closed branch or, if all were open, the last schedule checked.')
    telnyx_hours_point = fields.Selection(ROUTES, string='Schedule checked at', readonly=True, copy=False)
    telnyx_hours_at = fields.Datetime(string='Schedule check time', readonly=True, copy=False)

    @api.depends('telnyx_mailbox_id.company_id', 'telnyx_flow_version.company_id', 'telnyx_ai_fallback_company')
    def _compute_call_company(self):
        super()._compute_call_company()
        for call in self:
            scope = (call.routing_company_id or call.telnyx_mailbox_id.company_id or call.telnyx_flow_version.company_id
                     or call.telnyx_ai_fallback_company)
            if scope:
                call.company_id = scope

    telnyx_route_reason = fields.Selection(
        [*DIAL_OUTCOMES, ('paused', 'Incoming calls paused')],
        string='Telnyx fallback reason', readonly=True, copy=False)
    telnyx_attempt_ids = fields.One2many(
        'connect.telnyx.user_callflow_call', 'call', readonly=True, groups='connect.group_admin')
    telnyx_result = fields.Selection([
        ('active', 'In progress'), ('transferred', 'Transferred'),
        ('returned', 'Return attempted'), ('answered', 'Employee answered'),
        ('voicemail', 'Voicemail'), ('assistant', 'AI conversation'),
        *DIAL_OUTCOMES, ('paused', 'Incoming calls paused'), ('canceled', 'Canceled'), ('failed', 'Failed'),
        ('completed', 'Completed without employee attribution'),
    ], compute='_compute_telnyx_result', store=True, index=True, string='Telnyx outcome')

    @api.depends('status', 'answered_user', 'telnyx_logged', 'telnyx_call_sid',
                 'telnyx_ai_conversation_id', 'telnyx_voicemail_recording_id', 'telnyx_mailbox_received',
                 'channels.sid', 'channels.telnyx_forward_status', 'channels.telnyx_hosted', 'telnyx_route_reason',
                 'telnyx_attempt_ids.outcome', 'telnyx_delivery_state', 'telnyx_keypad_state')
    def _compute_telnyx_result(self):
        for call in self:
            # Older TeXML calls can predate the adapter flag and price collection.
            transfers = call.channels.filtered(lambda ch: ch.telnyx_forward_status and not ch.telnyx_hosted).sorted('id')
            if not (call.telnyx_logged or call.telnyx_call_sid or transfers
                    or call.telnyx_ai_conversation_id or call.telnyx_voicemail_recording_id
                    or call.telnyx_mailbox_received or call.telnyx_route_reason or call.telnyx_attempt_ids
                    or any((sid or '').startswith('v3:') for sid in call.channels.mapped('sid'))):
                result = False
            elif call.status not in CALL_END_STATUSES:
                result = 'active'
            elif call.telnyx_keypad_state in ('connected', 'ended'):
                result = 'transferred'
            elif transfers and transfers[-1].telnyx_forward_status in ('answered', 'returned'):
                result = ('transferred' if transfers[-1].telnyx_forward_status == 'answered'
                          else 'returned')
            elif call.answered_user:
                result = 'answered'
            elif call.telnyx_voicemail_recording_id or call.telnyx_mailbox_received:
                result = 'voicemail'
            elif call.telnyx_ai_conversation_id:
                result = 'assistant'
            elif call.telnyx_delivery_state == 'failed':
                result = 'failed'
            elif call.telnyx_route_reason:
                result = call.telnyx_route_reason
            else:
                outcomes = set(call.telnyx_attempt_ids.mapped('outcome'))
                if 'offline' in outcomes:
                    outcomes.add('unreachable')
                result = next((key for key, _label in DIAL_OUTCOMES if key in outcomes),
                              call.status.replace('-', '_'))
            call.telnyx_result = result

    telnyx_ai_assistant = fields.Many2one(
        'connect.telnyx.ai_assistant', string='Telnyx AI Assistant',
        ondelete='set null', readonly=True,
    )
    telnyx_ai_conversation_id = fields.Char(
        string='Telnyx AI Conversation', readonly=True, copy=False, index=True,
    )
    telnyx_ai_last_sync_at = fields.Datetime(readonly=True, copy=False)
    telnyx_group_steps = compat.Json(copy=False, readonly=True, groups='connect.group_admin')
    telnyx_salesperson = fields.Many2one('connect.user', readonly=True, copy=False)
    telnyx_salesperson_flow = fields.Many2one(
        'connect.telnyx.callflow', readonly=True, copy=False,
    )
    telnyx_ai_fallback_user = fields.Many2one('connect.user', readonly=True, copy=False)
    telnyx_ai_fallback_company = fields.Many2one('res.company', readonly=True, copy=False)

    @api.depends_context('tz')
    @api.depends('status', 'direction', 'create_date', 'telnyx_attempt_at')
    def _get_name(self):
        super()._get_name()
        for call in self.filtered('telnyx_attempt_at'):
            when = fields.Datetime.context_timestamp(call, call.telnyx_attempt_at)
            call.name = '%s outbound AI call at %s' % (
                (call.status or '').capitalize(), fields.Datetime.to_string(when))

    @api.model
    def _telnyx_call_for_sid(self, sid):
        if not sid:
            return self.browse()
        return self.env['connect.channel'].sudo().search([('sid', '=', sid)], limit=1).call

    def _telnyx_dial_ended(self, parent_sid):
        # The aggregate status can be "canceled" because of a single child.
        return bool(self and (self.answered_user or self.channels.filtered(
            lambda leg: (leg.sid == parent_sid and leg.status in CALL_END_STATUSES)
            or (leg.parent_channel and leg.status == 'completed'))))

    @api.model
    def _telnyx_inline_route(self, extension, company, caller):
        """Click-to-call prepares inline TeXML before the carrier issues its CallSid."""
        target = extension.sudo().with_context(telnyx_inline_dial=True)
        if company:
            target = target.with_context(allowed_company_ids=[company.id], telnyx_inline_route=_INLINE_ROUTE)
        return target._render(request={'Caller': caller, 'Called': extension.number}, params={})

    def _telnyx_route_company(self):
        """Return the explicit owner of this route, never an inferred employee company."""
        if not self and self.env.context.get('telnyx_inline_route') is _INLINE_ROUTE:
            return self.env.company
        call = self.sudo()
        return (call.routing_company_id or call.telnyx_flow_version.company_id
                or call.telnyx_mailbox_id.company_id or call.telnyx_ai_fallback_company)

    def _get_registration_records(self):
        self.ensure_one()
        if self.env.context.get('telnyx_late_missed'):
            return []
        if not self.telnyx_ai_fallback_company:
            records = super()._get_registration_records()
            company = self._telnyx_route_company()
            if company and self.telnyx_logged:
                return [target for target in records if 'company_id' in target._fields
                        and target.company_id == company]
            return records
        # A shared contact's chatter does not enforce the call's company rule.
        return self.partner.filtered(lambda rec: rec.company_id == self.telnyx_ai_fallback_company)

    def register_call_post_message(self, obj, **kwargs):
        previous = self.env.context.get('telnyx_prior_missed_partners')
        if previous and obj == self and kwargs.get('partner_ids'):
            recipients = [key for key in kwargs['partner_ids'] if key not in previous]
            if not recipients:
                return
            kwargs['partner_ids'] = recipients
        return super().register_call_post_message(obj, **kwargs)

    @api.model
    def _telnyx_on_call_action(self, params):
        debug(
            self,
            'On call action: %s' % format_telnyx_debug_payload(params),
        )
        response = VoiceResponse()
        response.hangup()
        return response.to_xml()

    telnyx_call_sid = fields.Char(
        string='Telnyx Call SID', readonly=True,
        help='Telnyx TeXML CallSid for fetching cost information'
    )
    telnyx_price = fields.Float(
        string='Telnyx Call Price', readonly=True, digits=(20, 12), group_operator=False,
        groups='connect.group_admin', copy=False
    )
    telnyx_price_unit = fields.Char(
        string='Telnyx Price Unit', readonly=True, groups='connect.group_admin', copy=False,
        help='The currency unit for call price (e.g., USD)'
    )
    telnyx_is_price_fetched = fields.Boolean(
        string='Telnyx Price Fetched', default=False, readonly=True, groups='connect.group_admin', copy=False,
        help='Indicates if call price has been fetched from Telnyx detail records'
    )
    telnyx_voicemail_audio = fields.Binary(
        string='Saved Telnyx Voicemail', attachment=True, readonly=True, copy=False)
    telnyx_voicemail_recording_id = fields.Char(
        string='Telnyx Voicemail Recording ID', readonly=True, copy=False,
        help='Telnyx recording resource of the voicemail. Its download links '
             'expire after 10 minutes, so playback requests a fresh one.',
    )

    @api.model
    def _telnyx_signed_event(self):
        from .queue_agent import SIGNED_DOMAIN
        return (self.env.context.get('telnyx_signed_domain') is SIGNED_DOMAIN
                and self.env.uid == self.env.ref('connect.user_connect_webhook').id)

    def _telnyx_unattributed_root(self, leg):
        self.ensure_one()
        return (self.channels == leg and self.telnyx_call_sid == leg.sid
                and self.caller == leg.caller and self.called == leg.called
                and self.direction == 'outgoing' and not (self.company_id or self.origin_model
                    or leg.parent_sid or leg.parent_channel or leg.caller_pbx_user or leg.called_pbx_user
                    or self.answered_user or self.caller_user or self._get_registration_targets()))

    @api.model
    def _telnyx_route_active(self, params):
        """Consume the application event, even when completion arrived first."""
        self = self.sudo()
        self._on_telnyx_call_status(params)
        sid = params.get('CallSid')
        if not sid:
            return True
        leg = self.env['connect.channel'].search([('sid', '=', sid)], limit=1)
        if leg.status not in CALL_END_STATUSES:
            return True
        # A late application must never run the dial plan again. It can still
        # identify a terminal leg whose first callback lacked Direction.
        company = leg.telnyx_pending_company_id
        call = leg.call
        if (company and call and self._telnyx_signed_event()
                and params.get('Direction') == 'inbound' and not params.get('ParentCallSid')
                and leg.caller and leg.caller == (params.get('Caller') or params.get('From'))
                and leg.called == (params.get('Called') or params.get('To'))
                and call._telnyx_unattributed_root(leg)):
            call = call.with_context(allowed_company_ids=[company.id])
            leg = leg.with_env(call.env)
            partner = call._telnyx_scoped_partner(leg.caller, company)
            leg.with_context(tracking_disable=True).write({
                'technical_direction': 'inbound', 'telnyx_pending_company_id': False, 'partner': partner.id})
            call.with_context(tracking_disable=True).write({
                'direction': 'incoming', 'routing_company_id': company.id, 'partner': partner.id,
                'telnyx_delivery_state': call.telnyx_delivery_state or 'late'})
            call._match_call_records()
            call.register_call(leg, {})
            call.env['connect.settings'].connect_reload_view('connect.call')
        return False

    @api.model
    def _telnyx_scoped_partner(self, party, company):
        partners = self.env['res.partner']
        matches = find_partner_matches(partners, party, company.country_id.code, company) if party else partners
        return matches if len(matches) == 1 else partners.browse()

    @api.model
    def _telnyx_company_event(self, channel, *, byon_company=None):
        """Snapshot DID, device or API origin ownership once, at call creation."""
        existing = channel.call or channel.parent_channel.call
        company = existing._telnyx_route_company()
        # The AI wizard seeds an outbound API leg without a PBX employee.
        api_origin = channel.technical_direction == 'outbound-api' and channel.telnyx_origin_company_id
        if not existing and not channel.parent_sid:
            if channel.caller_pbx_user or api_origin:
                company = channel.telnyx_origin_company_id
            elif byon_company and channel.technical_direction == 'inbound' and self._telnyx_signed_event():
                company = byon_company
            elif channel.called and (channel.technical_direction == 'inbound' or (
                    not channel.technical_direction and channel.status in CALL_END_STATUSES
                    and not channel.called_pbx_user and self._telnyx_signed_event())):
                number = self.env['connect.telnyx.number'].sudo().with_context(active_test=True).search([
                    ('phone_number', '=', channel.called)], limit=2)
                if len(number) > 1:
                    return self, channel
                if channel.technical_direction == 'inbound':
                    company = number.routing_company_id
                elif number.routing_company_id:
                    # The outgoing API leg can have the very same From and To.
                    # Keep a snapshot, but don't assign its contact or owner yet.
                    channel.telnyx_pending_company_id = number.routing_company_id
        # An outbound Dial on an inbound call can resolve the transfer
        # destination as a contact. Never promote it to the original caller,
        # even on numbers without an explicit routing company.
        if channel.parent_channel and existing.direction == 'incoming' and channel.partner != existing.partner:
            channel.with_context(tracking_disable=True).partner = existing.partner
        # Core may have matched bare PBX digits to an international subscriber.
        # Preserve an explicit click-to-call contact, never infer one here.
        internal = not channel.call and (channel.parent_channel or channel)._telnyx_dialed_extension()
        if internal and channel.partner and channel.technical_direction != 'outbound-api':
            channel.with_context(tracking_disable=True).partner = False
        if not company:
            return self, channel
        scoped = self.with_context(allowed_company_ids=[company.id], default_routing_company_id=company.id,
                                   default_telnyx_logged=True)
        channel = channel.with_env(scoped.env)
        # A global lookup can choose a private contact in another company.
        # Resolve the external party only once, before matching business
        # documents. A late device callback must not change that decision.
        partner = channel.partner
        # The document or AI wizard may have selected a specific contact.
        selected = api_origin and partner
        if not existing and not selected and not internal:
            party = channel.caller
            if channel.caller_pbx_user or api_origin:
                party = (channel.called or '').removeprefix('sip:').partition('@')[0]
                if not re.fullmatch(r'\+?[0-9]{5,15}', party):
                    party = False
            partner = scoped._telnyx_scoped_partner(party, company)
        if partner.company_id and partner.company_id != company:
            partner = partner.browse()
        if channel.partner != partner:
            channel.with_context(tracking_disable=True).partner = partner
        return scoped, channel

    @api.model
    def _on_telnyx_call_status(self, params, *, byon_company=None, capture_parent=None):
        """Telnyx TeXML webhook adapter: map params, delegate to core."""
        self = self.sudo()
        error_data = None
        if params.get('ErrorCode'):
            error_data = {
                'error_code': params.get('ErrorCode'),
                'error_message': params.get('ErrorMessage'),
            }
        if params.get('CallStatus') in ('conversation_created', 'conversation_ended'):
            return self._on_telnyx_ai_lifecycle(
                params, error_data or self._telnyx_ai_conversation_error(params))

        # Channel processing via Telnyx adapter → core
        channel = self.env['connect.channel']._on_telnyx_call_status(
            params, byon=bool(byon_company), capture_parent=capture_parent)
        if not channel:
            logger.error('No channel returned from _on_telnyx_call_status!')
            return False
        repeat_initiated = channel.env.context.get('telnyx_repeat_initiated')
        if channel.env.context.get('telnyx_replay'):
            # A signed answer can arrive after completion. Reconcile only the
            # transfer result, without reopening media controls or registering again.
            if (channel.status == 'completed' and params.get('CallStatus') == 'in-progress'
                    and channel.parent_channel and params.get('ParentCallSid') == channel.parent_sid
                    and channel.called and (params.get('Called') or params.get('To')) == channel.called
                    and self._telnyx_signed_event()):
                channel._confirm_telnyx_employee_transfer(late_answer=True)
            return channel.call.id
        if channel.parent_channel and not channel.parent_channel.call:
            channel.parent_channel._telnyx_link_callback()
        if channel.parent_sid and not channel.parent_channel.call and not channel.call:
            # A Dial callback can arrive before the application's own event.
            # Attach the child once the parent appears. Do not invent a second call.
            return False

        # Core call processing
        self, channel = self._telnyx_company_event(channel, byon_company=byon_company)
        # A queue can report each failed device for the first time after
        # hangup. Core already notified the users on the closed legs.
        prior = channel.parent_channel.call
        if (prior and not channel.call and prior.direction == 'incoming'
                and channel.status in CALL_END_STATUSES and channel.status != 'completed'
                and prior.status in CALL_END_STATUSES and prior.status != 'completed'
                and prior.called_users and all(leg.status in CALL_END_STATUSES for leg in prior.channels)):
            channel = channel.with_context(telnyx_prior_missed_partners=tuple(prior.called_users.partner_id.ids))
        call_id = self.process_call_event(channel, error_data)
        if channel.call and not channel.call.telnyx_logged:
            channel.call.telnyx_logged = True
        if channel.call and not channel.parent_channel:
            if not channel.parent_sid:
                channel._wa_mark_inbound_line()
            if channel.call.telnyx_call_sid != channel.sid:
                channel.call.telnyx_call_sid = channel.sid
            waiting = self.env['connect.channel'].search([
                ('parent_sid', '=', channel.sid), ('parent_channel', 'in', [False, channel.id]),
                ('call', '=', False), ('id', '!=', channel.id)], order='id')
            for child in waiting:
                child.parent_channel = channel
                scoped, child = self._telnyx_company_event(child)
                scoped.process_call_event(child)
                if child.status in CALL_END_STATUSES:
                    channel.call._mark_cost(child)
                if channel.call.telnyx_queue_id:
                    channel.call._queue_channel_update(child)

        if channel.call and channel.call.telnyx_queue_id:
            channel.call._queue_channel_update(channel)

        if (channel.parent_channel and channel.called_user and channel.status == 'completed'
                and channel.call.direction == 'incoming'):
            channel.call._telnyx_reconcile_recording_user(channel)

        if (channel.parent_channel and params.get('CallStatus') in ('in-progress', 'completed')
                and self._telnyx_signed_event()):
            channel._confirm_telnyx_employee_transfer()

        if (params.get('CallStatus') == 'in-progress' and channel.parent_channel
                and channel.parent_channel.telnyx_voice_session and self._telnyx_signed_event()):
            channel.parent_channel._consult_lock()
            channel.parent_channel._voice_answered(channel)

        conversation_id = params.get('ConversationId')
        if channel.call and conversation_id and channel.call._telnyx_accepts_conversation(conversation_id):
            channel.call.write({
                'telnyx_ai_conversation_id': conversation_id,
                'telnyx_ai_last_sync_at': fields.Datetime.now(),
            })

        # Desktop notification for incoming SIP calls
        if (channel.call
                and channel.call.direction == 'incoming'
                and params.get('CallStatus') == 'initiated' and not repeat_initiated
                and channel.parent_channel.status not in CALL_END_STATUSES
                and channel.called_user and '@' in (params.get('To') or '')
                and not channel.call.channels.filtered(
                    lambda ch: ch.id < channel.id and ch.called_user == channel.called_user
                    and ch.status not in CALL_END_STATUSES)
                # A colleague can answer before a delayed offer event arrives.
                # The leg being transferred can stay connected for a moment.
                and not channel.call.channels.filtered(
                    lambda ch: ch.parent_channel == channel.parent_channel
                    and ch.status == 'in-progress' and not ch.telnyx_forward_status)):
            channel._telnyx_connect_notify()

        # Cost fetching on call end
        if params.get('CallStatus') in CALL_END_STATUSES:
            if channel.call and channel.call.telnyx_consult_source and not channel.parent_channel:
                channel._consultation_finished()
            if channel.call:
                channel.call._mark_cost(channel)

        # Error notification to caller
        if error_data and channel.call:
            self._notify_telnyx_error(channel, error_data)

        return call_id

    def _telnyx_reconcile_recording_user(self, child):
        """A parent recording can finish before the answering SIP leg arrives."""
        self.ensure_one()
        parent = child.parent_channel
        winner = (self.telnyx_queue_step or {}).get('answer_sid')
        if (parent.call != self or parent.called_user or self.telnyx_mailbox_sid
                or (winner and winner != child.sid)
                or self.telnyx_ai_conversation_id or self.channels.filtered('telnyx_forward_status')
                or self.channels.filtered(lambda leg: leg.parent_channel == parent
                                          and leg.status in ('in-progress', 'completed')) != child):
            return
        pending = self.recording_ids.filtered(lambda rec: (
            rec.channel == parent and rec.call_sid == parent.sid and not rec.called_user
            and rec.telnyx_callback_key and rec.telnyx_callback_key == rec.telnyx_recording_id
            and rec.status == 'completed' and not rec._uses_provider_transcript()))
        if pending:
            pending.write({'called_user': child.called_user.id})

    @api.model
    def _notify_telnyx_error(self, channel, error_data):
        user = channel.caller_user or channel.call.caller_user
        if channel.call.direction == 'outgoing' and user:
            self.env['connect.settings'].connect_notify(
                notify_uid=user.id,
                title="Call Error",
                # The notification renders its message as trusted HTML.
                message=str(escape(error_data.get('error_message') or '')),
                warning=True,
            )

    @api.model
    def _telnyx_ai_conversation_error(self, params):
        """Turn a failed AI conversation into call error data.

        Telnyx reports the outcome of an assistant conversation as
        `CallStatus=conversation_ended` with a `Reason`, and reports the
        call leg itself as a normal `completed` afterwards. Only failure
        reasons become call errors; a caller who simply hung up is not an
        error. The reason list is not documented, so unknown failures are
        recognized by their name and reported verbatim rather than
        silently dropped.
        """
        if params.get('CallStatus') != 'conversation_ended':
            return None
        reason = (params.get('Reason') or '').strip()
        if not reason:
            return None
        if not (reason.endswith('_error') or reason.startswith('error')
                or 'fail' in reason):
            return None
        message = AI_CONVERSATION_ERROR_MESSAGES.get(
            reason,
            "The AI conversation ended with '{}'.".format(reason),
        )
        voice = ' '.join(part for part in (
            params.get('TtsProvider'),
            params.get('TtsModelId'),
            params.get('TtsVoiceId'),
        ) if part)
        if voice:
            message = '{} Voice: {}.'.format(message, voice)
        return {'error_code': reason, 'error_message': message}

    @api.model
    def _on_telnyx_vm_recording_status(self, params):
        if not (self.env.su or self.env.uid == self.env.ref('connect.user_connect_webhook').id
                or self.env.user.has_group('connect.group_admin')):
            raise AccessError('Voicemail callbacks require the webhook user.')
        debug(
            self.sudo(),
            'On recording status: %s' % format_telnyx_debug_payload(params),
        )
        channel = self.env['connect.channel'].sudo().search(
            [('sid', '=', params.get('CallSid'))], limit=1) if params.get('CallSid') else None
        if channel and channel.call:
            if ((channel.call._redaction_scope() or self.env['connect.settings']._redaction())
                    and not channel.call._telnyx_signed_event()):
                return True
            if channel.call.telnyx_mailbox_id:
                channel.call._handle_mailbox_callback(params)
                return True
            rid = params.get('RecordingSid')
            if (not re.fullmatch(r'[A-Za-z0-9_:-]{1,256}', rid or '')
                    or params.get('RecordingStatus', 'completed') != 'completed'
                    or compat.search_count(self.env['connect.telnyx.voicemail'].sudo(), [
                        ('recording_id', '=', rid)], limit=1)):
                return True
            try:
                duration = max(0, int(params.get('RecordingDuration') or 0))
            except (TypeError, ValueError):
                return True
            if rid == channel.call.telnyx_voicemail_recording_id:
                # Retries may omit the duration or report a provisional zero.
                duration = max(duration, channel.call.voicemail_duration)
            channel.call.write({
                'voicemail_url': '/connect/voicemail/%d' % channel.call.id,
                'voicemail_duration': duration,
                'telnyx_voicemail_recording_id': rid,
            })
        return True

    def _get_voicemail_src(self, proxy_recordings):
        # Resolve the current download link only when playback starts.
        if self.telnyx_voicemail_recording_id and self.voicemail_url:
            return '/connect/voicemail/{}'.format(self.id)
        return super()._get_voicemail_src(proxy_recordings)

    def _get_voicemail_download_url(self):
        if not self.voicemail_url or self.voicemail_url.startswith('/web/content?model=connect.call&'):
            # A retired link or a local copy must never use the new account.
            return False
        if not self.telnyx_voicemail_recording_id:
            return super()._get_voicemail_download_url()
        try:
            return self.env['connect.settings'].sudo()\
                ._telnyx_get_recording_download_url(
                    self.telnyx_voicemail_recording_id)
        except Exception as e:
            logger.warning(
                'Cannot refresh Telnyx voicemail link for call %s: %s',
                self.id, type(e).__name__)
            return self.voicemail_url if (self.voicemail_url or '').startswith('https://') else ''

    def _telnyx_accepts_conversation(self, conversation_id):
        self.ensure_one()
        if self.telnyx_ai_conversation_id:
            return self.telnyx_ai_conversation_id == conversation_id
        return not self.sudo().search([
            ('telnyx_ai_conversation_id', '=', conversation_id), ('id', '!=', self.id),
        ], limit=1)

    @api.model
    def _telnyx_assistant_by_sid(self, sid):
        # Archiving stops new calls. It does not change who handled earlier ones.
        assistants = self.env['connect.telnyx.ai_assistant'].sudo()
        return assistants.browse(assistants.with_context(active_test=False).search(
            [('sid', '=', sid)], order='active desc, id', limit=1).ids)

    @api.model
    def _telnyx_link_ai_conversation(self, payload):
        """Link the assistant initialization event to the TeXML call ledger."""
        self = self.sudo()
        assistant_sid = payload.get('assistant_id')
        if not isinstance(assistant_sid, str) or not assistant_sid:
            return self.browse()
        call_control_id = payload.get('call_control_id')
        conversation_id = (
            payload.get('telnyx_conversation_id')
            or payload.get('conversation_id')
        )
        assistant = self._telnyx_assistant_by_sid(assistant_sid)
        call = self._telnyx_call_for_sid(call_control_id)
        if call:
            if (not assistant or call._telnyx_ai_closed()
                    or (call.telnyx_ai_assistant and assistant != call.telnyx_ai_assistant)
                    or (call.telnyx_ai_fallback_company and (
                        not call.telnyx_ai_fallback_user or not call.telnyx_ai_assistant))
                    or (conversation_id and not call._telnyx_accepts_conversation(conversation_id))):
                return self.browse()
            call.write({
                'telnyx_ai_assistant': assistant.id,
                'telnyx_ai_conversation_id': conversation_id or call.telnyx_ai_conversation_id,
                'telnyx_ai_last_sync_at': fields.Datetime.now(),
            })
        return call

    @api.model
    def _telnyx_ai_messages(self, conversation_id, *, handoff=False):
        """Do not overwrite a conversation with a partial page or a changing result set."""
        settings = self.env['connect.settings']
        path = 'ai/conversations/{}/messages'.format(conversation_id)
        messages = []
        pages = count = None
        for number in range(1, 11):
            response = settings._telnyx_api_request(
                'GET', path, params={'page[number]': number, 'page[size]': 100}, timeout=8)
            if isinstance(response, dict) and response.get('errors'):
                return None
            rows = response.get('data') if isinstance(response, dict) else response
            if not isinstance(rows, list) or len(rows) > 100 or not all(isinstance(m, dict) for m in rows):
                return None
            meta = response.get('meta') if isinstance(response, dict) else None
            messages.extend(rows)
            if not meta and number == 1 and not handoff:
                break
            if not isinstance(meta, dict) or meta.get('page_number') != number:
                return None
            if number == 1:
                pages, count = meta.get('total_pages'), meta.get('total_results')
                if (type(pages) is not int or not 0 <= pages <= 10
                        or type(count) is not int or not 0 <= count <= 1000):
                    return None
            if pages != meta.get('total_pages') or count != meta.get('total_results'):
                return None
            if number >= pages:
                if len(messages) != count:
                    return None
                break
        return ordered_turns(messages, strict=handoff)

    @api.model
    def _telnyx_ai_transcript(self, messages, specialist_sid=None):
        lines = []
        for message in messages:
            if message.get('role') not in ('user', 'assistant') or message.get('tool_calls'):
                continue
            role = message['role'].upper()
            if (specialist_sid and role == 'ASSISTANT'
                    and message['metadata']['assistant_id'] == specialist_sid):
                role = 'SPECIALIST'
            text = speech_text(message)
            if text:
                lines.append('{}: {}'.format(role, text))
        return '\n'.join(lines)

    @api.model
    def _telnyx_ai_results(self, items):
        settings = self.env['connect.settings'].sudo()
        return split_insights(items, settings.get_param('telnyx_ai_summary_insight_id'),
                              settings.get_param('telnyx_intake_insight_id'))

    @api.model
    def _telnyx_find_ai_call(self, conversation):
        metadata = conversation.get('metadata') or {}
        conversation_id = conversation.get('id')
        if (not isinstance(metadata, dict) or not isinstance(conversation_id, str)
                or not IDENTIFIER.fullmatch(conversation_id)):
            return self.browse()
        call = self.sudo().search(
            [('telnyx_ai_conversation_id', '=', conversation_id)], limit=2)
        call_control_id = metadata.get('call_control_id')
        if call:
            if len(call) != 1 or (call_control_id and call_control_id not in call.channels.mapped('sid')):
                return self.browse()
            return call
        if isinstance(call_control_id, str) and call_control_id:
            channel = self.env['connect.channel'].sudo().search(
                [('sid', '=', call_control_id)], limit=1)
            if channel.call and not channel.call.telnyx_ai_conversation_id:
                return channel.call
        # A phone pair cannot distinguish repeated calls or providers.
        # Let the next poll retry after the call status webhook arrives.
        return self.browse()

    @api.model
    def _telnyx_sync_ai_conversation(self, conversation, summary=None, intake=None):
        settings = self.env['connect.settings']
        conversation_id = conversation.get('id')
        if not conversation_id:
            return False
        call = self._telnyx_find_ai_call(conversation)
        if not call:
            return False
        metadata = conversation.get('metadata') or {}
        agent = metadata.get('assistant_id')
        target = False
        if isinstance(agent, list):
            target = call._telnyx_handoff_target(conversation)
            if not target:
                return False
            assistant = call.telnyx_ai_assistant
        elif call.telnyx_ai_handoff or (agent is not None and not isinstance(agent, str)):
            return False
        elif call._telnyx_route_company() and call.telnyx_ai_assistant:
            assistant = call.telnyx_ai_assistant
            if agent and agent != assistant.sid:
                return False
        else:
            assistant = call.telnyx_ai_assistant
            if agent and agent != assistant.sid:
                # An unknown agent must not erase the assistant or its privacy mode.
                assistant = self._telnyx_assistant_by_sid(agent) or assistant
        # Internal sales conversations must not be copied into customer chatter.
        if assistant and assistant.sudo().receptionist_mode == 'employee':
            return False
        protected = call._redaction_scope() or (assistant and assistant._redaction())
        if protected:
            channel = call.channels.filtered(lambda row: row.sid == metadata.get('call_control_id'))[:1]
            return call._restricted_ai_result(assistant, conversation_id, channel, protected)
        messages = self._telnyx_ai_messages(conversation_id, handoff=bool(target))
        if messages is None or not call._telnyx_speakers_match(messages, assistant, target):
            return False
        if summary is None:
            try:
                insights_response = settings._telnyx_api_request(
                    'GET',
                    'ai/conversations/{}/conversations-insights'.format(conversation_id),
                )
            except ValidationError:
                logger.warning('Could not fetch Telnyx insights for conversation %s', conversation_id)
            else:
                insights = insights_response.get('data', insights_response)
                if isinstance(insights, list):
                    items = (item for batch in reversed(insights) if isinstance(batch, dict)
                             for item in (batch.get('conversation_insights') or []))
                    summary, extracted = self._telnyx_ai_results(items)
                    intake = intake or extracted
        transcript = self._telnyx_ai_transcript(messages, target and target.sid)
        channel = call.channels.filtered(
            lambda rec: rec.sid == metadata.get('call_control_id'))[:1]
        vals = {
            'sid': conversation_id,
            'call_sid': metadata.get('call_control_id') or '',
            'call': call.id,
            'channel': channel.id,
            'partner': call.partner.id,
            'caller_number': call.caller,
            'called_number': call.called,
            'source': 'telnyx-ai',
            'status': 'completed',
            'transcript': transcript,
            'summary': summary or '',
        }
        if call.telnyx_ai_fallback_user:
            vals['called_user'] = call.telnyx_ai_fallback_user.user.id
        recording = self.env['connect.recording'].sudo().search(
            [('sid', '=', conversation_id), ('source', '=', 'telnyx-ai')],
            limit=1,
        )
        if recording:
            if recording.call and recording.call != call:
                return False
            # Core propagates changed analysis to the call and its chatter.
            # Do not publish it again on subsequent polls or clear a summary
            # while the insight endpoint still has no result.
            # Html fields wrap plain text in a paragraph on conversion.
            stored_summary = recording._fields['summary'].convert_to_cache(
                summary, recording)
            if not summary or stored_summary == recording.summary:
                vals.pop('summary')
            if not transcript or transcript == recording.transcript:
                vals.pop('transcript')
            if 'summary' in vals or 'transcript' in vals:
                vals['transcription_error'] = False
                if 'summary' in vals:
                    vals['transcription_pending'] = False
                recording.with_context(skip_transcription=True).write(vals)
        else:
            recording = self.env['connect.recording'].sudo().with_context(
                skip_transcription=True
            ).create(vals)
        if (
            (call.telnyx_ai_ended_at or call.status in (*CALL_END_STATUSES, 'conversation_ended'))
            and not recording.summary
            and not recording.transcription_pending
            and not recording.transcription_error
            and recording._is_summarizable(recording.transcript)
            and recording._telnyx_analysis_mode() == 'legacy'
            and settings.sudo().get_param('transcript_calls')
            and settings.sudo().get_param('openai_api_key')
        ):
            recording.transcription_pending = True
        call_control_id = metadata.get('call_control_id') or channel.sid
        try:
            recording._telnyx_attach_ai_audio(call_control_id)
        except Exception as error:
            logger.warning('Cannot attach Telnyx AI audio to recording %s (%s)',
                           recording.id, type(error).__name__)
        call.write({
            'telnyx_ai_assistant': assistant.id,
            'telnyx_ai_conversation_id': conversation_id,
            'telnyx_ai_handoff': bool(target),
            'telnyx_ai_handoff_key': call._telnyx_handoff_key(target) if target else False,
            'telnyx_ai_last_sync_at': fields.Datetime.now(),
        })
        if intake and assistant.structured_intake and metadata.get('assistant_id') == assistant.sid:
            recording._apply_telnyx_intake(intake)
        return recording

    @api.model
    def _telnyx_apply_ai_insights(self, payload):
        data = payload.get('data') or payload
        event_payload = data.get('payload') or data
        conversation_id = (
            event_payload.get('conversation_id')
            or data.get('conversation_id')
            or payload.get('conversation_id')
        )
        call_control_id = event_payload.get('call_control_id')
        if not conversation_id and call_control_id:
            channel = self.env['connect.channel'].sudo().search(
                [('sid', '=', call_control_id)], limit=1)
            conversation_id = channel.call.telnyx_ai_conversation_id
        if not conversation_id:
            logger.warning(
                'Cannot match Telnyx AI insight event to a conversation '
                '(call_control_id=%s).', call_control_id or '',
            )
            return False
        insight_items = (
            event_payload.get('results')
            or event_payload.get('insights')
            or data.get('insights')
            or payload.get('insights')
            or []
        )
        summary, intake = self._telnyx_ai_results(insight_items)
        conversation_response = self.env[
            'connect.settings'
        ]._telnyx_api_request(
            'GET', 'ai/conversations/{}'.format(conversation_id)
        )
        conversation = conversation_response.get('data', conversation_response)
        if conversation.get('id') != conversation_id:
            return False
        if call_control_id:
            call = self._telnyx_find_ai_call(conversation)
            if not call or call_control_id not in call.channels.mapped('sid'):
                return False
        return self._telnyx_sync_ai_conversation(
            conversation, summary=summary or None, intake=intake)

    @api.model
    def telnyx_sync_ai_conversations_batch(self, limit=50):
        if not (self.env.su or self.env.user.has_group('connect.group_admin')):
            raise AccessError('Only Connect administrators can synchronize assistant conversations.')
        settings = self.env['connect.settings'].sudo()
        if not settings.get_param('telnyx_api_key') or settings._telnyx_binding_state() != 'ready':
            return False
        self.env['connect.telnyx.scheduled_call']._sync_due()
        # A failed conversation poll must not roll back scheduled events
        # already refreshed or canceled remotely in this cron transaction.
        try:
            response = settings._telnyx_api_request(
                'GET', 'ai/conversations', params={
                    'metadata->telnyx_conversation_channel': 'eq.phone_call',
                    'limit': limit,
                    'order': 'last_message_at.desc',
                })
        except ValidationError:
            logger.warning('Could not fetch Telnyx conversations')
            return False
        if isinstance(response, dict) and response.get('errors'):
            return False
        conversations = response.get('data') if isinstance(response, dict) else response
        if not isinstance(conversations, list):
            return False
        for conversation in conversations:
            if not isinstance(conversation, dict):
                continue
            try:
                with self.env.cr.savepoint():
                    recording = self._telnyx_sync_ai_conversation(conversation)
                if recording and recording.call.telnyx_ai_assistant.collect_quality:
                    with self.env.cr.savepoint():
                        recording.call._telnyx_read_quality(conversation)
            except Exception:
                logger.exception(
                    'Cannot sync Telnyx AI conversation %s',
                    conversation.get('id'),
                )
        return True
