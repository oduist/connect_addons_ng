"""Reconcile room recordings without treating the first agent as their owner."""

from odoo.addons.connect.compat import check_access
from odoo import fields, models
from odoo.exceptions import AccessError, UserError

from .conference import ADMIN
from .twilio_api import reload_form, request, require_admin, valid_sid
from .voice_history import _utc


class Settings(models.Model):
    _inherit = 'connect.settings'

    twilio_conference_delete_recordings = fields.Boolean('Allow conference recording removal', groups=ADMIN)


class ConferenceRecording(models.Model):
    _inherit = 'connect.twilio.conference'

    recording_sid = fields.Char('Recording SID', groups=ADMIN, copy=False)
    recording_status = fields.Char('Recording status', copy=False)
    recording_id = fields.Many2one('connect.recording', groups=ADMIN, copy=False)
    recording_deleted_at = fields.Datetime('Deleted on Twilio', groups=ADMIN, copy=False)
    can_remove_recording = fields.Boolean(compute='_compute_recording_controls', groups=ADMIN)

    def _compute_recording_controls(self):
        self.can_remove_recording = self.env['connect.settings'].get_param('twilio_conference_delete_recordings')

    def _recording_event(self, data):
        self._lock()
        sid, status = data.get('RecordingSid'), data.get('RecordingStatus')
        if (not self.record or data.get('AccountSid') != self.account_sid or not self._account_matches()
                or not valid_sid(data.get('ConferenceSid'), 'CF') or not valid_sid(sid, 'RE')
                or (self.sid and data['ConferenceSid'] != self.sid)
                or (self.recording_sid and self.recording_sid != sid)
                or status not in ('in-progress', 'completed', 'absent', 'failed')):
            return False
        if not self.sid:
            # Only a conference event or lookup confirms the SID by room name.
            # The route answers 503 so Twilio repeats this early callback.
            raise UserError('Wait for the conference to be confirmed.')
        if self.recording_status in ('completed', 'deleted', 'absent', 'failed') or (
                self.recording_status == 'paused' and status == 'in-progress'):
            return True
        self.recording_sid = sid
        if status == 'completed':
            # Only the authenticated REST response is a media source. An
            # external-storage recording may have a different S3 URL.
            self._save_recording()
        else:
            self.recording_status = status
        return True

    def _check_recording(self, row):
        if (row.account_sid != self.account_sid or row.conference_sid != self.sid
                or not valid_sid(row.sid, 'RE') or (self.recording_sid and row.sid != self.recording_sid)):
            raise UserError('Twilio returned a recording from another conference.')
        return row

    def _recording_data(self, row):
        self._check_recording(row)
        return {
            'twilio_account_sid': self.account_sid,
            'call': self.call_id.id, 'channel': self.customer_id.id, 'call_sid': self.customer_id.sid,
            'sid': row.sid, 'status': row.status, 'source': 'Conference',
            'duration': int(row.duration or 0), 'partner': self.call_id.partner.id,
            'called_user': self.operator_user.id, 'caller_number': self.call_id.caller,
            'called_number': self.call_id.called, 'start_time': _utc(row.start_time) or self.connected_at,
            'price': row.price, 'price_unit': row.price_unit,
        }

    def _save_recording(self):
        client = self.env['connect.settings'].get_client()
        item = self._check_recording(request('recording media lookup', client.recordings(self.recording_sid).fetch))
        if item.status != 'completed':
            raise UserError('The conference recording is not ready yet.')
        recordings = self.env['connect.recording']
        local = recordings.search([('sid', '=', item.sid)], limit=2)
        if local and (len(local) > 1 or local.call != self.call_id):
            raise UserError('This recording is already linked to a different call.')
        local = local._twilio_save_audio(local.prepare_data(item))
        self.write({'recording_id': local.id, 'recording_status': item.status})

    def _recording_resource(self):
        self.ensure_one()
        require_admin(self)
        check_access(self.call_id, 'read')
        self._lock()
        if self.recording_deleted_at or not self.record:
            raise UserError('This conference has no available recording.')
        return self._resource().recordings

    def action_refresh_recording(self):
        records = self._recording_resource()
        if not self.recording_sid:
            rows = request('conference recording list', records.list, limit=2)
            if len(rows) != 1:
                raise UserError('No unique recording yet. Check Twilio before retrying.')
            self.recording_sid = self._check_recording(rows[0]).sid
        row = self._check_recording(request('conference recording lookup', records(self.recording_sid).fetch))
        if row.status == 'completed':
            self._save_recording()
        elif row.status == 'processing' and self.recording_status in ('in-progress', 'paused'):
            # Fetch can report processing during a confirmed pause.
            pass
        else:
            self.recording_status = row.status
        return reload_form()

    def _change_recording(self, status):
        records = self._recording_resource()
        if (not self.recording_sid or self.ended_at or self.recording_status not in
                ('in-progress', 'processing', 'paused')):
            raise UserError('Choose an active room recording.')
        options = {'status': status}
        if status == 'paused':
            options['pause_behavior'] = 'silence'
        row = self._check_recording(request('recording change', records(self.recording_sid).update, **options))
        if row.status != status:
            raise UserError('Twilio did not confirm the requested recording status.')
        self.recording_status = row.status
        self._reload()
        return reload_form()

    def action_pause_recording(self):
        return self._change_recording('paused')

    def action_resume_recording(self):
        return self._change_recording('in-progress')

    def action_remove_recording(self):
        records = self._recording_resource()
        if not self.env['connect.settings'].get_param('twilio_conference_delete_recordings'):
            raise AccessError('Conference recording removal is disabled.')
        if not self.ended_at or not self.recording_sid or not self.recording_id:
            raise UserError('First refresh the recording on an ended conference.')
        local = self.recording_id
        if local.sid != self.recording_sid or local.call != self.call_id:
            raise UserError('This recording does not match the call.')
        resource = records(self.recording_sid)
        if self._check_recording(request('recording lookup', resource.fetch)).status != 'completed':
            raise UserError('Only a confirmed completed recording can be deleted.')
        if not request('conference recording removal', resource.delete):
            raise UserError('Twilio did not confirm recording removal.')
        local._twilio_mark_deleted()
        self.write({'recording_deleted_at': fields.Datetime.now(), 'recording_status': 'deleted'})
        return reload_form()
