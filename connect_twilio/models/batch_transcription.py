"""One Twilio batch recognition attempt per approved recording."""

import re
from urllib.parse import urlsplit

from odoo import api, fields, models, release
from odoo.exceptions import AccessError, UserError, ValidationError
from twilio.base.exceptions import TwilioException

from . import s3_utils
from .batch_audio import CONVERSATION, JOB, TRANSCRIPTIONS, conversation_text, pages, transcript_text
from .recording_access import BLOCKED
from .twilio_api import (
    JsonPayload, account_sid, paid_request, region, reload_form, request, revision, valid_sid, verified_callbacks,
)
from .voice_configuration_api import ADMIN, MODEL, Resource, fingerprint, identifier, voice_client

STATES = [('uncertain', 'Check Twilio'), ('pending', 'Pending'), ('running', 'Running'),
          ('completed', 'Waiting for transcript'), ('failed', 'Failed'), ('text', 'Transcript available')]
UNIQUE = 'UNIQUE(twilio_account_sid, twilio_batch_job)'
DUPLICATE = 'This transcription belongs to another recording.'


def _metadata(row):
    return {'id': row.id, 'sourceId': row.source_id, 'mediaUrl': row.media_url, 'accountId': row.account_id,
            'status': row.status, 'conversationId': row.conversation_id,
            'transcriptionConfigurationId': row.transcription_configuration_id}


