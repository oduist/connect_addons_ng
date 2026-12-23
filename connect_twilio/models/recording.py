# -*- coding: utf-8 -*-
import re
from datetime import timezone
from urllib.parse import urlsplit

from odoo import SUPERUSER_ID, api, fields, models, release
from odoo.exceptions import AccessError, UserError
from psycopg2.errors import UniqueViolation

from . import s3_utils
from .twilio_api import account_sid, request, require_admin, valid_sid


def recording_location(env, url):
    """Only keep the media location returned by the authenticated REST API."""
    if not url:
        return ''
    settings = env['connect.settings'].sudo()
    try:
        host = urlsplit(url)
        trusted = re.fullmatch(r'api(?:\.[a-z0-9-]+){0,2}\.twilio\.com', host.netloc)
        bucket = (host.netloc.endswith('.amazonaws.com') and host.username is None
                  and settings.get_param('s3_recordings_enabled')
                  and s3_utils.is_s3_media_url(url, settings.get_param('aws_s3_bucket_name')))
        if host.scheme == 'https' and (trusted or bucket):
            return url
    except (TypeError, ValueError):
        pass
    raise UserError('The recording is outside Twilio and the configured storage bucket.')


class Recording(models.Model):
    _inherit = 'connect.recording'

    twilio_account_sid = fields.Char(copy=False, readonly=True, groups='connect.group_admin')
    if release.version_info[0] >= 19:
        _twilio_audio = models.Constraint('UNIQUE(twilio_account_sid, sid)', 'Duplicate Twilio recording.')
    else:
        _sql_constraints = [('twilio_audio', 'UNIQUE(twilio_account_sid, sid)', 'Duplicate Twilio recording.')]

    @api.model
    def _twilio_recording_channel(self, account, sid):
        if not valid_sid(sid, 'CA'):
            raise UserError('The recording does not identify a Twilio call.')
        channels = self.env['connect.channel'].search([('sid', '=', sid)], limit=2)
        if (len(channels) != 1 or not channels.call
                or channels.twilio_account_sid and channels.twilio_account_sid != account):
            raise UserError('Recover the matching Twilio call before processing its recording.')
        return channels

    @api.model
    def _twilio_audio_legs(self, channel):
        parent = channel.parent_channel
        if parent and parent.call == channel.call and parent.twilio_account_sid == channel.twilio_account_sid:
            return {channel.sid, parent.sid}
        return {channel.sid}

    @api.model
    def _twilio_fetch_audio(self, account, sid, channel=None):
        if not valid_sid(sid, 'RE'):
            raise UserError('Invalid Twilio recording SID.')
        client = self.env['connect.settings'].get_client()
        row = request('recording lookup', client.recordings(sid).fetch)
        # Twilio represents the audio of a two-leg call on its parent.
        if (row.sid != sid or row.account_sid != account
                or channel and (row.conference_sid or row.call_sid not in self._twilio_audio_legs(channel))):
            raise UserError('The recording belongs to another account or call.')
        if row.status != 'completed':
            raise UserError('The Twilio recording is not ready.')
        return row

    @api.model
    def prepare_data(self, rec):
        if rec.account_sid != account_sid(self.env):
            raise UserError('The recording belongs to another account.')
        if rec.conference_sid:
            rooms = self.env['connect.twilio.conference'].search([
                ('account_sid', '=', rec.account_sid), ('sid', '=', rec.conference_sid)], limit=2)
            if len(rooms) != 1:
                raise UserError('The conference is not linked to this account.')
            return rooms._recording_data(rec)
        channel = self._twilio_recording_channel(rec.account_sid, rec.call_sid)
        call = channel.call
        called_user = channel.called_user or channel.search([
            ('parent_channel', '=', channel.id), ('call', '=', call.id),
            ('called_user', '!=', False)], limit=1).called_user
        started = rec.start_time
        if started and started.tzinfo:
            started = started.astimezone(timezone.utc).replace(tzinfo=None)
        return {
            'twilio_account_sid': rec.account_sid, 'sid': rec.sid, 'call_sid': rec.call_sid,
            'call': call.id, 'channel': channel.id, 'partner': call.partner.id,
            'called_user': called_user.id, 'caller_number': call.caller, 'called_number': call.called,
            'media_url': recording_location(self.env, rec.media_url), 'duration': int(rec.duration or 0),
            'price': rec.price, 'price_unit': rec.price_unit, 'status': rec.status,
            'source': rec.source, 'start_time': started,
        }

    def _twilio_check_binding(self, account, channel):
        self.ensure_one()
        if (self.twilio_account_sid and self.twilio_account_sid != account
                or self.call_sid and self.call_sid != channel.sid
                or self.channel and self.channel != channel or self.call and self.call != channel.call):
            raise UserError('This recording is already linked to another account or call.')

    def sync(self):
        require_admin(self)
        account = account_sid(self.env)
        for rec in self:
            if not valid_sid(rec.sid, 'RE'):
                continue
            if (rec.twilio_account_sid and rec.twilio_account_sid != account
                    or rec.channel.twilio_account_sid and rec.channel.twilio_account_sid != account):
                raise UserError('Switch back to the original Twilio account to synchronize this recording.')
            data = self.prepare_data(self._twilio_fetch_audio(account, rec.sid))
            rec._twilio_check_binding(account, self.env['connect.channel'].browse(data['channel']))
            rec.write(data)
        return True

    @api.model
    def _twilio_completion(self, params, *, voicemail=False):
        if self.env.uid != SUPERUSER_ID and self.env.user != self.env.ref('connect.user_connect_webhook'):
            raise AccessError('Recording status is accepted only from the Twilio webhook.')
        self = self.sudo()
        account = account_sid(self.env)
        sid = params.get('RecordingSid')
        if (params.get('AccountSid') != account or not valid_sid(sid, 'RE')
                or params.get('RecordingStatus') != 'completed' or not valid_sid(params.get('CallSid'), 'CA')):
            return False
        channel = self._twilio_recording_channel(account, params['CallSid'])
        old = self.search([('sid', '=', sid)], limit=2)
        if len(old) > 1:
            raise UserError('Review duplicate recordings before processing the callback.')
        if old:
            linked = old.channel if old.channel and old.channel.sid in self._twilio_audio_legs(channel) else channel
            old._twilio_check_binding(account, linked)
            if old.media_url and not voicemail:
                return True
        row = self._twilio_fetch_audio(account, sid, channel)
        data = self.prepare_data(row)
        if old:
            old._twilio_check_binding(account, self.env['connect.channel'].browse(data['channel']))
        if not data['media_url']:
            raise UserError('The Twilio recording has no audio location yet.')
        if voicemail:
            if row.source != 'RecordVerb':
                return False
            if channel.call.voicemail_url != data['media_url']:
                channel.call.write({'voicemail_url': data['media_url'], 'voicemail_duration': data['duration']})
        elif old:
            old.write(data)
        else:
            try:
                with self.env.cr.savepoint():
                    self.create(data)
            except UniqueViolation as exc:
                if exc.diag.constraint_name != 'connect_recording_twilio_audio':
                    raise
        return True

    @api.model
    def on_recording_status(self, params):
        return self._twilio_completion(params)
