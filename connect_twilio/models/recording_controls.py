"""Recording actions scoped to one verified call or recording."""

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError

from .channel import TWILIO_LIVE_RECORDING_STATUSES
from .recording_access import TRACKS
from .twilio_api import read_pages, reload_form, request, require_admin, valid_sid


class Call(models.Model):
    _inherit = 'connect.call'

    twilio_paused_sid = fields.Char('Paused recording', readonly=True, copy=False, groups='connect.group_admin')
    twilio_audio_paused = fields.Boolean('Recording paused', compute='_compute_twilio_audio_paused')

    @api.depends('twilio_paused_sid')
    def _compute_twilio_audio_paused(self):
        for call in self:
            call.twilio_audio_paused = bool(call.sudo().twilio_paused_sid)

    def _twilio_capture_control(self, pause):
        root = self._twilio_action_root()
        if (self._twilio_control_for(root) != 'hangup'
                or self.company_id and self.company_id not in self.env.companies):
            raise AccessError('Select your connected call in an active company.')
        self.env.cr.execute('SELECT id FROM connect_call WHERE id = %s FOR UPDATE', [self.id])
        client = self.env['connect.settings'].sudo().get_client()
        active = self._twilio_connected_children(root)
        if not self.env.user.has_group('connect.group_admin') and root.caller_user.id != self.env.uid:
            active = active.filtered(lambda leg: leg.called_user.id == self.env.uid)
        matches = []
        for leg in root | active:
            if not valid_sid(leg.sid, 'CA') or leg.twilio_room_id:
                raise UserError('Check the call legs before changing a recording.')
            records = client.calls(leg.sid).recordings
            for row in read_pages(records, 'active recordings'):
                if row.status in TWILIO_LIVE_RECORDING_STATUSES:
                    leg._check_twilio_recording(row, leg.sid)
                    matches.append((leg, records(row.sid), row.sid))
        if len(matches) != 1:
            raise UserError('Expected one live recording. Check the call legs before trying again.')
        leg, resource, sid = matches[0]
        row = leg._check_twilio_recording(request('active recording', resource.fetch), leg.sid, sid)
        if row.conference_sid or row.status not in TWILIO_LIVE_RECORDING_STATUSES:
            raise UserError('Only a live call recording can be changed.')
        if not pause and self.sudo().twilio_paused_sid and self.sudo().twilio_paused_sid != sid:
            raise UserError('The recording has changed. Check its state before resuming.')
        status = 'paused' if pause else 'in-progress'
        if row.status != status:
            options = {'status': status}
            if pause:
                options['pause_behavior'] = 'silence'
            result = request('recording change', resource.update, **options)
            if leg._check_twilio_recording(result, leg.sid, sid).status != status:
                raise UserError('The recording state is uncertain. Check Twilio before continuing.')
        self.sudo().twilio_paused_sid = sid if pause else False
        return reload_form()

    def action_twilio_pause_audio(self):
        return self._twilio_capture_control(True)

    def action_twilio_resume_audio(self):
        return self._twilio_capture_control(False)

    def action_twilio_recover_audio(self):
        """Reconcile the selected call only. Never infer deletion from a listing."""
        require_admin(self)
        root = self._twilio_action_root()
        if self.company_id and self.company_id not in self.env.companies:
            raise AccessError('Select the company that owns this call.')
        if root.twilio_room_id:
            return root.twilio_room_id.with_env(self.env).action_refresh_recording()
        client = self.env['connect.settings'].get_client()
        recordings = self.env['connect.recording']
        for leg in self.channels.filtered(lambda row: row.twilio_account_sid == root.twilio_account_sid):
            if not valid_sid(leg.sid, 'CA') or leg.twilio_room_id:
                continue
            rows = read_pages(client.recordings, 'call recording history', call_sid=leg.sid,
                              include_soft_deleted=True)
            for row in rows:
                leg._check_twilio_recording(row, leg.sid)
                if row.conference_sid or row.status not in ('completed', 'deleted', 'absent', 'failed'):
                    continue
                old = recordings.search([('sid', '=', row.sid)], limit=2)
                if len(old) > 1:
                    raise UserError('Review duplicate recordings before importing.')
                if old:
                    old._twilio_check_binding(root.twilio_account_sid, leg)
                    if old.twilio_audio_deleted:
                        continue
                if row.status == 'deleted':
                    if old:
                        old._twilio_mark_deleted()
                    continue
                data = old._prepare_data(row)
                if row.status == 'completed':
                    details = request('recording track', client.calls(leg.sid).recordings(row.sid).fetch)
                    leg._check_twilio_recording(details, leg.sid, row.sid)
                    if details.conference_sid or details.status != 'completed':
                        raise UserError('The recording changed while being checked. Refresh the call again.')
                    if details.track in dict(TRACKS):
                        data['twilio_audio_track'] = details.track
                elif old and old.status == 'completed':
                    continue
                old._twilio_save_audio(data)
        return reload_form()


class Recording(models.Model):
    _inherit = 'connect.recording'

    twilio_audio_track = fields.Selection(TRACKS, 'Recorded track', copy=False, readonly=True)

    def action_twilio_remove_audio(self):
        client = self._twilio_audio_guard()
        if not self.env['connect.settings'].get_param('twilio_delete_recordings'):
            raise AccessError('Removing recordings on Twilio is disabled.')
        if self.source == 'Conference' or self.channel.twilio_room_id:
            raise UserError('Use the conference controls to remove a room recording.')
        resource = (client.recordings(self.sid) if self.twilio_voicemail
                    else client.calls(self.call_sid).recordings(self.sid))
        row = request('recording before removal', resource.fetch)
        if (row.sid != self.sid or row.account_sid != self.twilio_account_sid or row.call_sid != self.call_sid
                or row.conference_sid or row.status != 'completed'
                or self.twilio_voicemail and row.source != 'RecordVerb'):
            raise UserError('Twilio did not confirm this completed recording. Nothing was removed.')
        if not request('recording removal', resource.delete):
            raise UserError('Twilio did not confirm recording removal.')
        self._twilio_mark_deleted()
        return reload_form()