class BatchRecording(models.Model):
    _inherit = 'connect.recording'

    twilio_batch_profile = fields.Many2one(MODEL, 'Transcription profile', copy=False, groups=ADMIN,
                                          ondelete='restrict')
    twilio_batch_config = fields.Char('Submitted profile', readonly=True, copy=False, groups=ADMIN)
    twilio_batch_job = fields.Char('Transcription job', readonly=True, copy=False, groups=ADMIN)
    twilio_batch_lookup = fields.Char('Recover job by ID', copy=False, groups=ADMIN)
    twilio_batch_conversation = fields.Char('Stored conversation', readonly=True, copy=False, groups=ADMIN)
    twilio_batch_media_ref = fields.Char(readonly=True, copy=False, groups=ADMIN)
    twilio_batch_state = fields.Selection(STATES, 'Batch transcription', readonly=True, copy=False)
    twilio_batch_error = fields.Char('Batch error code', copy=False, readonly=True)
    twilio_batch_note = fields.Char('Consent and fee review', copy=False, groups=ADMIN)
    twilio_batch_manual = fields.Boolean(compute='_compute_batch_manual', groups=ADMIN)
    if release.version_info[0] >= 19:
        _batch_job_scope = models.Constraint(UNIQUE, DUPLICATE)
    else:
        _sql_constraints = [('batch_job_scope', UNIQUE, DUPLICATE)]

    def _compute_batch_manual(self):
        self.twilio_batch_manual = self.env['connect.settings'].get_param('twilio_batch_mode') == 'manual'

    def _uses_provider_transcript(self):
        if self.twilio_audio_state and (self.twilio_batch_state or
                self.env['connect.settings'].sudo().get_param('twilio_batch_mode') == 'expect'):
            return True
        return super()._uses_provider_transcript()

    def transcribe_recording(self, openai_api_key, summary_prompt):
        self._check_transcription_access()
        if self.twilio_audio_state:
            self._lock_batch()
            if self._uses_provider_transcript() or self.twilio_audio_state in BLOCKED:
                raise UserError('This recording is blocked or uses a provider transcript.')
        return super().transcribe_recording(openai_api_key, summary_prompt)

    def _lock_batch(self):
        self.ensure_one()
        self.env.cr.execute('SELECT id FROM connect_recording WHERE id = %s FOR UPDATE', [self.id])

    def _twilio_receive_text(self, source, text):
        if source != 'batch' and self._uses_provider_transcript():
            raise UserError('This recording already uses a provider transcript.')
        return super()._twilio_receive_text(source, text)

    def _batch_scope(self):
        self._twilio_audio_guard()
        if (self.twilio_audio_state in BLOCKED or not self.media_url or self.recording_expired
                or self.twilio_audio_region != 'us1' or self.status != 'completed'):
            raise UserError('Select an available, cleared US1 recording.')
        return voice_client(self.env)

    def _check_batch_data(self, row, config, *, media_ref=None, expected=None):
        if not isinstance(row, dict):
            raise UserError('Missing transcription response.')
        job = row.get('id')
        status = row.get('status')
        conversation = row.get('conversationId')
        source = row.get('sourceId')
        media = row.get('mediaUrl')
        if (not isinstance(job, str) or not JOB.fullmatch(job) or (expected and job != expected)
                or row.get('accountId') != self.twilio_account_sid
                or not identifier(config, 'Transcription') or row.get('transcriptionConfigurationId') != config
                or not isinstance(status, str) or status.lower() not in ('pending', 'running', 'completed', 'failed')
                or conversation and (not isinstance(conversation, str) or not CONVERSATION.fullmatch(conversation))
                or self.twilio_batch_conversation and conversation and self.twilio_batch_conversation != conversation):
            raise UserError('Twilio returned another account, job, profile or conversation.')
        if media_ref:
            if source or not isinstance(media, str) or revision(media) != media_ref:
                raise UserError('Twilio returned a different external recording.')
        elif source != self.sid or media:
            raise UserError('Twilio returned a different recording.')
        return {'twilio_batch_job': job, 'twilio_batch_state': status.lower(),
                'twilio_batch_config': config, 'twilio_batch_media_ref': media_ref or False,
                'twilio_batch_conversation': conversation or self.twilio_batch_conversation or False}

    def _apply_batch(self, values, callback=None):
        """A poll may precede the text or arrive after it. Neither erases a terminal result."""
        self._lock_batch()
        previous, status = self.twilio_batch_state, values['twilio_batch_state']
        if previous == 'text' or previous in ('completed', 'failed') and status != previous:
            return False
        if previous == 'running' and status == 'pending':
            return False
        if self.twilio_batch_job and self.twilio_batch_job != values.get('twilio_batch_job'):
            raise UserError('A different batch job is already attached.')
        data = dict(values, twilio_batch_lookup=False)
        if callback and status == 'failed':
            error = callback.get('error')
            code = str(error.get('code')) if isinstance(error, dict) else ''
            data['twilio_batch_error'] = code if re.fullmatch('[0-9]{3,6}', code) else False
        if (callback and status == 'completed' and self.twilio_audio_state not in BLOCKED
                and not self.twilio_audio_deleted and self.media_url and not self.recording_expired):
            self._twilio_receive_text('batch', transcript_text(callback.get('sentences')))
            data['twilio_batch_state'] = 'text'
        self.write(data)
        return True

    def _batch_external_audio(self, profile):
        settings = self.env['connect.settings']
        if not settings.get_param('twilio_batch_s3'):
            raise AccessError('Sending external audio to Twilio is disabled.')
        bucket, key = self._s3_object()
        if not self.start_time or not key.lower().endswith(('.wav', '.mp3', '.flac')):
            raise UserError('Check the recording timestamp and S3 file type.')
        try:
            s3 = settings._get_s3_client()
            size = s3.head_object(Bucket=bucket, Key=key)['ContentLength']
            if not 0 < size <= 3_000_000_000:
                raise ValueError()
            url = s3.generate_presigned_url('get_object', Params={'Bucket': bucket, 'Key': key}, ExpiresIn=3600)
            parts = urlsplit(url)
            if (parts.scheme != 'https' or not parts.netloc.endswith('.amazonaws.com') or parts.username
                    or not parts.query or not s3_utils.is_s3_media_url(url, bucket)
                    or s3_utils.parse_s3_key(url, bucket) != key):
                raise ValueError()
        except Exception:
            raise UserError('Cannot authorize the selected S3 audio. Check the object, size and bucket.') from None
        customer = 2 if profile.customer_second else 1
        return {'inputSource': 'MEDIA_URL', 'mediaUrl': url,
                'audioStartedAt': self.start_time.isoformat() + 'Z',
                'participants': [{'audioChannelIndex': n, 'type': 'CUSTOMER' if n == customer else profile.agent_type}
                                 for n in (1, 2)]}

    def action_twilio_start_batch(self):
        client = self._batch_scope()
        settings = self.env['connect.settings']
        if settings.get_param('twilio_batch_mode') != 'manual':
            raise AccessError('Manual Twilio batch transcription is disabled.')
        if (self.twilio_batch_state or self.twilio_batch_job or self.transcription_pending or self.transcript
                or self.summary or self.transcription_token or self.twilio_text_source):
            raise UserError('This recording already has a transcript or processing attempt.')
        if not self.twilio_batch_profile or not (self.twilio_batch_note or '').strip():
            raise ValidationError('Select a transcription configuration and record the consent and fee review.')
        if not 2 <= self.duration <= 8 * 3600 or self.twilio_audio_channels != 2:
            raise ValidationError('Use a two-channel recording from 2 seconds to 8 hours long.')
        verified_callbacks(self.env)
        profile = self.twilio_batch_profile
        profile._compatible('Transcription')
        config = profile.remote_id
        remote = Resource(client, self.twilio_account_sid, profile.kind, config).fetch()
        if fingerprint(remote) != profile.remote_revision:
            raise UserError('The transcription configuration changed. Reload it first.')
        storage = self._s3_object()
        if not storage and not urlsplit(self.media_url).netloc.endswith('.twilio.com'):
            raise UserError('Only a Twilio recording or the configured S3 object can be processed.')
        intent = revision('twilio-batch', self.twilio_account_sid, self.sid, config, storage)

        def submit():
            body = self._batch_external_audio(profile) if storage else {'inputSource': 'SOURCE_ID', 'sourceId': self.sid}
            media_ref = revision(body['mediaUrl']) if storage else False
            body['transcriptionConfigurationId'] = config
            rejected = []

            def create(**options):
                try:
                    return client.voice.v3.transcriptions.create_with_http_info(**options)
                except TwilioException as exc:
                    # Voice v3 reports errors as TwilioServiceException. A definite
                    # rejection created no job. A conflict (409, 17534) means that
                    # an earlier request with this key may have.
                    status, code = getattr(exc, 'status', None) or 0, str(getattr(exc, 'code', None) or '')
                    if 400 <= status < 500 and status not in (408, 409) and code != '17534':
                        rejected.append(code if code.isdecimal() else str(status))
                        return None
                    raise

            try:
                reply = request('batch transcription', create,
                                create_v3_transcriptions_request=JsonPayload(body), idempotency_key=intent)
                if not rejected:
                    if reply.status_code != 202:
                        raise UserError('Twilio did not confirm the job.')
                    return self._check_batch_data(reply.data.transcription, config, media_ref=media_ref)
            except UserError:
                return {'twilio_batch_state': 'uncertain', 'twilio_batch_config': config,
                        'twilio_batch_media_ref': media_ref}
            raise UserError('Twilio rejected the transcription (%s). No job was created.' % rejected[0])

        receipt = paid_request(self.env, 'VoiceBatch', self.id, intent, submit)
        self._apply_batch(receipt)
        return reload_form()

    def _can_adopt(self, config):
        if self.twilio_batch_config:
            return self.twilio_batch_config == config
        if (self.env['connect.settings'].sudo().get_param('twilio_batch_mode') != 'expect'
                or not self.twilio_audio_state or self.transcript or self.transcription_pending or self.summary
                or self.transcription_token or self._s3_object() or not identifier(config, 'Transcription')):
            return False
        profile = self.env[MODEL].sudo().search([
            ('account_sid', '=', self.twilio_account_sid), ('region', '=', 'us1'),
            ('state', '=', 'ready'), ('kind', '=', 'Transcription'), ('remote_id', '=', config)], limit=1)
        if not profile:
            return False
        profile._compatible('Transcription')
        return True

    def action_twilio_refresh_batch(self):
        client = self._batch_scope()
        job = self.twilio_batch_job or (self.twilio_batch_lookup or '').strip()
        if job:
            if not JOB.fullmatch(job):
                raise ValidationError('Check the Voice transcription job ID.')
            item = request('transcription status', client.voice.v3.transcriptions(job).fetch)
            row = _metadata(item)
        else:
            if self._s3_object():
                raise UserError('Enter the Twilio job ID to reconcile an external recording.')
            matches = []
            for item in pages(client, TRANSCRIPTIONS, 'transcriptions', sourceId=self.sid):
                if item.get('accountId') != self.twilio_account_sid or item.get('sourceId') != self.sid:
                    raise UserError('The transcription list included another recording.')
                if self._can_adopt(item.get('transcriptionConfigurationId')):
                    matches.append(item)
            if len(matches) != 1:
                raise UserError('No unique job found. Enter the job ID from Twilio.')
            row = matches[0]
        config = row.get('transcriptionConfigurationId')
        if not self._can_adopt(config):
            raise UserError('No matching transcription configuration in this account.')
        values = self._check_batch_data(row, config, media_ref=self.twilio_batch_media_ref, expected=job)
        self._apply_batch(values)
        return reload_form()

    def action_twilio_recover_text(self):
        self.ensure_one()
        self.action_twilio_refresh_batch()
        if self.twilio_batch_state != 'completed' or not self.twilio_batch_conversation:
            raise UserError('No completed transcription with a stored conversation.')
        text = conversation_text(voice_client(self.env), self.twilio_account_sid, self.twilio_batch_conversation,
                                 self.twilio_batch_job, self.sid, self.call_sid)
        self._twilio_receive_text('batch', text)
        self.twilio_batch_state = 'text'
        return reload_form()

    @api.model
    def _twilio_batch_callback(self, data):
        """Called only after verifying the signature of the original JSON and its account."""
        account, job = data.get('accountId'), data.get('id')
        if (not isinstance(job, str) or not JOB.fullmatch(job) or account != account_sid(self.env)
                or data.get('status') not in ('completed', 'failed') or region(self.env) != 'us1'):
            return False
        selected = [('twilio_account_sid', '=', account), ('twilio_audio_region', '=', 'us1')]
        rec = self.search(selected + [('twilio_batch_job', '=', job)], limit=1)
        if not rec:
            source = data.get('sourceId')
            if not valid_sid(source, 'RE'):
                return False
            rec = self.search(selected + [('sid', '=', source)], limit=1)
        if not rec:
            return None
        config = data.get('transcriptionConfigurationId')
        if (rec.twilio_batch_job and rec.twilio_batch_job != job or not rec._can_adopt(config)
                or not rec.call or not rec.channel or rec.call != rec.channel.call
                or rec.call_sid != rec.channel.sid or rec.channel.twilio_account_sid != account):
            return False
        values = rec._check_batch_data(data, config, media_ref=rec.twilio_batch_media_ref, expected=job)
        rec._apply_batch(values, callback=data)
        return True
