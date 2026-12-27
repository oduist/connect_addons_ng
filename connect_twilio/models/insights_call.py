"""Per-leg Insights and a role-filtered call card (ADR-119)."""

from odoo.addons.connect.compat import check_access
import re
from collections import defaultdict
from datetime import timedelta

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.addons.connect.models.channel import CALL_END_STATUSES

from .catalog import check_review, review_values
from .insights_filters import CALL_TAGS, search_filters
from .insights_settings import ADMIN, diagnostics
from .insights_values import (
    ANNOTATIONS, DIRECTIONS, EDGES, QUALITY, TAGS, checked_call, event_line, metric_lines, selected, summary,
)
from .twilio_api import paid_request, read_pages, rejection, reload_form, request, require_admin, revision

PREFIX = 'twilio_iv_note'
FEEDBACK = {'twilio_iv_answer', 'twilio_iv_connectivity', 'twilio_iv_issues', 'twilio_iv_spam',
            'twilio_iv_score', 'twilio_iv_comment', 'twilio_iv_incident'}
SCORES = [(str(n), label) for n, label in enumerate(['Bad', 'Poor', 'Fair', 'Good', 'Excellent'], 1)]
TYPES = [('carrier', 'Carrier'), ('client', 'Client'), ('sip', 'SIP'), ('trunking', 'Trunking'),
         ('whatsapp', 'WhatsApp')]
DIRECTION = [('inbound', 'Inbound'), ('outbound_api', 'Outbound API'), ('outbound_dial', 'Outbound Dial'),
             ('trunking_originating', 'Trunking originating'), ('trunking_terminating', 'Trunking terminating')]


def annotation(row):
    if not row:
        return 'No annotation.', None
    issues = row.quality_issues or []
    if not isinstance(issues, list):
        raise UserError('Unknown annotation structure.')
    visible = [selected(row.answered_by, ('human', 'machine'), ''),
               ANNOTATIONS.get(selected(row.connectivity_issue, ANNOTATIONS))]
    visible.extend(QUALITY.get(selected(item, QUALITY)) for item in issues)
    if type(row.spam) is bool:
        visible.append('Spam' if row.spam else 'Not spam')
    if type(row.call_score) is int and 1 <= row.call_score <= 5:
        visible.append('Score %s/5' % row.call_score)
    if row.comment or row.incident:
        visible.append('Additional notes in Twilio')
    fingerprint = revision(row.answered_by, row.connectivity_issue, row.quality_issues, row.spam,
                           row.call_score, row.comment, row.incident)
    return ' · '.join(filter(None, visible)) or 'No reported issues.', fingerprint


