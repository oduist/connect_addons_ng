from odoo.addons.connect import compat
from datetime import timedelta

from markupsafe import escape

from odoo import models, fields, release, api
from odoo.addons.connect.models.channel import CALL_END_STATUSES
from odoo.addons.connect.models.res_partner import format_number
from odoo.exceptions import AccessError, ValidationError

from ..api.history import utc

WITHHELD_CALLERS = ('private', 'restricted', 'unavailable', 'withheld')
# Twilio spells the label of a hidden caller on a phone keypad: ANONYMOUS,
# RESTRICTED, BLOCKED, UNKNOWN and UNAVAILABLE.
WITHHELD_NUMBERS = ('266696687', '7378742833', '2562533', '8656696', '86282452253')


def is_withheld_caller(number):
    """Tell a provider's label for a hidden number from a real caller."""
    label = (number or '').strip().lower().lstrip('+')
    return 'unknown' in label or 'anonymous' in label or label in WITHHELD_CALLERS + WITHHELD_NUMBERS


class Call(models.Model):
    _inherit = 'connect.call'

    elevenlabs_agent = fields.Many2one('connect.elevenlabs_agent', string='Agent', readonly=True)
    elevenlabs_conversations = fields.One2many('connect.elevenlabs_conversation', 'call', readonly=True)
    elevenlabs_native = fields.Boolean(readonly=True, copy=False)
    elevenlabs_summary = fields.Html(readonly=True)
    elevenlabs_transcript = fields.Text(compute='_get_elevenlabs_recording_data')
    elevenlabs_conversation_id = fields.Char(readonly=True, index=True, copy=False)
    elevenlabs_call_sid = fields.Char(readonly=True, index=True, copy=False)
    if release.version_info[0] >= 17.0:
        elevenlabs_recording_widget = fields.Html(compute='_get_elevenlabs_recording_data', sanitize=False, string='Agent Recording')
    else:
        elevenlabs_recording_widget = fields.Char(compute='_get_elevenlabs_recording_data', string='Agent Recording')


    def _get_recording_data(self):
        super(Call, self)._get_recording_data()
        silent = self.filtered(
            lambda rec: rec.recording.source == 'elevenlabs' and not rec.recording.recording_widget)
        if not silent:
            return
        # The agent transcript is stored as a recording without audio. It must
        # not hide the carrier's recording of the same call.
        carrier = self.env['connect.recording'].search([
            ('call', 'in', silent.ids), ('source', '!=', 'elevenlabs')])
        for rec in silent:
            recording = carrier.filtered(lambda row, call=rec: row.call == call and row.recording_widget)[:1]
            if recording:
                rec.recording = recording
                rec.recording_widget = recording.recording_widget

    @api.model
    def create_from_elevenlabs_inbound(self, data):
        if not self.env.su:
            raise AccessError('Post-call ingestion requires an authenticated webhook.')
        uid = data.get('conversation_id')
        if not uid:
            raise ValidationError('A conversation ID is required.')
        meta = data.get('metadata') or {}
        phone = meta.get('phone_call') or {}
        if meta.get('text_only') or not phone:
            return self.browse()
        external = phone.get('external_number') or ''
        internal = phone.get('agent_number') or ''
        outgoing = phone.get('direction') == 'outbound'
        caller, called = (internal, external) if outgoing else (external, internal)
        sid = phone.get('call_sid') or phone.get('call_id')
        agent = self.env['connect.elevenlabs_agent']._linked_agent(data.get('agent_id'))
        company = agent.company_id if agent else self.env.company
        analysis = data.get('analysis') or {}
        summary = analysis.get('transcript_summary')
        duration = int(meta.get('call_duration_secs') or 0)
        call = self.search([('elevenlabs_conversation_id', '=', uid)], limit=1)
        if not call:
            call = self._elevenlabs_existing_call(data, sid)
        if call and call.company_id and company and call.company_id != company:
            raise ValidationError('The call belongs to a different company.')
        # A caller can return to the agent within one carrier call. The call keeps the first conversation.
        repeated = bool(call.elevenlabs_conversation_id and call.elevenlabs_conversation_id != uid)
        if call and ((agent and call.elevenlabs_agent and call.elevenlabs_agent != agent) or
                     (repeated and call.elevenlabs_native)):
            raise ValidationError('The call belongs to another agent or conversation.')
        if call:
            external = call.called if call.direction == 'outgoing' else call.caller
        partner = call.partner if call else self.env['res.partner']
        if not partner and external:
            partner = self._elevenlabs_partner(external, company)
        # Task evaluation is independent of whether the phone leg connected.
        failure = data.get('failure_reason') or phone.get('call_result')
        if failure == 'no_answer':
            failure = 'no-answer'
        status = failure if failure in ('busy', 'no-answer', 'canceled', 'failed') else (
            'failed' if data.get('failure_reason') or data.get('status') == 'failed' else 'completed')
        values = {} if repeated else {'elevenlabs_conversation_id': uid}
        if summary and not repeated:
            values['elevenlabs_summary'] = escape(summary)
        if partner and not call.partner:
            values['partner'] = partner.id
        if agent and not call.elevenlabs_agent:
            values['elevenlabs_agent'] = agent.id
        # Bridges link a carrier call to its documents. Nothing else does it for a native one.
        match = not call or call.elevenlabs_native and not call.elevenlabs_conversation_id
        if not call:
            if meta.get('start_time_unix_secs'):
                values['started_at'] = utc(meta['start_time_unix_secs'])
            call = self.create(dict(
                values, caller=caller, called=called, direction='outgoing' if outgoing else 'incoming',
                status=status, duration=duration, elevenlabs_call_sid=sid, elevenlabs_native=True,
                routing_company_id=company.id,
            ))
            if meta.get('start_time_unix_secs'):
                # Keep the creation date aligned with started_at. Odoo strips this audit field
                # from create/write even under sudo once the registry is ready.
                # Only backdate the row we just inserted, never a carrier leg.
                call.flush(['create_date'])
                self.env.cr.execute(
                    'UPDATE connect_call SET create_date = %s WHERE id = %s',
                    (utc(meta['start_time_unix_secs']), call.id),
                )
                compat.invalidate_recordset(call, ['create_date'])
                call.modified(['create_date'])
        else:
            if call.elevenlabs_native:
                if duration:
                    values['duration'] = duration
                if status == 'completed' or call.status != 'completed':
                    values['status'] = status
                if sid and not call.elevenlabs_call_sid:
                    values['elevenlabs_call_sid'] = sid
            call.write(values)
        if match:
            call._match_call_records()
        transcript = self._elevenlabs_transcript_text(data.get('transcript'))
        if transcript or summary or data.get('full_audio') or data.get('has_audio'):
            recordings = self.env['connect.recording'].with_context(skip_transcription=True)
            record = recordings.search([('call', '=', call.id), ('sid', '=', uid)], limit=1)
            details = {'source': 'elevenlabs'}
            if transcript:
                details['elevenlabs_transcript'] = transcript
            if summary:
                details['elevenlabs_summary'] = summary
            if record:
                record.write(details)
            else:
                recordings.create(dict(
                    details, call=call.id, partner=partner.id, sid=uid, call_sid=sid or uid,
                    caller_number=call.caller, called_number=call.called, status='completed',
                    duration=duration, start_time=call.started_at, called_user=call.answered_user.id,
                ))
        return call

    @api.model
    def _elevenlabs_tool_call(self, data):
        if not self.env.su or not isinstance(data, dict):
            return self.browse()
        key = str(data.get('call_id', ''))
        sid = data.get('channel_sid')
        if not (key.isascii() and key.isdigit() and len(key) <= 10 and 0 < int(key) <= 2147483647
                and isinstance(sid, str) and sid and len(sid) < 512):
            return self.browse()
        call = self.browse(int(key)).exists()
        if (not call or not call.elevenlabs_agent.agent_uid or call.elevenlabs_agent._history_disabled() or
                call.create_date < fields.Datetime.now() - timedelta(hours=24)):
            return self.browse()
        # Events update the oldest row when a SID was logged twice.
        leg = call.channels.filtered(lambda channel: channel.sid == sid).sorted('id')[:1]
        if not leg and not (call.elevenlabs_native and call.elevenlabs_call_sid == sid):
            return self.browse()
        # The caller's own leg decides. A colleague's leg can end first, and the caller can
        # come back to the agent after an earlier conversation.
        if (leg.status or call.status) in (*CALL_END_STATUSES, 'cancelled') or (
                not leg.status and call.elevenlabs_conversation_id):
            return self.browse()
        company = call.elevenlabs_agent.company_id
        if ((call.company_id and call.company_id != company) or
                (call.partner.company_id and call.partner.company_id != company)):
            return self.browse()
        return call

    @api.model
    def _elevenlabs_partner(self, number, company):
        # Ambiguous numbers must never disclose another customer's context.
        contacts = self.env['res.partner'].sudo()
        if not number or not company or is_withheld_caller(number):
            return contacts
        # Odoo refuses to search for fewer than three characters.
        if len(number.strip()) < 3:
            return contacts
        scope = [('company_id', 'in', [False, company.id])]
        matches = contacts.search(scope + [('phone_mobile_search', '=', number)], limit=2)
        # Contacts stored in a national format only match the normalized number.
        normalized = format_number(contacts, number, company.country_id.code)
        if normalized and normalized != number:
            matches |= contacts.search(scope + [('phone_mobile_search', '=', normalized)], limit=2)
        if normalized and 'phone_sanitized' in contacts._fields:
            matches |= contacts.search(scope + [('phone_sanitized', '=', normalized)], limit=2)
        return matches if len(matches) == 1 else contacts

    @api.model
    def _elevenlabs_existing_call(self, data, call_sid=''):
        init = data.get('conversation_initiation_client_data') or {}
        dynamic = init.get('dynamic_variables') or {}
        uid = data.get('agent_id')
        if uid and call_sid:
            native = self.search([('elevenlabs_native', '=', True), ('elevenlabs_call_sid', '=', call_sid),
                                  ('elevenlabs_agent.agent_uid', '=', uid)], limit=1)
            if native:
                return native
        for sid in [call_sid, dynamic.get('sip_connect_channel_sid')]:
            if isinstance(sid, str) and sid:
                channel = self.env['connect.channel'].search([('sid', '=', sid)], limit=1)
                if channel.call and (not uid or channel.call.elevenlabs_agent.agent_uid == uid):
                    return channel.call
        for key in ('sip_connect_call_ref', 'call_id'):
            try:
                call = self.browse(int(dynamic.get(key))).exists()
            except (TypeError, ValueError):
                continue
            # A bare dynamic variable is not proof of call ownership. An
            # authenticated event must match the leg routed to this agent.
            if call and (not uid or (call.elevenlabs_agent.agent_uid == uid and
                                    dynamic.get('sip_connect_channel_sid') in call.channels.mapped('sid'))):
                return call
        return self.browse()

    @staticmethod
    def _elevenlabs_transcript_text(turns):
        """Flatten an EL post-call `transcript` list into `role: message` lines."""
        if not turns:
            return ''
        lines = []
        for turn in turns:
            if not isinstance(turn, dict):
                continue
            message = str(turn.get('message') or '').strip()
            if not message:
                continue
            lines.append('{}: {}'.format(turn.get('role') or 'agent', message))
        return '\n'.join(lines)

    def _get_elevenlabs_recording_data(self):
        # Make one query to get all records.
        recordings = self.env['connect.recording'].search([('call', 'in', [k.id for k in self])])
        for rec in self:
            recording = recordings.filtered(lambda x, uid=rec.id: x.call.id == uid and x.elevenlabs_transcript)
            if recording:
                # The call shows the summary of its first conversation. Show the matching transcript.
                recording = recording.filtered(
                    lambda x, uid=rec.elevenlabs_conversation_id: uid and x.sid == uid) or recording
                rec.elevenlabs_transcript = recording[0].elevenlabs_transcript
                rec.elevenlabs_recording_widget = recording[0].elevenlabs_recording_widget
            else:
                rec.elevenlabs_transcript = ''
                rec.elevenlabs_recording_widget = ''
