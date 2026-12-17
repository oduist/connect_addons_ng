# -*- coding: utf-8 -*-
import json
import logging
from datetime import timedelta

from odoo import fields, models, api
from odoo.exceptions import AccessError, ValidationError

from odoo.addons.connect.models.settings import debug
from odoo.addons.connect.models.call import CALL_END_STATUSES

from .texml_response import VoiceResponse
from .utils import DIAL_OUTCOMES, format_telnyx_debug_payload

logger = logging.getLogger(__name__)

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

    @api.depends('telnyx_mailbox_id.company_id', 'telnyx_flow_version.company_id', 'telnyx_ai_fallback_company')
    def _compute_call_company(self):
        super()._compute_call_company()
        for call in self:
            scope = (call.telnyx_mailbox_id.company_id or call.telnyx_flow_version.company_id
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
                 'channels.sid', 'channels.telnyx_forward_status', 'telnyx_route_reason',
                 'telnyx_attempt_ids.outcome')
    def _compute_telnyx_result(self):
        for call in self:
            # Older TeXML calls can predate the adapter flag and price collection.
            transfers = call.channels.filtered('telnyx_forward_status').sorted('id')
            if not (call.telnyx_logged or call.telnyx_call_sid or transfers
                    or call.telnyx_ai_conversation_id or call.telnyx_voicemail_recording_id
                    or call.telnyx_mailbox_received or call.telnyx_route_reason or call.telnyx_attempt_ids
                    or any((sid or '').startswith('v3:') for sid in call.channels.mapped('sid'))):
                result = False
            elif call.status not in CALL_END_STATUSES:
                result = 'active'
            elif transfers and transfers[-1].telnyx_forward_status in ('answered', 'returned'):
                result = ('transferred' if transfers[-1].telnyx_forward_status == 'answered'
                          else 'returned')
            elif call.answered_user:
                result = 'answered'
            elif call.telnyx_voicemail_recording_id or call.telnyx_mailbox_received:
                result = 'voicemail'
            elif call.telnyx_ai_conversation_id:
                result = 'assistant'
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
    telnyx_group_steps = fields.Json(copy=False, readonly=True, groups='connect.group_admin')
    telnyx_salesperson = fields.Many2one('connect.user', readonly=True, copy=False)
    telnyx_salesperson_flow = fields.Many2one(
        'connect.telnyx.callflow', readonly=True, copy=False,
    )
    telnyx_ai_fallback_user = fields.Many2one('connect.user', readonly=True, copy=False)
    telnyx_ai_fallback_company = fields.Many2one('res.company', readonly=True, copy=False)

    @api.model
    def _telnyx_call_for_sid(self, sid):
        if not sid:
            return self.browse()
        return self.env['connect.channel'].sudo().search([('sid', '=', sid)], limit=1).call

    def _telnyx_dial_ended(self, parent_sid):
        # The aggregate status can be "canceled" because of a single child.
        return bool(self and (self.answered_user or self.channels.filtered(
            lambda leg: (leg.sid == parent_sid and leg.status in ('completed', 'canceled'))
            or (leg.parent_channel and leg.status == 'completed'))))

    def _get_registration_records(self):
        self.ensure_one()
        if not self.telnyx_ai_fallback_company:
            return super()._get_registration_records()
        # A shared contact's chatter does not enforce the call's company rule.
        return self.partner.filtered(lambda rec: rec.company_id == self.telnyx_ai_fallback_company)

    @api.model
    def telnyx_on_call_action(self, params):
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
        string='Telnyx Call Price', readonly=True, digits=(10, 3), aggregator=False
    )
    telnyx_price_unit = fields.Char(
        string='Telnyx Price Unit', readonly=True,
        help='The currency unit for call price (e.g., USD)'
    )
    telnyx_is_price_fetched = fields.Boolean(
        string='Telnyx Price Fetched', default=False, readonly=True,
        help='Indicates if call price has been fetched from Telnyx detail records'
    )
    telnyx_voicemail_recording_id = fields.Char(
        string='Telnyx Voicemail Recording ID', readonly=True, copy=False,
        help='Telnyx recording resource of the voicemail. Its download links '
             'expire after 10 minutes, so playback requests a fresh one.',
    )

    @api.model
    def _on_telnyx_call_status(self, params):
        """Telnyx TeXML webhook adapter: map params, delegate to core."""
        self = self.sudo()
        # Channel processing via Telnyx adapter → core
        channel = self.env['connect.channel']._on_telnyx_call_status(params)
        if not channel:
            logger.error('No channel returned from _on_telnyx_call_status!')
            return False

        # Extract Telnyx-specific error data
        error_data = None
        if params.get('ErrorCode'):
            error_data = {
                'error_code': params.get('ErrorCode'),
                'error_message': params.get('ErrorMessage'),
            }
        else:
            error_data = self._telnyx_ai_conversation_error(params)

        # Core call processing
        call_id = self.process_call_event(channel, error_data)
        if channel.call and not channel.call.telnyx_logged:
            channel.call.telnyx_logged = True

        if channel.call and channel.call.telnyx_queue_id:
            channel.call._queue_channel_update(channel)

        conversation_id = params.get('ConversationId')
        if channel.call and conversation_id:
            channel.call.write({
                'telnyx_ai_conversation_id': conversation_id,
                'telnyx_ai_last_sync_at': fields.Datetime.now(),
            })

        # Desktop notification for incoming SIP calls
        if (channel.call
                and channel.call.direction == 'incoming'
                and params.get('CallStatus') == 'initiated'
                and params.get('To', '').startswith('sip:') and channel.called_user
                and not channel.call.channels.filtered(
                    lambda ch: ch.id < channel.id and ch.called_user == channel.called_user
                    and ch.status not in CALL_END_STATUSES)):
            channel.telnyx_connect_notify()

        # Cost fetching on call end
        if params.get('CallStatus') in CALL_END_STATUSES:
            if channel.call and channel.call.telnyx_consult_source and not channel.parent_channel:
                channel._consultation_finished()
            if self.env['connect.settings'].sudo().get_param(
                'telnyx_fetch_call_prices'
            ):
                self.save_telnyx_call_price(channel.call, params)

        # Error notification to caller
        if error_data and channel.call:
            user = channel.caller_user or channel.call.caller_user
            if channel.call.direction == 'outgoing' and user:
                self.env['connect.settings'].connect_notify(
                    notify_uid=user.id,
                    title="Call Error",
                    message=error_data.get('error_message') or '',
                    warning=True,
                )

        return call_id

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
    def on_telnyx_vm_recording_status(self, params):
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
            if channel.call.telnyx_mailbox_id:
                channel.call._handle_mailbox_callback(params)
                return True
            channel.call.write(
                {
                    'voicemail_url': params.get('RecordingUrl'),
                    'voicemail_duration': int(
                        params.get('RecordingDuration')
                    ),
                    'telnyx_voicemail_recording_id': params.get(
                        'RecordingSid'),
                }
            )
        return True

    def _get_voicemail_src(self, proxy_recordings):
        # The stored RecordingUrl expires after 10 minutes. Always point the
        # player at the proxy route, which requests a fresh link on playback;
        # no Telnyx API call happens while the call is rendered.
        if self.telnyx_voicemail_recording_id and self.voicemail_url:
            return '/connect/voicemail/{}'.format(self.id)
        return super()._get_voicemail_src(proxy_recordings)

    def _get_voicemail_download_url(self):
        if not self.telnyx_voicemail_recording_id:
            return super()._get_voicemail_download_url()
        try:
            return self.env['connect.settings'].sudo()\
                ._telnyx_get_recording_download_url(
                    self.telnyx_voicemail_recording_id)
        except Exception as e:
            logger.warning(
                'Cannot refresh Telnyx voicemail link for call %s: %s',
                self.id, e)
            return super()._get_voicemail_download_url()

    def save_telnyx_call_price(self, call, params):
        """Mark call as needing cost fetch (processed by the cron job)."""
        try:
            call_sid = params.get('CallSid')
            if not call_sid:
                debug(
                    self,
                    'No CallSid in webhook params, cannot store for price fetching',
                )
                return
            call.write(
                {
                    'telnyx_call_sid': call_sid,
                    'telnyx_is_price_fetched': False,
                }
            )
            debug(
                self,
                'Marked call {} (CallSid: {}) for price fetching by cron job'.format(
                    call.id, call_sid
                ),
            )
        except Exception as e:
            logger.error('Error in save_telnyx_call_price: %s', e)

    def _fetch_telnyx_call_price(self, call, call_sid):
        """Fetch call cost from Telnyx detail records (best effort,
        ADR-032). TeXML status callbacks carry no cost data."""
        try:
            client = self.env['connect.settings'].get_telnyx_client()
            records = client.detail_records.list(
                filter={
                    'record_type': 'voice',
                    'leg_id': call_sid,
                },
                page_size=1,
            )
            for record in records:
                cost = getattr(record, 'cost', None)
                currency = getattr(record, 'currency', None) or 'USD'
                if cost in (None, ''):
                    continue
                try:
                    price_value = round(abs(float(cost)), 3)
                except ValueError as e:
                    logger.error(
                        'Error converting call cost %s to float: %s', cost, e)
                    return False
                call.write(
                    {
                        'telnyx_price': price_value,
                        'telnyx_price_unit': currency,
                    }
                )
                debug(
                    self,
                    'Saved call cost: {:.3f} {} for call {}'.format(
                        price_value, currency, call.id
                    ),
                )
                return True
            debug(
                self,
                'Call cost not yet available for {}, will be available later'.format(
                    call_sid
                ),
            )
        except Exception as e:
            logger.error(
                'Error fetching call cost from detail records for %s: %s',
                call_sid, e
            )
        return False

    @api.model
    def telnyx_fetch_call_prices_batch(self):
        """Cron job method to fetch costs for calls that don't have them yet"""
        if not self.env['connect.settings'].sudo().get_param(
            'telnyx_fetch_call_prices'
        ):
            debug(self, 'Telnyx call price fetching is disabled in settings')
            return
        calls_to_fetch = self.search(
            [
                ('telnyx_is_price_fetched', '=', False),
                ('telnyx_call_sid', '!=', False),
                ('status', 'in', CALL_END_STATUSES),
                (
                    'create_date',
                    '>=',
                    fields.Datetime.now() - timedelta(days=30),
                ),
            ]
        )
        debug(
            self,
            'Found {} calls needing cost fetch'.format(len(calls_to_fetch)),
        )
        for call in calls_to_fetch:
            try:
                success = self._fetch_telnyx_call_price(call, call.telnyx_call_sid)
                if success:
                    call.write({'telnyx_is_price_fetched': True})
            except Exception as e:
                logger.error(
                    'Error fetching cost for call %s: %s', call.id, e
                )
        debug(self, 'Batch cost fetch completed')

    @api.model
    def telnyx_link_ai_conversation(self, payload):
        """Link the assistant initialization event to the TeXML call ledger."""
        self = self.sudo()
        assistant_sid = payload.get('assistant_id')
        call_control_id = payload.get('call_control_id')
        conversation_id = (
            payload.get('telnyx_conversation_id')
            or payload.get('conversation_id')
        )
        assistant = self.env['connect.telnyx.ai_assistant'].search(
            [('sid', '=', assistant_sid)], limit=1)
        call = self._telnyx_call_for_sid(call_control_id)
        if call:
            if call.telnyx_ai_fallback_company and assistant != call.telnyx_ai_assistant:
                return self.browse()
            call.write({
                'telnyx_ai_assistant': assistant.id,
                'telnyx_ai_conversation_id': conversation_id or False,
                'telnyx_ai_last_sync_at': fields.Datetime.now(),
            })
        return call

    @api.model
    def _telnyx_ai_transcript(self, messages):
        lines = []
        for message in messages:
            role = (message.get('role') or 'unknown').upper()
            text = message.get('text') or message.get('content') or ''
            if isinstance(text, list):
                text = ' '.join(
                    item.get('text', '') if isinstance(item, dict) else str(item)
                    for item in text
                )
            if text:
                lines.append('{}: {}'.format(role, text))
        return '\n'.join(lines)

    @api.model
    def _telnyx_ai_summary(self, insights):
        for batch in reversed(insights or []):
            for insight in batch.get('conversation_insights') or []:
                result = insight.get('result')
                if result:
                    return result if isinstance(result, str) else json.dumps(
                        result, ensure_ascii=False)
        return ''

    @api.model
    def _telnyx_find_ai_call(self, conversation):
        metadata = conversation.get('metadata') or {}
        conversation_id = conversation.get('id')
        call = self.sudo().search(
            [('telnyx_ai_conversation_id', '=', conversation_id)], limit=1)
        if call:
            return call
        call_control_id = metadata.get('call_control_id')
        if call_control_id:
            channel = self.env['connect.channel'].sudo().search(
                [('sid', '=', call_control_id)], limit=1)
            if channel.call and not channel.call.telnyx_ai_conversation_id:
                return channel.call
        # A phone pair cannot distinguish repeated calls or providers.
        # Let the next poll retry after the call status webhook arrives.
        return self.browse()

    @api.model
    def _telnyx_sync_ai_conversation(self, conversation, summary=None):
        settings = self.env['connect.settings']
        conversation_id = conversation.get('id')
        if not conversation_id:
            return False
        call = self._telnyx_find_ai_call(conversation)
        if not call:
            return False
        metadata = conversation.get('metadata') or {}
        assistant = self.env['connect.telnyx.ai_assistant'].sudo().search(
            [('sid', '=', metadata.get('assistant_id'))], limit=1)
        if call.telnyx_ai_fallback_company:
            if assistant and assistant != call.telnyx_ai_assistant:
                return False
            assistant = call.telnyx_ai_assistant
        messages_response = settings._telnyx_api_request(
            'GET', 'ai/conversations/{}/messages'.format(conversation_id)
        )
        messages = messages_response.get('data', messages_response)
        if not isinstance(messages, list):
            messages = []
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
                summary = self._telnyx_ai_summary(insights if isinstance(insights, list) else [])
        transcript = self._telnyx_ai_transcript(messages)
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
            call.status in (*CALL_END_STATUSES, 'conversation_ended')
            and not recording.summary
            and not recording.transcription_pending
            and not recording.transcription_error
            and recording._is_summarizable(recording.transcript)
            and settings.sudo().get_param('transcript_calls')
            and settings.sudo().get_param('openai_api_key')
        ):
            recording.transcription_pending = True
        call_control_id = metadata.get('call_control_id') or channel.sid
        try:
            recording.telnyx_attach_ai_audio(call_control_id)
        except Exception:
            logger.exception(
                'Cannot attach Telnyx AI audio for conversation %s',
                conversation_id,
            )
        call.write({
            'telnyx_ai_assistant': assistant.id,
            'telnyx_ai_conversation_id': conversation_id,
            'telnyx_ai_last_sync_at': fields.Datetime.now(),
        })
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
        summary = ''
        for item in insight_items:
            if item.get('result'):
                result = item['result']
                summary = result if isinstance(result, str) else json.dumps(
                    result, ensure_ascii=False)
                break
        conversation_response = self.env[
            'connect.settings'
        ]._telnyx_api_request(
            'GET', 'ai/conversations/{}'.format(conversation_id)
        )
        conversation = conversation_response.get('data', conversation_response)
        return self._telnyx_sync_ai_conversation(
            conversation, summary=summary or None)

    @api.model
    def telnyx_sync_ai_conversations_batch(self, limit=50):
        settings = self.env['connect.settings'].sudo()
        if not settings.get_param('telnyx_api_key'):
            return False
        response = settings._telnyx_api_request(
            'GET', 'ai/conversations', params={
                'metadata->telnyx_conversation_channel': 'eq.phone_call',
                'limit': limit,
                'order': 'last_message_at.desc',
            })
        conversations = response.get('data', response)
        if not isinstance(conversations, list):
            return False
        for conversation in conversations:
            try:
                self._telnyx_sync_ai_conversation(conversation)
            except Exception:
                logger.exception(
                    'Cannot sync Telnyx AI conversation %s',
                    conversation.get('id'),
                )
        return True