class Channel(models.Model):
    _inherit = 'connect.channel'

    twilio_iv_quality = fields.Text('Call quality', readonly=True, groups=ADMIN, copy=False)
    twilio_iv_final = fields.Boolean('Complete summary', readonly=True, groups=ADMIN, copy=False)
    twilio_iv_at = fields.Datetime('Quality checked', readonly=True, groups=ADMIN, copy=False)
    twilio_iv_edge = fields.Selection(list(EDGES.items()), 'Measurement edge', groups=ADMIN, copy=False)
    twilio_iv_direction = fields.Selection(list(DIRECTIONS.items()), 'Stream direction', groups=ADMIN, copy=False)
    twilio_iv_events = fields.Text('Voice Insights events', groups=ADMIN, readonly=True, copy=False)
    twilio_iv_metrics = fields.Text('Voice Insights metrics', groups=ADMIN, readonly=True, copy=False)
    twilio_iv_samples_at = fields.Datetime('Samples checked', groups=ADMIN, readonly=True, copy=False)
    twilio_iv_annotation = fields.Char('Current annotation', groups=ADMIN, readonly=True, copy=False)
    twilio_iv_answer = fields.Selection([('human', 'Human'), ('machine', 'Machine')], 'Answered by (QA)',
                                        groups=ADMIN, copy=False)
    twilio_iv_connectivity = fields.Selection(list(ANNOTATIONS.items()), 'Connectivity', groups=ADMIN, copy=False)
    twilio_iv_issues = fields.Char('Quality issues', groups=ADMIN, copy=False,
        help='Comma-separated codes. Use no_quality_issue alone or one or more of low_volume, choppy_robotic, '
             'echo, dtmf, latency, owa and static_noise.')
    twilio_iv_spam = fields.Selection([('yes', 'Spam'), ('no', 'Not spam')], 'Spam feedback', groups=ADMIN, copy=False)
    twilio_iv_score = fields.Selection(SCORES, 'Experience score', groups=ADMIN, copy=False)
    twilio_iv_comment = fields.Char('Non-personal comment', groups=ADMIN, copy=False)
    twilio_iv_incident = fields.Char('Internal ticket code', groups=ADMIN, copy=False)
    twilio_iv_note_revision = fields.Char(groups=ADMIN, readonly=True, copy=False)
    twilio_iv_note_preview = fields.Text('Annotation preview', groups=ADMIN, readonly=True, copy=False)
    twilio_iv_note_reviewer = fields.Many2one('res.users', groups=ADMIN, readonly=True, copy=False)
    twilio_iv_note_checked = fields.Datetime(groups=ADMIN, readonly=True, copy=False)
    twilio_iv_available = fields.Boolean(compute='_compute_insights_access', groups=ADMIN)
    twilio_iv_can_annotate = fields.Boolean(compute='_compute_insights_access', groups=ADMIN)

    @api.depends('twilio_log_deleted_at', 'twilio_history_available')
    def _compute_insights_access(self):
        settings = self.env['connect.settings']
        enabled = settings.get_param('twilio_insights_enabled')
        notes = settings.get_param('twilio_insights_annotations')
        for leg in self:
            leg.twilio_iv_available = enabled and leg.twilio_history_available and not leg.twilio_log_deleted_at
            leg.twilio_iv_can_annotate = leg.twilio_iv_available and notes

    def write(self, vals):
        if any(k.startswith('twilio_iv_') and k not in FEEDBACK | {'twilio_iv_edge', 'twilio_iv_direction'}
               for k in vals):
            raise AccessError('Refresh Voice Insights to change measured results.')
        if FEEDBACK.intersection(vals):
            vals = dict(vals, **review_values(self, PREFIX, False, False))
        if {'twilio_iv_edge', 'twilio_iv_direction'}.intersection(vals):
            vals = dict(vals, twilio_iv_samples_at=False, twilio_iv_metrics=False, twilio_iv_events=False)
        if {'sid', 'twilio_account_sid', 'call'}.intersection(vals):
            for leg in self.sudo():
                if ((leg.twilio_iv_at or leg.twilio_iv_samples_at or leg.twilio_iv_annotation)
                        and (vals.get('sid', leg.sid) != leg.sid or vals.get('call', leg.call.id) != leg.call.id
                             or vals.get('twilio_account_sid', leg.twilio_account_sid) != leg.twilio_account_sid)):
                    raise ValidationError('A measured call leg cannot be reassigned.')
        return super().write(vals)

    def _insights_scope(self):
        self._twilio_admin_leg(ended=True)
        if self.twilio_log_deleted_at:
            raise UserError('The Twilio call log was deleted.')
        return diagnostics(self.env).calls(self.sid)

    def _insights_summary(self, result):
        checked_call(result, self.twilio_account_sid, self.sid)
        line = summary(result)
        if self.twilio_iv_final and result.processing_state == 'partial':
            return False
        return super().write({'twilio_iv_quality': line, 'twilio_iv_final': result.processing_state == 'complete',
                              'twilio_iv_at': fields.Datetime.now()})

    def action_twilio_quality(self):
        call = self._insights_scope()
        if request('Insights call', call.fetch).sid != self.sid:
            raise UserError('Unexpected Voice Insights call.')
        self._insights_summary(request('call summary', call.summary().fetch, processing_state='all'))
        return reload_form()

    def action_twilio_samples(self):
        call = self._insights_scope()
        filters = {'edge': self.twilio_iv_edge} if self.twilio_iv_edge else {}
        events = read_pages(call.events, 'Insights events', page_size=500, max_items=10000, **filters)
        if self.twilio_iv_direction:
            filters['direction'] = self.twilio_iv_direction
        metrics = read_pages(call.metrics, 'Insights metrics', page_size=500, max_items=10000, **filters)
        for row in events + metrics:
            checked_call(row, self.twilio_account_sid, self.sid)
        lines = [event_line(row) for row in events[:200]]
        if len(events) > 200:
            lines.append('Showing the first 200 of %d events.' % len(events))
        super().write({'twilio_iv_events': '\n'.join(lines) or 'No events returned.',
                       'twilio_iv_metrics': metric_lines(metrics), 'twilio_iv_samples_at': fields.Datetime.now()})
        return reload_form()

    def _insights_feedback(self):
        data = {}
        if self.twilio_iv_answer:
            data['answered_by'] = self.twilio_iv_answer
        if self.twilio_iv_connectivity:
            data['connectivity_issue'] = self.twilio_iv_connectivity
        if self.twilio_iv_score:
            data['call_score'] = int(self.twilio_iv_score)
        if self.twilio_iv_spam:
            data['spam'] = self.twilio_iv_spam == 'yes'
        if self.twilio_iv_issues:
            codes = [k.strip() for k in self.twilio_iv_issues.split(',')]
            if (not set(codes).issubset(QUALITY) or len(set(codes)) != len(codes)
                    or 'no_quality_issue' in codes and len(codes) != 1):
                raise ValidationError('Use valid quality codes. Use no_quality_issue on its own.')
            data['quality_issues'] = ','.join(codes)
        if self.twilio_iv_comment:
            comment = self.twilio_iv_comment.strip()
            if (not 1 <= len(comment) <= 100 or not comment.isprintable()
                    or re.search(r'@|://|\d(?:[\s()+.-]*\d){5}', comment)):
                raise ValidationError('Use a short comment without personal information, URLs or phone numbers.')
            data['comment'] = comment
        if self.twilio_iv_incident:
            if not re.fullmatch(r'[A-Za-z][A-Za-z0-9._-]{0,99}', self.twilio_iv_incident):
                raise ValidationError('Use a non-personal ticket code starting with a letter.')
            data['incident'] = self.twilio_iv_incident
        return data

    def _insights_note_plan(self):
        resource = self._insights_scope().annotation()
        data = self._insights_feedback()
        row = request('call annotation', resource.fetch, allow_missing=True)
        if row:
            checked_call(row, self.twilio_account_sid, self.sid)
        label, previous = annotation(row)
        digest = revision(self.id, self.twilio_account_sid, self.sid, previous, data)
        return resource, data, label, digest

    def action_twilio_review_annotation(self):
        _, data, label, digest = self._insights_note_plan()
        preview = '\n'.join('%s · %s' % (k, v) for k, v in data.items())
        super().write(dict(review_values(self, PREFIX, digest if data else False, preview or False),
                           twilio_iv_annotation=label))
        return reload_form()

    def action_twilio_annotate(self):
        check_review(self, PREFIX)
        if not self.env['connect.settings'].get_param('twilio_insights_annotations'):
            raise AccessError('Call annotation changes are disabled.')
        resource, data, _, digest = self._insights_note_plan()
        if not data or digest != self.twilio_iv_note_revision:
            raise UserError('Review the updated annotation again.')

        def submit():
            row = request('annotation update', resource.update, **data)
            checked_call(row, self.twilio_account_sid, self.sid)
            for key, value in data.items():
                actual = getattr(row, key)
                if key == 'quality_issues':
                    matches = isinstance(actual, list) and sorted(actual) == sorted(value.split(','))
                else:
                    matches = actual == value
                if not matches:
                    raise UserError('Check the annotation in Twilio.')
            return {'label': annotation(row)[0]}

        try:
            label = paid_request(self.env, 'InsightAnnotation', digest, data, submit)['label']
        except UserError as exc:
            if rejection(exc):
                raise UserError('Twilio rejected the annotation (%s). Nothing was changed. Correct it and review it again.'
                                % rejection(exc)) from None
            label = 'Update unconfirmed. Read the annotation before submitting again.'
        super().write(dict(review_values(self, PREFIX, False, False), **dict.fromkeys(FEEDBACK, False),
                           twilio_iv_annotation=label))
        return reload_form()


