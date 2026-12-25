"""Bind Voice Insights participants to the local conference and channel."""

from odoo.addons.connect import compat
from odoo import fields, models
from odoo.exceptions import UserError

from .insights_filters import search_filters
from .insights_settings import ADMIN, diagnostics
from .insights_values import checked_call, number, obj, quality_tags, selected, streams
from .twilio_api import read_pages, reload_form, request, require_admin, valid_sid

ROOM_STATES = {'complete': 'Complete', 'in_progress': 'Processing', 'timeout': 'Processing timeout'}
ISSUES = {'call_quality': 'Audio', 'region_configuration': 'Region', 'participant_behavior': 'Participation'}


def check_room(row, account, sid=None):
    if (row.account_sid != account or not valid_sid(row.conference_sid, 'CF')
            or sid and row.conference_sid != sid):
        raise UserError('Unexpected conference or Voice Insights account.')
    return row


def check_participant(row, account, sid):
    check_room(row, account, sid)
    checked_call(row, account)
    if not valid_sid(row.participant_sid, 'CP'):
        raise UserError('Invalid Voice Insights participant.')


class Conference(models.Model):
    _inherit = 'connect.twilio.conference'

    twilio_iv_room = fields.Text('Conference quality', groups=ADMIN, readonly=True, copy=False)
    twilio_iv_complete = fields.Boolean('Conference summary complete', groups=ADMIN, readonly=True, copy=False)
    twilio_iv_checked = fields.Datetime('Insights checked', groups=ADMIN, readonly=True, copy=False)
    twilio_iv_count = fields.Char('Participant match', groups=ADMIN, readonly=True, copy=False)

    twilio_iv_available = fields.Boolean(compute='_compute_insights_refresh', groups=ADMIN)

    def _compute_insights_refresh(self):
        enabled = self.env['connect.settings'].get_param('twilio_insights_enabled')
        for rec in self:
            rec.twilio_iv_available = bool(enabled and rec.ended_at and rec.sid and rec._account_matches())

    def _insights_check(self):
        self.ensure_one()
        require_admin(self)
        compat.check_access(self.call_id, 'read')
        if (not self._account_matches() or not valid_sid(self.sid, 'CF') or not self.ended_at
                or self.root_id.call != self.call_id or self.root_id.twilio_account_sid != self.account_sid):
            raise UserError('Select an ended conference on the configured Twilio account.')

    def _insights_room(self, row):
        self._insights_check()
        check_room(row, self.account_sid, self.sid)
        state = selected(row.processing_state, ROOM_STATES)
        if state not in ROOM_STATES:
            raise UserError('Unrecognized conference processing state.')
        if self.twilio_iv_complete and state != 'complete':
            return False
        lines = [ROOM_STATES[state] + ' · ' + quality_tags(row.tags)]
        issues = obj(row.detected_issues)
        for key, label in ISSUES.items():
            n = issues.get(key)
            if type(n) is int and number(n) and n:
                lines.append('%s issues · %s' % (label, n))
        self.write({'twilio_iv_room': '\n'.join(lines), 'twilio_iv_complete': state == 'complete',
                    'twilio_iv_checked': fields.Datetime.now()})
        compat.invalidate_recordset(self.call_id, ['twilio_iv_card'])
        return True

    def action_twilio_conference_quality(self):
        self._insights_check()
        resource = diagnostics(self.env).conferences(self.sid)
        result = request('conference summary', resource.fetch)
        check_room(result, self.account_sid, self.sid)
        participants = read_pages(resource.conference_participants, 'conference participants')
        seen, matches = set(), {}
        for row in participants:
            check_participant(row, self.account_sid, self.sid)
            if row.participant_sid in seen or row.call_sid in matches:
                raise UserError('Ambiguous conference participation. No changes were saved.')
            seen.add(row.participant_sid)
            matches[row.call_sid] = row.participant_sid
        local = self.leg_ids.filtered(lambda leg: leg.call == self.call_id and leg.sid in matches
                                     and leg.twilio_account_sid == self.account_sid)
        if len(local) != len(set(local.mapped('sid'))):
            raise UserError('Ambiguous local participant identities.')
        self._insights_room(result)
        for leg in local:
            key = matches[leg.sid]
            if key != leg.twilio_insights_participant:
                leg.write({'twilio_insights_participant': key, 'twilio_insights_member_quality': False,
                           'twilio_insights_member_audio': False})
        self.twilio_iv_count = '%s of %s participants matched local connections' % (len(local), len(matches))
        return reload_form()


class Channel(models.Model):
    _inherit = 'connect.channel'

    twilio_insights_participant = fields.Char('Insights participant', groups=ADMIN, readonly=True, copy=False)
    twilio_insights_member_quality = fields.Text('Participant quality', groups=ADMIN, readonly=True, copy=False)
    twilio_insights_member_audio = fields.Text('Participant audio', groups=ADMIN, readonly=True, copy=False)

    def action_twilio_participant_quality(self):
        self._twilio_admin_leg(ended=True)
        room, participant = self.twilio_room_id, self.twilio_insights_participant
        if not room or not valid_sid(participant, 'CP') or self.call != room.call_id or self.twilio_log_deleted_at:
            raise UserError('Refresh the ended conference and select a matched participant first.')
        room._insights_check()
        resource = diagnostics(self.env).conferences(room.sid).conference_participants(participant)
        row = request('participant summary', resource.fetch)
        check_participant(row, room.account_sid, room.sid)
        if row.participant_sid != participant or row.call_sid != self.sid:
            raise UserError('The participant does not belong to this call.')
        lines = [ROOM_STATES.get(selected(row.processing_state, ROOM_STATES), 'Status unavailable')]
        lines.extend(streams(row.metrics, 'Participant'))
        audio = '\n'.join(lines[1:])
        for kind in ('hold', 'unhold', 'mute', 'unmute', 'coach'):
            events = obj(row.events).get(kind)
            if isinstance(events, list):
                lines.append('%s · %d' % (kind.title(), len(events)))
        self.write({'twilio_insights_member_quality': '\n'.join(lines), 'twilio_insights_member_audio': audio})
        compat.invalidate_recordset(self.call, ['twilio_iv_card'])
        return reload_form()


class Settings(models.Model):
    _inherit = 'connect.settings'

    def action_twilio_sync_conferences(self):
        start, end = self._insights_window()
        filters = search_filters(self.twilio_iv_room_filters, room=True)
        rows = read_pages(diagnostics(self.env).conferences, 'conference summaries',
                          created_after=start, created_before=end, status='completed', **filters)
        by_sid = {check_room(row, self.account_sid).conference_sid: row for row in rows}
        if len(rows) != len(by_sid):
            raise UserError('Overlapping conference results. Retry with a narrower window.')
        rooms = self.env['connect.twilio.conference'].search([
            ('account_sid', '=', self.account_sid), ('sid', 'in', list(by_sid)), ('ended_at', '!=', False)])
        total = sum(room._insights_room(by_sid[room.sid]) for room in rooms)
        self.write({'twilio_iv_room_filters': False, 'twilio_iv_sync_status':
                    '%s UTC · %d conferences checked · %d local summaries updated' % (
                        fields.Datetime.now(), len(rows), total)})
        return reload_form()
