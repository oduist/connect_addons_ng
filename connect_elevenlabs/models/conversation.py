from odoo.addons.connect import compat
import base64
import binascii
import json
from datetime import timedelta, timezone

from odoo import Command, api, fields, models, release
from odoo.exceptions import AccessError, ValidationError

from ..api.changes import redact
from ..api.client import MAX_BYTES
from ..api.history import history_payload, utc
from .settings import ADMIN, notice


def display(value):
    return json.dumps(redact(value), ensure_ascii=False, indent=2)


class Conversation(models.Model):
    _name = 'connect.elevenlabs_conversation'
    _description = 'ElevenLabs conversation'
    _rec_name = 'uid'
    _order = 'started_at desc, id desc'

    uid = fields.Char('Conversation ID', required=True, index=True, copy=False, readonly=True)
    agent = fields.Many2one('connect.elevenlabs_agent', index=True, readonly=True, ondelete='set null')
    company_id = fields.Many2one('res.company', required=True, index=True, readonly=True, ondelete='restrict')
    call = fields.Many2one('connect.call', index=True, readonly=True, ondelete='set null')
    message = fields.Many2one('connect.message', index=True, ondelete='set null')
    partner = fields.Many2one('res.partner', index=True, readonly=True, ondelete='set null')
    recording = fields.Many2one('connect.recording', readonly=True, ondelete='set null')
    channel = fields.Selection([
        ('phone', 'Phone'), ('chat', 'Text chat'), ('voice', 'Voice'), ('whatsapp', 'WhatsApp'), ('sms', 'SMS'),
    ], readonly=True)
    direction = fields.Char(readonly=True)
    status = fields.Char(readonly=True)
    result = fields.Char('Agent result', readonly=True)
    outcome = fields.Char('Call result', readonly=True)
    failure = fields.Char(readonly=True)
    started_at = fields.Datetime(default=fields.Datetime.now, index=True, readonly=True)
    duration = fields.Integer('Seconds', readonly=True)
    cost = fields.Integer('Credits', readonly=True)
    language = fields.Char(readonly=True)
    branch_uid = fields.Char(readonly=True, groups=ADMIN)
    version_uid = fields.Char(readonly=True, groups=ADMIN)
    campaign_uid = fields.Char(readonly=True, index=True, groups=ADMIN)
    campaign_lead_uid = fields.Char(readonly=True, groups=ADMIN)
    summary = fields.Text(readonly=True)
    transcript = fields.Text(readonly=True)
    turns = fields.Text('Timed turns', readonly=True)
    evaluation = fields.Text(readonly=True)
    collected = fields.Text('Collected data', readonly=True)
    tool_activity = fields.Text(groups=ADMIN, readonly=True)
    usage = fields.Text(groups=ADMIN, readonly=True)
    file_metadata = compat.Json(groups=ADMIN, readonly=True)
    attachment_ids = fields.Many2many('ir.attachment', string='Conversation files', readonly=True, copy=False)
    audio = fields.Binary(attachment=True, readonly=True, copy=False)
    audio_name = fields.Char(default='conversation.mp3', readonly=True)
    has_audio = fields.Boolean('Audio available', readonly=True)
    tag_ids_text = fields.Char('Tag IDs')
    feedback = fields.Selection([('like', 'Like'), ('dislike', 'Dislike')])
    rating = fields.Integer(readonly=True)
    expires_at = fields.Datetime(index=True, readonly=True)
    purged = fields.Boolean(readonly=True)

    if release.version_info[0] >= 19:
        _uid_unique = models.Constraint('UNIQUE(uid)', 'Duplicate conversation.')
    else:
        _sql_constraints = [('uid_unique', 'UNIQUE(uid)', 'Duplicate conversation.')]

    @api.model_create_multi
    def create(self, vals_list):
        days = self.env['connect.settings'].sudo().get_param('elevenlabs_retention_days')
        if days:
            for vals in vals_list:
                start = fields.Datetime.to_datetime(vals.get('started_at')) or fields.Datetime.now()
                vals.setdefault('expires_at', start + timedelta(days=days))
        return super().create(vals_list)

    def unlink(self):
        compat.check_access(self, 'unlink')
        self.sudo()._purge()
        return super().unlink()

    @api.model
    def _download_audio(self, uid):
        data = self.env['connect.settings']._elevenlabs_api().request(
            'get_conversation_audio_route', {'conversation_id': uid}, binary=True)
        return base64.b64encode(data).decode('ascii')

    @api.model
    def _phone_metadata(self, data, kind):
        meta = dict(data.get('metadata') or {})
        if kind == 'call_initiation_failure' and not meta.get('phone_call'):
            body = meta.get('body') or {}
            meta['phone_call'] = {
                'direction': 'outbound', 'agent_number': body.get('from_number') or body.get('From'),
                'external_number': body.get('to_number') or body.get('To'),
                'call_sid': body.get('call_sid') or body.get('CallSid'),
            }
        return meta

    @api.model
    def _ingest(self, agent, data, kind='post_call_transcription'):
        if not self.env.su:
            raise AccessError('Authenticated processing required.')
        if not agent or agent._history_disabled() or data.get('agent_id') != agent.agent_uid:
            raise ValidationError('The conversation does not belong to an eligible agent.')
        uid = data['conversation_id']
        rec = self.search([('uid', '=', uid)], limit=1)
        if rec and (rec.agent != agent or rec.company_id != agent.company_id):
            raise ValidationError('The conversation is bound to another agent or company.')
        if rec.purged:
            return rec
        settings = self.env['connect.settings']
        data = history_payload(data, audio=settings.get_param('elevenlabs_store_audio'))
        meta = self._phone_metadata(data, kind)
        phone = meta.get('phone_call') or {}
        analysis = data.get('analysis') or {}
        deletion = meta.get('deletion_settings') or {}
        vals = {}
        if meta.get('start_time_unix_secs'):
            vals['started_at'] = utc(meta['start_time_unix_secs'])
        start = vals.get('started_at') or rec.started_at or fields.Datetime.now()
        days = settings.get_param('elevenlabs_retention_days')
        expiry = [start + timedelta(days=days)] if days else []
        if deletion.get('deletion_time_unix_secs'):
            expiry.append(utc(deletion['deletion_time_unix_secs']))
        if rec.expires_at:
            expiry.append(rec.expires_at)
        if expiry:
            vals['expires_at'] = min(expiry)
        if not rec:
            rec = self.create(dict(vals, uid=uid, agent=agent.id, company_id=agent.company_id.id))
        if (expiry and min(expiry) <= fields.Datetime.now()) or deletion.get('deleted_transcript_at_time_unix_secs'):
            rec._purge()
            return rec
        if data.get('status') and (rec.status != 'done' or data['status'] == 'done'):
            vals['status'] = data['status']
        if kind == 'call_initiation_failure' and rec.status != 'done':
            vals.update(status='failed', failure=data.get('failure_reason') or 'unknown')
        if kind == 'answering_machine_detection':
            vals['outcome'] = data.get('result') or data.get('detection_result') or 'answering machine'
        if meta.get('text_only') or meta.get('whatsapp') or meta.get('sms'):
            vals['channel'] = 'sms' if meta.get('sms') else 'whatsapp' if meta.get('whatsapp') else 'chat'
        elif phone:
            vals['channel'] = 'phone'
        elif not rec.channel and kind != 'post_call_audio':
            vals['channel'] = 'voice'
        if phone.get('direction'):
            vals['direction'] = phone['direction']
        if phone.get('call_result'):
            vals['outcome'] = phone['call_result']
        for field, value in {
            'branch_uid': data.get('branch_id'), 'version_uid': data.get('version_id'),
            'duration': meta.get('call_duration_secs'), 'cost': meta.get('cost'),
            'language': meta.get('main_language'), 'result': analysis.get('call_successful'),
            'rating': (meta.get('feedback') or {}).get('rating'),
        }.items():
            if value is not None:
                vals[field] = value
        campaign = meta.get('campaign') or (meta.get('batch_call') or {}).get('campaign') or {}
        if campaign:
            vals.update(campaign_uid=campaign.get('campaign_id'), campaign_lead_uid=campaign.get('campaign_lead_id'))
        if meta.get('charging') or meta.get('cost_fiat'):
            vals['usage'] = display({k: meta[k] for k in ('charging', 'cost_fiat', 'rag_usage') if k in meta})
        if 'tag_ids' in data:
            vals['tag_ids_text'] = ', '.join(data['tag_ids'] or [])
        if analysis.get('transcript_summary'):
            vals['summary'] = analysis['transcript_summary']
        for field, key in [('evaluation', 'evaluation_criteria_results'), ('collected', 'data_collection_results')]:
            value = analysis.get(key + '_list') or analysis.get(key)
            if value:
                vals[field] = display(value)
        if data.get('transcript'):
            turns, tools, files = [], [], {}
            for turn in data['transcript']:
                if not isinstance(turn, dict):
                    continue
                turns.append({k: turn[k] for k in ('role', 'time_in_call_secs', 'message', 'interrupted') if k in turn})
                if turn.get('tool_calls') or turn.get('tool_results'):
                    tools.append({k: turn.get(k) for k in ('time_in_call_secs', 'tool_calls', 'tool_results')})
                for item in (turn.get('file_inputs') or []) + [turn.get('file_input')]:
                    if item and item.get('file_id'):
                        files[item['file_id']] = item.get('original_filename') or item['file_id']
            vals.update(transcript=self.env['connect.call']._elevenlabs_transcript_text(turns),
                        turns=display(turns), tool_activity=display(tools) if tools else False, file_metadata=files)
        if deletion.get('deleted_audio_at_time_unix_secs'):
            vals.update(audio=False, has_audio=False)
        elif data.get('has_audio') or data.get('full_audio') or data.get('audio_url'):
            vals['has_audio'] = True
            if settings.get_param('elevenlabs_store_audio'):
                encoded = data.get('full_audio')
                if not encoded and kind == 'history' and not rec.audio:
                    encoded = self._download_audio(uid)
                if encoded:
                    try:
                        raw = base64.b64decode(encoded, validate=True)
                    except (ValueError, TypeError, binascii.Error):
                        raise ValidationError('Invalid conversation audio.') from None
                    if not raw or len(raw) > MAX_BYTES:
                        raise ValidationError('Audio must be between 1 byte and 32 MiB.')
                    vals['audio'] = encoded
        # A recovered conversation can still be live. Completing its call now
        # would close the ledger entry and reject the agent's remaining tool calls.
        # Voicemail detection is reported during the call, without a status.
        live = data.get('status') in ('initiated', 'in-progress') or (
            kind == 'answering_machine_detection' and not data.get('status'))
        if phone and not live and not meta.get('text_only') and not meta.get('sms') and (
                kind != 'call_initiation_failure' or rec.status != 'done'):
            call = self.env['connect.call'].create_from_elevenlabs_inbound(
                dict(data, metadata=meta, has_audio=bool(rec.has_audio or vals.get('has_audio'))))
            if call:
                recording = self.env['connect.recording'].search([
                    ('call', '=', call.id), ('sid', '=', uid)], limit=1)
                # A campaign knows its recipient even when the number matches several contacts.
                vals.update(call=call.id, partner=(call.partner or rec.partner).id, recording=recording.id)
        rec.write(vals)
        return rec

    def _require_active(self):
        self.ensure_one()
        self.env['connect.settings']._check_elevenlabs_admin()
        compat.check_access(self, 'write')
        if self.purged or not self.agent or self.agent._history_disabled():
            raise ValidationError('Conversation history is unavailable for this agent.')
        return self.env['connect.settings']._elevenlabs_api()

    def action_refresh(self):
        data = self._require_active().request('get_conversation_history_route', {'conversation_id': self.uid})
        if data.get('conversation_id') != self.uid:
            raise ValidationError('Unexpected conversation ID.')
        self.sudo()._ingest(self.agent.sudo(), data, 'history')
        return notice('Conversation refreshed.')

    def action_fetch_files(self):
        client = self._require_active()
        present = set(self.attachment_ids.mapped('description'))
        for uid, filename in (self.file_metadata or {}).items():
            if uid in present:
                continue
            content = client.request('get_conversation_file_route',
                                     {'conversation_id': self.uid, 'file_id': uid}, binary=True)
            attachment = self.env['ir.attachment'].create({
                'name': filename, 'description': uid, 'res_model': self._name, 'res_id': self.id,
                'public': False, 'datas': base64.b64encode(content), 'mimetype': 'application/octet-stream',
            })
            self.attachment_ids = [Command.link(attachment.id)]
        return notice('Private files updated.')

    def action_assign_tags(self):
        client = self._require_active()
        tags = [uid.strip() for uid in (self.tag_ids_text or '').split(',') if uid.strip()]
        if not tags:
            raise ValidationError('Enter one or more tag IDs.')
        client.request('assign_conversation_tags_route', {'conversation_id': self.uid}, body={'tag_ids': tags})
        return notice('Tags assigned.')

    def action_feedback(self):
        self._require_active().request('post_conversation_feedback_route', {'conversation_id': self.uid},
                                       body={'feedback': self.feedback or None})
        return notice('Feedback sent.')

    def _purge(self):
        for rec in self:
            rec.attachment_ids.filtered(lambda att, uid=rec.id: att.res_model == self._name and att.res_id == uid).unlink()
            if rec.recording and rec.recording.sid == rec.uid:
                rec.recording.write({'elevenlabs_transcript': False, 'elevenlabs_summary': False,
                                     'elevenlabs_media_file': False})
            if rec.call and rec.call.elevenlabs_conversation_id == rec.uid:
                rec.call.elevenlabs_summary = False
            rec.write({**dict.fromkeys([
                'audio', 'has_audio', 'summary', 'transcript', 'turns', 'tool_activity', 'evaluation', 'collected',
                'usage', 'file_metadata', 'feedback', 'tag_ids_text', 'partner', 'campaign_lead_uid',
            ], False), 'purged': True})
            self.env['connect.elevenlabs_event'].search([('conversation_uid', '=', rec.uid)]).write({
                'payload': False, 'state': 'ignored'})

    def action_purge(self):
        self.env['connect.settings']._check_elevenlabs_admin()
        compat.check_access(self, 'write')
        self.sudo()._purge()
        return notice('Local conversation content cleared.')

    @api.model
    def _cron_retention(self):
        now = fields.Datetime.now()
        due = ['|', ('agent.published_zero_retention', '=', True), ('expires_at', '<=', now)]
        days = self.env['connect.settings'].sudo().get_param('elevenlabs_retention_days')
        if days:
            # A shorter local policy applies to existing content as well.
            cutoff = now - timedelta(days=days)
            due = ['|', '|', ('started_at', '<=', cutoff), ('create_date', '<=', cutoff), *due]
        self.sudo().search([('purged', '=', False), *due], limit=500)._purge()
        events = self.env['connect.elevenlabs_event'].sudo()
        events.search([('payload', '!=', False), ('agent.published_zero_retention', '=', True)],
                      limit=500).write({'payload': False, 'state': 'ignored'})
        events.search([('state', 'not in', ['sending', 'unknown']),
                       ('create_date', '<=', now - timedelta(days=7))], limit=2000).unlink()