class Call(models.Model):
    _inherit = 'connect.call'

    twilio_iv_card = fields.Text('Voice quality', compute='_compute_insights_card', groups='connect.group_user')

    twilio_iv_can_refresh = fields.Boolean(compute='_compute_insights_refresh', groups=ADMIN)

    @api.depends('channels.twilio_history_available', 'channels.twilio_log_deleted_at')
    def _compute_insights_refresh(self):
        for call in self:
            call.twilio_iv_can_refresh = bool(call._twilio_root().twilio_iv_available)

    @api.depends_context('uid', 'company')
    @api.depends('channels.twilio_iv_at', 'channels.twilio_iv_quality', 'channels.call',
                 'channels.twilio_insights_member_audio', 'channels.twilio_member_user')
    def _compute_insights_card(self):
        # Apply the employee's channel and conference rules before reading
        # the allowlisted text. No raw SID, address or event detail is exposed.
        summaries = defaultdict(list)
        account = self.env['connect.settings'].get_param('account_sid')
        if account and self.ids:
            legs = self.env['connect.channel'].search([('call', 'in', self.ids)], order='id')
            for leg in legs.sudo():
                if leg.twilio_account_sid != account:
                    continue
                audio = leg.twilio_insights_member_audio if leg.twilio_member_user.id == self.env.uid else False
                metrics = '\n'.join(filter(None, (leg.twilio_iv_quality, audio)))
                if metrics:
                    lines = summaries[leg.call.id]
                    lines.append('Connection %d · %s' % (len(lines) + 1, metrics))
            rooms = self.env['connect.twilio.conference'].search([('call_id', 'in', self.ids)])
            for room in rooms.sudo():
                if room.account_sid == account and room.twilio_iv_room:
                    summaries[room.call_id.id].append('Conference · ' + room.twilio_iv_room)
        for call in self:
            call.twilio_iv_card = '\n\n'.join(summaries[call.id]) or False

    def action_twilio_call_quality(self):
        require_admin(self)
        self._twilio_action_root().with_env(self.env).action_twilio_quality()
        return reload_form()


