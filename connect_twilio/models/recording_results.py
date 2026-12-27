"""Legacy transcripts and Marketplace results scoped to the current recording."""

from odoo import fields, models
from odoo.exceptions import AccessError, UserError, ValidationError

from .recording_access import ADMIN, BLOCKED
from .twilio_api import read_pages, reload_form, request, valid_sid


class Recording(models.Model):
    _inherit = 'connect.recording'

    twilio_text_source = fields.Selection([('legacy', 'Twilio transcription'), ('batch', 'Twilio batch')],
                                          'Text source', copy=False, readonly=True)
    twilio_legacy_account = fields.Boolean('Search account index', groups=ADMIN, copy=False)
    twilio_legacy_sid = fields.Char('Transcription SID', groups=ADMIN, copy=False)
    twilio_legacy_log = fields.Text('Matching transcripts', groups=ADMIN, readonly=True, copy=False)
    twilio_result_sid = fields.Char('Result SID', groups=ADMIN, copy=False)
    twilio_payload_sid = fields.Char('Payload SID', groups=ADMIN, copy=False)
    twilio_result_log = fields.Text('Matching results', groups=ADMIN, readonly=True, copy=False)

    def _uses_provider_transcript(self):
        return bool(self.twilio_text_source) or super()._uses_provider_transcript()

    def _twilio_result_access(self, *, delete=False):
        client = self._twilio_audio_guard()
        if delete:
            if not self.env['connect.settings'].get_param('twilio_delete_audio_results'):
                raise AccessError('Transcription and add-on removal is disabled.')
        elif self.twilio_audio_state in BLOCKED:
            raise AccessError('Audio results are unavailable until this recording is cleared.')
        return client

    def _twilio_receive_text(self, source, text):
        if self.twilio_audio_state in BLOCKED:
            raise AccessError('Processing this recording is blocked.')
        if (self.transcript or self.summary or self.transcription_token or self.transcription_pending
                or self.twilio_text_source):
            raise UserError('This recording already has analysis or a pending task.')
        if not isinstance(text, str) or not text.strip() or len(text) > 2_000_000 or '\x00' in text:
            raise UserError('Twilio did not return usable transcript text.')
        self.write({'twilio_text_source': source, 'transcript': text.strip(),
                    'transcription_error': False, 'transcription_pending': False})

    def _twilio_legacy_resource(self, client):
        if self.twilio_legacy_account:
            return client.transcriptions
        return client.recordings(self.sid).transcriptions

    def action_twilio_list_transcripts(self):
        client = self._twilio_result_access()
        listing = self._twilio_legacy_resource(client)
        lines = []
        for row in read_pages(listing, 'recording transcripts'):
            if row.account_sid != self.twilio_account_sid or not valid_sid(row.sid, 'TR'):
                raise UserError('Unexpected account or transcription ID.')
            if row.recording_sid != self.sid:
                if self.twilio_legacy_account:
                    continue
                raise UserError('Unexpected recording in the transcript listing.')
            lines.append('%s · %s' % (row.sid, row.status))
        self.twilio_legacy_log = '\n'.join(lines) or 'No matching transcript.'
        return reload_form()

    def _twilio_legacy_text(self, *, delete=False):
        client = self._twilio_result_access(delete=delete)
        if not valid_sid(self.twilio_legacy_sid, 'TR'):
            raise ValidationError('Enter the transcription SID from the selected recording.')
        resource = self._twilio_legacy_resource(client)(self.twilio_legacy_sid)
        row = request('transcription lookup', resource.fetch)
        if (row.recording_sid != self.sid or row.sid != self.twilio_legacy_sid
                or row.account_sid != self.twilio_account_sid):
            raise UserError('The selected transcription does not belong to this recording.')
        return resource, row

    def action_twilio_import_transcript(self):
        _, row = self._twilio_legacy_text()
        if row.status != 'completed':
            raise UserError('The transcription is not complete.')
        self._twilio_receive_text('legacy', row.transcription_text)
        self.twilio_legacy_log = '%s · Imported' % row.sid
        return reload_form()

    def action_twilio_delete_transcript(self):
        resource, row = self._twilio_legacy_text(delete=True)
        if not request('transcription removal', resource.delete):
            raise UserError('Twilio did not confirm removal.')
        self.write({'twilio_legacy_log': '%s · Removed from Twilio' % row.sid, 'twilio_legacy_sid': False})
        return reload_form()

    def _twilio_check_addon(self, row, *, result=None, selected=None):
        if (row.account_sid != self.twilio_account_sid or row.reference_sid != self.sid
                or not valid_sid(row.sid, 'XH' if result else 'XR') or selected and row.sid != selected
                or result and row.add_on_result_sid != result):
            raise UserError('The add-on result is outside this recording or selection.')

    def action_twilio_list_results(self):
        client = self._twilio_result_access()
        lines = []
        for row in read_pages(client.recordings(self.sid).add_on_results, 'recording add-on results'):
            self._twilio_check_addon(row)
            lines.append('%s · %s' % (row.sid, row.status))
        self.twilio_result_log = '\n'.join(lines) or 'No matching results.'
        return reload_form()

    def _twilio_addon(self, *, payload=False, delete=False):
        client = self._twilio_result_access(delete=delete)
        if not valid_sid(self.twilio_result_sid, 'XR') or payload and not valid_sid(self.twilio_payload_sid, 'XH'):
            raise ValidationError('Check the add-on result and payload SIDs for this recording.')
        result = client.recordings(self.sid).add_on_results(self.twilio_result_sid)
        self._twilio_check_addon(request('recording result', result.fetch), selected=self.twilio_result_sid)
        if not payload:
            return result
        data = result.payloads(self.twilio_payload_sid)
        self._twilio_check_addon(request('recording payload', data.fetch), result=self.twilio_result_sid,
                                 selected=self.twilio_payload_sid)
        return data

    def action_twilio_list_payloads(self):
        result = self._twilio_addon()
        lines = []
        for row in read_pages(result.payloads, 'recording payloads'):
            self._twilio_check_addon(row, result=self.twilio_result_sid)
            lines.append('%s · %s' % (row.sid, (row.content_type or '')[:80]))
        self.twilio_result_log = '\n'.join(lines) or 'No matching payloads.'
        return reload_form()

    def action_twilio_download_payload(self):
        self._twilio_result_access()
        if not valid_sid(self.twilio_result_sid, 'XR') or not valid_sid(self.twilio_payload_sid, 'XH'):
            raise ValidationError('Select a recording result and payload.')
        return {'type': 'ir.actions.act_url', 'target': 'download',
                'url': '/twilio/recording/%s/payload/%s/%s' % (self.id, self.twilio_result_sid,
                                                              self.twilio_payload_sid)}

    def _twilio_payload_location(self, result, payload):
        if result != self.twilio_result_sid or payload != self.twilio_payload_sid:
            raise AccessError('The selection has changed.')
        resource = self._twilio_addon(payload=True)
        reply = request('recording data', resource.data().fetch_with_http_info)
        if reply.status_code != 307:
            raise UserError('Twilio did not return the expected data reference.')
        return reply.data.redirect_to

    def _twilio_remove_addon(self, *, payload):
        resource = self._twilio_addon(payload=payload, delete=True)
        if not request('recording result removal', resource.delete):
            raise UserError('Twilio did not confirm removal.')
        sid = self.twilio_payload_sid if payload else self.twilio_result_sid
        self.write({'twilio_result_log': '%s · Removed from Twilio' % sid,
                    'twilio_result_sid': self.twilio_result_sid if payload else False, 'twilio_payload_sid': False})
        return reload_form()

    def action_twilio_delete_payload(self):
        return self._twilio_remove_addon(payload=True)

    def action_twilio_delete_addon(self):
        return self._twilio_remove_addon(payload=False)