class ConversationSettings(models.Model):
    _inherit = 'connect.settings'

    elevenlabs_retention_days = fields.Integer(default=30, string='Conversation retention (days)', groups=ADMIN,
                                               help='Zero removes the local time limit. Provider limits still apply.')
    elevenlabs_history_since = fields.Datetime(string='Recover conversations since', groups=ADMIN)
    elevenlabs_history_agent = fields.Many2one('connect.elevenlabs_agent', string='Agent to recover', groups=ADMIN)

    @api.constrains('elevenlabs_retention_days')
    def _check_retention(self):
        if any(rec.elevenlabs_retention_days < 0 for rec in self):
            raise ValidationError('Retention must be a nonnegative number of days.')

    def elevenlabs_recover_history(self):
        client = self._elevenlabs_api()
        self.ensure_one()
        query = {'page_size': 100}
        if self.elevenlabs_history_since:
            query['call_start_after_unix'] = int(self.elevenlabs_history_since.replace(tzinfo=timezone.utc).timestamp())
        agents = self.elevenlabs_history_agent or self.env['connect.elevenlabs_agent'].search([
            ('agent_uid', '!=', False), ('zero_retention', '=', False)])
        total = 0
        stamp = fields.Datetime.now().isoformat()
        for agent in agents:
            if agent._history_disabled() or not agent.agent_uid or agent.company_id not in self.env.companies:
                continue
            query['agent_id'] = agent.agent_uid
            for row in client.pages('get_conversation_histories_route', 'conversations', query=query):
                if row.get('agent_id') != agent.agent_uid:
                    continue
                total += bool(self.env['connect.elevenlabs_event'].sudo()._accept({
                    'requested_at': stamp, 'data': {'conversation_id': row['conversation_id'], 'agent_id': agent.agent_uid},
                }, history=True))
        return notice('%s conversations queued for recovery.' % total)