class Settings(models.Model):
    _inherit = 'connect.settings'

    twilio_iv_start = fields.Datetime('Start of search', groups=ADMIN)
    twilio_iv_end = fields.Datetime('End of search', groups=ADMIN)
    twilio_iv_kind = fields.Selection(TYPES, 'Call type', groups=ADMIN)
    twilio_iv_route = fields.Selection(DIRECTION, 'Direction', groups=ADMIN)
    twilio_iv_tag = fields.Selection([(k, TAGS[k]) for k in CALL_TAGS], 'Quality tag', groups=ADMIN)
    twilio_iv_call_filters = fields.Text('Additional call filters', groups=ADMIN, copy=False)
    twilio_iv_room_filters = fields.Text('Additional conference filters', groups=ADMIN, copy=False)
    twilio_iv_sync_status = fields.Char('Last summary refresh', groups=ADMIN, readonly=True, copy=False)

    def _insights_window(self):
        require_admin(self)
        self.ensure_one()
        end = self.twilio_iv_end or fields.Datetime.now()
        start = self.twilio_iv_start or end - timedelta(hours=4)
        if start >= end or end > fields.Datetime.now() or end - start > timedelta(days=30):
            raise ValidationError('Choose an elapsed time window of up to 30 days.')
        return start.isoformat() + 'Z', end.isoformat() + 'Z'

    def action_twilio_sync_quality(self):
        start, end = self._insights_window()
        inputs = {'start_time': start, 'end_time': end,
                  'sort_by': 'start_time', 'processing_state': 'all'}
        inputs.update(search_filters(self.twilio_iv_call_filters))
        if self.twilio_iv_tag:
            # HasTag is a boolean. Twilio selects calls with any tag.
            inputs['has_tag'] = True
        for key, value in [('call_type', self.twilio_iv_kind), ('direction', self.twilio_iv_route)]:
            if value:
                inputs[key] = value
        rows = read_pages(diagnostics(self.env).call_summaries, 'call summaries', **inputs)
        by_sid = {checked_call(row, self.account_sid).call_sid: row for row in rows}
        if len(rows) != len(by_sid):
            raise UserError('Overlapping summary pages. Retry with a narrower window.')
        if self.twilio_iv_tag:
            by_sid = {sid: row for sid, row in by_sid.items()
                      if isinstance(row.tags, list) and self.twilio_iv_tag in row.tags}
        legs = self.env['connect.channel'].search([
            ('sid', 'in', list(by_sid)), ('twilio_account_sid', '=', self.account_sid),
            ('call', '!=', False), ('status', 'in', list(CALL_END_STATUSES)),
            ('twilio_log_deleted_at', '=', False)])
        if len(legs) != len(set(legs.mapped('sid'))):
            raise UserError('Multiple local channels match a Voice Insights call.')
        total = 0
        for leg in legs:
            check_access(leg.call, 'read')
            if leg._insights_summary(by_sid[leg.sid]):
                total += 1
        self.write({'twilio_iv_call_filters': False, 'twilio_iv_sync_status':
                    '%s UTC · %d summaries checked · %d local connections updated' % (
                        fields.Datetime.now(), len(rows), total)})
        return reload_form()
