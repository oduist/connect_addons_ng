# -*- coding: utf-8 -*-
import logging

from odoo import api, fields, models
from odoo.exceptions import AccessError, ValidationError
from odoo.addons.connect.compat import invalidate_read_access

logger = logging.getLogger(__name__)


class Recording(models.Model):
    _inherit = 'connect.recording'

    asterisk_link_pending = fields.Boolean(readonly=True, copy=False, index='btree_not_null',
                                           groups='connect.group_admin')
    asterisk_scope = fields.Selection([
        ('call', 'Whole call'), ('leg', 'First bridge'), ('answerer', 'Answering employee only'),
        ('private', 'Uncertain recording boundary'),
    ], readonly=True, copy=False, groups='connect.group_admin')
    asterisk_audio_removed = fields.Boolean(readonly=True, copy=False, groups='connect.group_admin')
    asterisk_archive_ids = fields.One2many('connect.asterisk.archive', 'recording_id', readonly=True,
                                          groups='connect.group_admin')

    def write(self, vals):
        result = super().write(vals)
        if {'source', 'call', 'partner', 'caller_user', 'called_user',
                'asterisk_scope', 'asterisk_link_pending'} & vals.keys():
            invalidate_read_access(self.env, self._name)
        return result

    def _archive_entry(self):
        self.ensure_one()
        return self.sudo().asterisk_archive_ids[:1] if self.source == 'asterisk' else False

    def _shareable_analysis(self):
        def shareable(rec):
            if rec.source != 'asterisk':
                return True
            audio = rec.sudo()
            if audio.asterisk_link_pending or audio.asterisk_scope in ('leg', 'answerer', 'private'):
                return False
            if audio.asterisk_scope == 'call' and audio.call:
                readers = audio.call.caller_user | audio.call.called_users | audio.call.answered_user
                return not (readers - (audio.caller_user | audio.called_user))
            return True

        return super()._shareable_analysis().filtered(shareable)

    def _remove_processed_audio(self):
        if self.source != 'asterisk' or self._shareable_analysis():
            return super()._remove_processed_audio()
        # This row owns the only transcript. Detached archive objects are
        # removed by the normal retention worker, including failed retries.
        audio = self.sudo()
        audio.asterisk_archive_ids.write({'recording_id': False, 'retry_at': False})
        audio.write({'recording_attachment': False, 'recording_filename': False,
                     'media_url': False, 'asterisk_audio_removed': True})
        return True

    @api.model
    def _backfill_asterisk_recording_scope(self):
        """Upgrade managed audio recorded before per-leg access was persisted."""
        if not self.env['connect.settings'].sudo().get_param('asterisk_managed'):
            return
        last = 0
        while rows := self.sudo().search([
                ('id', '>', last), ('source', '=', 'asterisk'), ('asterisk_scope', '=', False),
        ], order='id', limit=200):
            last = rows[-1].id
            for audio in rows:
                leg = audio.channel
                if not leg:
                    audio.write({'asterisk_scope': 'answerer', 'called_user': False})
                else:
                    if leg.parent_sid or leg.parent_channel:
                        siblings = leg.call.channels.filtered(
                            lambda ch: ch != leg and ch.parent_channel == leg.parent_channel
                            and (ch.asterisk_answered or ch.status == 'completed'))
                        if siblings or leg.parent_channel.asterisk_transferred_at or not leg.asterisk_answered:
                            leg.asterisk_after_transfer = True
                    values = leg._asterisk_recording_values()
                    audio.write({k: values[k] for k in ('asterisk_scope', 'called_user', 'asterisk_link_pending')})
            # Remove exact copies, preserving edits, the source recording and
            # any independently authored analysis from another provider.
            for audio in rows - rows._shareable_analysis():
                updates = {}
                for key in ('transcript', 'summary'):
                    source = key + '_recording_id'
                    if audio.call and audio.call[source] == audio.id and audio.call[key] == audio[key]:
                        updates.update({key: False, source: False})
                if updates:
                    audio.call.with_context(tracking_disable=True).write(updates)

    def _get_media_src(self, proxy_recordings):
        entry = self._archive_entry()
        if entry:
            if entry.state == 'expired' or (entry.archived_at and entry._due()):
                return ''
            if entry.state == 'ready' and not self.with_context(bin_size=True).recording_attachment:
                return '/connect/asterisk/recording/%d' % self.id
        return super()._get_media_src(proxy_recordings)

    def _get_recording_widget(self):
        super()._get_recording_widget()
        for rec in self:
            entry = rec._archive_entry()
            if entry and (entry.state == 'expired' or (entry.archived_at and entry._due())):
                rec.recording_widget = '<i>Recording expired</i>'

    def _has_transcription_media(self):
        entry = self._archive_entry()
        if entry and entry.archived_at:
            return entry.state == 'ready' and not entry._due()
        return super()._has_transcription_media()

    def _fetch_media_to(self, temp_file):
        entry = self._archive_entry()
        if entry and entry.archived_at and (entry.state == 'expired' or entry._due()
                                              or not self.with_context(bin_size=True).recording_attachment):
            return entry._download(temp_file)
        return super()._fetch_media_to(temp_file)

    def action_fetch_from_asterisk(self):
        """Ask the agent to re-upload the recording file for this channel.

        Pull fallback for uploads missed while Odoo was unreachable. The
        agent re-reads the file from the monitor directory and PUTs it to
        the recording webhook.
        """
        self.ensure_one()
        if not self.env.su and not self.env.user.has_group('connect.group_admin'):
            raise AccessError('Only a Connect administrator can request a recording.')
        entry = self._archive_entry()
        if entry and entry.archived_at:
            return entry.with_env(self.env).action_restore()
        settings = self.env['connect.settings'].sudo()
        if (self.source != 'asterisk' or self.sudo().asterisk_audio_removed or not settings.get_param('asterisk_enabled')
                or not settings.get_param('asterisk_recordings_enabled')):
            raise ValidationError('Asterisk recording uploads are disabled or unavailable.')
        sid = self.call_sid or (self.channel and self.channel.sid)
        path = self.channel.asterisk_recording_file if self.channel else None
        self.env['connect.settings']._asterisk_agent_request(
            '/recording_fetch', {'sid': sid, 'path': path})
        self.env['connect.settings'].connect_notify(
            'Recording re-upload requested from the Asterisk agent.',
            notify_uid=self.env.user.id)
        return True
