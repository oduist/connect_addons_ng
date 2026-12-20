"""One authorized Telnyx Scheduled Event and its provider retry history."""
from datetime import datetime, timezone
import logging
import re
import uuid

from odoo import api, fields, models, release
from odoo.exceptions import AccessError, UserError, ValidationError
if release.version_info[0] >= 19:
    from odoo.models import Constraint

from .ai_results import IDENTIFIER
from .flow_graph import E164


_logger = logging.getLogger(__name__)
ADMIN = 'connect.group_admin'
MODEL = 'connect.telnyx.scheduled_call'
EVENT_STATES = ('pending', 'in_progress', 'completed', 'failed')
ATTEMPT_END = {'busy', 'canceled', 'no-answer', 'completed', 'failed'}
CONTROL = re.compile(r'[a-zA-Z0-9._:+/=-]{1,512}')
CONFIG = {'name', 'channel', 'to_number', 'assistant_id', 'caller_id', 'text',
          'scheduled_at', 'retries', 'retry_seconds', 'company_id', 'permission_confirmed'}
LOCAL = {'user_id', 'note', 'reconcile_sid'}


def _utc(value):
    try:
        dt = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if dt.tzinfo:
            return dt.astimezone(timezone.utc).replace(tzinfo=None, microsecond=0)
    except (AttributeError, TypeError, ValueError, OverflowError):
        pass
    raise ValidationError('The scheduled event has no valid timestamp with a time zone.')


def _identifier(value):
    if not isinstance(value, str) or not IDENTIFIER.fullmatch(value):
        raise ValidationError('Missing or invalid Telnyx identifier.')
    return value


class ScheduledCall(models.Model):
    _name = MODEL
    _description = 'Scheduled Telnyx assistant call or SMS'
    _order = 'scheduled_at, id'

    can_configure = fields.Boolean(compute='_compute_can_configure')
    name = fields.Char('Purpose', required=True)
    company_id = fields.Many2one('res.company', required=True, index=True, default=lambda self: self.env.company)
    user_id = fields.Many2one('res.users', string='Assigned to', required=True, index=True, ondelete='restrict')
    assistant_id = fields.Many2one('connect.telnyx.ai_assistant', required=True, ondelete='restrict')
    caller_id = fields.Many2one('connect.telnyx.outgoing_callerid', required=True, ondelete='restrict')
    channel = fields.Selection([('phone_call', 'AI phone call'), ('sms_chat', 'Assistant SMS')],
                               required=True, default='phone_call')
    to_number = fields.Char('Recipient', required=True)
    text = fields.Text('SMS body')
    permission_confirmed = fields.Boolean('Recipient agreed to this outreach', copy=False)
    scheduled_at = fields.Datetime('Send at', required=True, index=True)
    retries = fields.Integer('Additional call attempts', default=0)
    retry_seconds = fields.Integer('Seconds between attempts', default=300)
    note = fields.Text('Operator notes')
    state = fields.Selection([
        ('draft', 'Draft'), ('pending', 'Scheduled'), ('in_progress', 'In progress'),
        ('completed', 'Completed'), ('failed', 'Failed'), ('canceled', 'Canceled'),
        ('review', 'Check in Telnyx'),
    ], required=True, default='draft', readonly=True, index=True, copy=False)
    request_key = fields.Char(readonly=True, copy=False, groups=ADMIN)
    assistant_sid = fields.Char(readonly=True, copy=False, groups=ADMIN)
    sms_profile_sid = fields.Char(readonly=True, copy=False, groups=ADMIN, index=True)
    sms_revoked = fields.Boolean('SMS permission withdrawn', readonly=True, copy=False)
    sender = fields.Char('Scheduled sender', readonly=True, copy=False)
    event_sid = fields.Char('Telnyx event', readonly=True, copy=False, index=True, groups=ADMIN)
    prior_sid = fields.Char('Last replaced event', readonly=True, copy=False, groups=ADMIN)
    reconcile_sid = fields.Char('Event ID to check', copy=False, groups=ADMIN)
    cancel_uncertain = fields.Boolean(readonly=True, copy=False, groups=ADMIN)
    next_attempt_at = fields.Datetime(readonly=True, copy=False, index=True)
    checked_at = fields.Datetime('Last checked', readonly=True, copy=False)
    history = fields.Text('Provider attempts (UTC)', readonly=True, copy=False)
    attempt_count = fields.Integer(readonly=True, copy=False)
    call_ids = fields.Many2many('connect.call', string='Call history', readonly=True, copy=False, groups=ADMIN)
    conversation_sid = fields.Char('Conversation', readonly=True, copy=False, groups=ADMIN)

    if release.version_info[0] >= 19:
        _single_event = Constraint('UNIQUE(event_sid)', 'This event is already linked.')
    else:
        _sql_constraints = [('single_event', 'UNIQUE(event_sid)', 'This event is already linked.')]

    @api.depends_context('uid')
    def _compute_can_configure(self):
        for rec in self:
            rec.can_configure = self.env.su or self.env.user.has_group(ADMIN)

    @api.onchange('channel')
    def _onchange_channel(self):
        if self.channel == 'sms_chat':
            self.retries = 0

    @api.constrains('user_id', 'company_id')
    def _check_operator(self):
        for rec in self:
            user = rec.user_id.sudo()
            if (not user.active or user.share or rec.company_id not in user.company_ids
                    or not (user.has_group('connect.group_user') or user.has_group(ADMIN))):
                raise ValidationError('Choose an active Connect user in this company.')

    @api.constrains('to_number', 'channel', 'text', 'retries', 'retry_seconds')
    def _check_inputs(self):
        for rec in self:
            if not E164.fullmatch(rec.to_number or ''):
                raise ValidationError('Enter an E.164 recipient number with a leading +.')
            if rec.channel == 'sms_chat':
                if rec.retries or not (rec.text or '').strip():
                    raise ValidationError('An assistant SMS needs text and cannot be retried.')
            elif not 0 <= rec.retries <= 10 or (rec.retries and not 60 <= rec.retry_seconds <= 86400):
                raise ValidationError('Use 0–10 retries and an interval of 60–86400 seconds.')

    @api.model_create_multi
    def create(self, vals_list):
        # Override context defaults as well as direct RPC input for all provider-owned fields.
        clean = []
        for vals in vals_list:
            if set(vals) - CONFIG - LOCAL:
                raise AccessError('Provider event data cannot be set manually.')
            clean.append(dict(vals, state='draft', request_key=uuid.uuid4().hex,
                              event_sid=False, assistant_sid=False, sender=False, prior_sid=False,
                              sms_profile_sid=False, sms_revoked=False,
                              reconcile_sid=False, cancel_uncertain=False, next_attempt_at=False,
                              checked_at=False, history=False, attempt_count=0, call_ids=False,
                              conversation_sid=False))
        return super().create(clean)

    def write(self, vals):
        if set(vals) - CONFIG - LOCAL:
            raise AccessError('Use the scheduled event actions to update provider data.')
        if (not self.env.su and not self.env.user.has_group(ADMIN)
                and set(vals) - {'scheduled_at', 'note'}):
            raise AccessError('Employees can only process assigned events and change their time.')
        if CONFIG.intersection(vals) and any(rec.state != 'draft' for rec in self):
            raise UserError('Prepare a new time before changing a submitted event.')
        if {'to_number', 'caller_id', 'assistant_id', 'channel', 'text', 'company_id', 'retries'}.intersection(vals):
            vals = dict(vals, permission_confirmed=vals.get('permission_confirmed', False))
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _keep_live_events(self):
        if any(rec.state in ('pending', 'in_progress', 'review') for rec in self):
            raise UserError('Resolve the remote event before deleting its local record.')

    def _lock_event(self, states):
        self.ensure_one()
        self.check_access('write')
        self.flush_recordset()
        self.env.cr.execute('SELECT id FROM connect_telnyx_scheduled_call WHERE id=%s FOR UPDATE', [self.id])
        if not self.env.cr.fetchone():
            raise UserError('This event no longer exists.')
        self.invalidate_recordset()
        self.check_access('write')
        if self.state not in states:
            raise UserError('This action is unavailable in the current event state.')
        self.env['connect.settings'].sudo()._telnyx_check_binding()
        return self.with_context({}, allowed_company_ids=[self.company_id.id]).sudo()

    def _path(self, event=False):
        base = 'ai/assistants/%s/scheduled_events' % _identifier(self.assistant_sid)
        return base + '/' + _identifier(event) if event else base

    def _payload(self):
        values = {
            'telnyx_agent_target': self.sender,
            'telnyx_end_user_target': self.to_number,
            'telnyx_conversation_channel': self.channel,
            'scheduled_at_fixed_datetime': self.scheduled_at.isoformat() + 'Z',
            'conversation_metadata': {'connect_event': self.request_key},
        }
        if self.channel == 'sms_chat':
            values['text'] = self.text.strip()
        elif self.retries:
            values.update(max_retries_client_errors=self.retries, retry_interval_secs=self.retry_seconds)
        return values

    def _validate_remote(self, response, event=False, recover=False):
        data = self.assistant_id._unwrap(response)
        if (not isinstance(data, dict) or data.get('assistant_id') != self.assistant_sid
                or data.get('telnyx_conversation_channel') != self.channel
                or data.get('telnyx_agent_target') != self.sender
                or data.get('telnyx_end_user_target') != self.to_number
                or data.get('status') not in EVENT_STATES
                or (event and data.get('scheduled_event_id') != event)):
            raise ValidationError('Telnyx returned an event with a different identity or status.')
        _identifier(data.get('scheduled_event_id'))
        metadata = data.get('conversation_metadata') or {}
        if (not isinstance(metadata, dict) or (recover or 'connect_event' in metadata)
                and metadata.get('connect_event') != self.request_key):
            raise ValidationError('The event does not match the submission key.')
        return data

    def _link_attempt(self, sid, status, duration, conversation):
        # Only a final call with a provider ID belongs in the shared ledger.
        channels = self.env['connect.channel'].search([('sid', '=', sid)], limit=2)
        if channels:
            if len(channels) != 1 or not channels.call:
                return False
            call = channels.call
            if (call.company_id != self.company_id or call.caller != self.sender
                    or call.called != self.to_number or call.direction != 'outgoing'
                    or call.telnyx_ai_assistant != self.assistant_id):
                return False
            return call.id
        if conversation and self.env['connect.call'].search_count(
                [('telnyx_ai_conversation_id', '=', conversation)], limit=1):
            return False
        common = dict(caller=self.sender, called=self.to_number, status=status, duration=duration)
        call = self.env['connect.call'].create(dict(
            common, direction='outgoing', routing_company_id=self.company_id.id, telnyx_logged=True,
            telnyx_ai_assistant=self.assistant_id.id, telnyx_ai_conversation_id=conversation,
            scheduled_datetime=self.scheduled_at))
        self.env['connect.channel'].create(dict(
            common, call=call.id, sid=sid, technical_direction='outbound-api',
            telnyx_origin_company_id=self.company_id.id))
        return call.id

    def _store_remote(self, data):
        attempts = data.get('call_attempts') or []
        if not isinstance(attempts, list) or len(attempts) > 11 or (attempts and self.channel != 'phone_call'):
            raise ValidationError('Invalid Telnyx attempt list.')
        next_at = _utc(data.get('scheduled_at_fixed_datetime'))
        if len(attempts) < self.attempt_count:
            raise ValidationError('Telnyx returned a shorter attempt history.')
        conversation = _identifier(data['conversation_id']) if data.get('conversation_id') else False
        lines, seen, links = [], set(), []
        for item in attempts:
            if not isinstance(item, dict):
                raise ValidationError('Unexpected attempt data.')
            count = item.get('attempt_number')
            status = item.get('call_status')
            duration = item.get('call_duration') or 0
            if (type(count) is not int or count < 1 or count in seen or type(duration) is not int
                    or duration < 0 or status not in (*ATTEMPT_END, 'ringing', 'in-progress')):
                raise ValidationError('Invalid attempt number, duration or status.')
            seen.add(count)
            at = _utc(item.get('attempted_at'))
            lines.append('#%s  %s  %s  (%s s)' % (count, at, status, duration))
            sid = item.get('telnyx_call_control_id')
            if status in ATTEMPT_END and isinstance(sid, str) and CONTROL.fullmatch(sid):
                link = self._link_attempt(sid, status, duration, conversation if status == 'completed' else False)
                if link:
                    links.append((4, link))
        super().write({
            'event_sid': data['scheduled_event_id'], 'state': data['status'],
            'next_attempt_at': next_at if data['status'] == 'pending' else False,
            'history': '\n'.join(lines), 'attempt_count': len(lines), 'call_ids': links,
            'checked_at': fields.Datetime.now(), 'conversation_sid': conversation,
            'cancel_uncertain': False, 'reconcile_sid': False,
        })

    def _review(self, cancel=False):
        super().write({'state': 'review', 'cancel_uncertain': cancel})
        return True

    def action_submit(self):
        row = self._lock_event({'draft'})
        row._check_operator()
        row._check_inputs()
        if not row.permission_confirmed or row.scheduled_at <= fields.Datetime.now():
            raise ValidationError('Confirm permission and choose a future date and time.')
        if not E164.fullmatch(row.caller_id.number or ''):
            raise ValidationError('Choose a valid outgoing number.')
        number = self.env['connect.telnyx.number'].sudo().search(
            [('phone_number', '=', row.caller_id.number)], limit=1)
        if number.routing_company_id and number.routing_company_id != row.company_id:
            raise ValidationError('This outgoing number belongs to another company.')
        profile = False
        if row.channel == 'sms_chat':
            if row.env['connect.telnyx.sms.profile']._current()._blocked_automation():
                raise UserError('Scheduled SMS requires a verified profile with visible incoming numbers.')
            profile = row.env['connect.telnyx.sms.consent']._check_send(row.to_number, row.caller_id.number)
        super(ScheduledCall, row).write({'assistant_sid': _identifier(row.assistant_id.sid),
                                         'sms_profile_sid': profile,
                                         'sender': row.caller_id.number})
        try:
            with self.env.cr.savepoint():
                result = row.env['connect.settings']._telnyx_api_request(
                    'POST', row._path(), payload=row._payload(), idempotency_key=row.request_key)
                row._store_remote(row._validate_remote(result))
        except (UserError, ValueError, TypeError):
            return row._review()
        return True

    def _read_event(self, event, recover=False):
        response = self.env['connect.settings']._telnyx_api_request('GET', self._path(event), timeout=6)
        return self._validate_remote(response, event, recover)

    def action_refresh(self):
        row = self._lock_event({'pending', 'in_progress'})
        row._store_remote(row._read_event(row.event_sid))
        return True

    def action_reconcile(self):
        if not self.env.su and not self.env.user.has_group(ADMIN):
            raise AccessError('Only administrators can reconcile an uncertain remote event.')
        row = self._lock_event({'review'})
        sid = _identifier(row.event_sid or row.reconcile_sid)
        response = row.env['connect.settings']._telnyx_api_request(
            'GET', row._path(sid), allow_missing=row.cancel_uncertain)
        if response is None and row.cancel_uncertain:
            super(ScheduledCall, row).write({'state': 'canceled', 'cancel_uncertain': False})
        else:
            row._store_remote(row._validate_remote(response, sid, recover=not row.event_sid))
        return True

    def _cancel_event(self, move):
        row = self._lock_event({'pending'})
        if move and row.sms_revoked:
            raise UserError('This SMS was revoked. Do not reschedule it.')
        current = row._read_event(row.event_sid)
        if current['status'] != 'pending' or _utc(current.get('scheduled_at_fixed_datetime')) <= fields.Datetime.now():
            raise UserError('Dispatch may have started. Refresh this event before proceeding.')
        if move and (row.attempt_count or current.get('call_attempts') or current.get('retry_count')):
            raise UserError('A retry cannot be moved to a new event. Cancel remaining attempts instead.')
        row._store_remote(current)
        try:
            row.env['connect.settings']._telnyx_api_request('DELETE', row._path(row.event_sid))
        except UserError:
            return row._review(cancel=True)
        vals = {'state': 'canceled', 'next_attempt_at': False}
        if move:
            vals.update(state='draft', prior_sid=row.event_sid, event_sid=False,
                        request_key=uuid.uuid4().hex, assistant_sid=False, sender=False)
        super(ScheduledCall, row).write(vals)
        return True

    def action_cancel(self):
        return self._cancel_event(False)

    def action_prepare_move(self):
        return self._cancel_event(True)

    @api.model
    def _revoke_sms(self, event):
        rows = self.sudo().search([
            ('channel', '=', 'sms_chat'), ('to_number', '=', event.recipient),
            ('state', 'in', ('pending', 'review', 'draft')), ('sms_revoked', '=', False),
            '|', ('sms_profile_sid', '=', event.profile_sid), ('sms_profile_sid', '=', False)])
        for row in rows:
            profile = row.sms_profile_sid or event._profile_for(row.sender or row.caller_id.number)
            if profile == event.profile_sid:
                super(ScheduledCall, row).write({
                    'permission_confirmed': False, 'sms_revoked': row.state != 'draft'})

    @api.model
    def _cancel_revoked_sms(self, limit):
        rows = self.sudo().search([('state', '=', 'pending'), ('channel', '=', 'sms_chat'),
                                   ('sms_revoked', '=', True)], limit=limit)
        for row in rows:
            try:
                with self.env.cr.savepoint():
                    row._cancel_event(False)
            except UserError:
                row._review()

    @api.model
    def _sync_due(self, limit=8):
        if not self.env.su and not self.env.user.has_group(ADMIN):
            return
        self._cancel_revoked_sms(limit)
        rows = self.sudo().search([
            '|', ('state', '=', 'in_progress'),
            '&', ('state', '=', 'pending'), ('next_attempt_at', '<=', fields.Datetime.now()),
        ], order='checked_at, id', limit=limit)
        for row in rows:
            try:
                with self.env.cr.savepoint():
                    row.action_refresh()
            except Exception:
                _logger.warning('Unable to check scheduled Telnyx event %s', row.id)
                super(ScheduledCall, row).write({'checked_at': fields.Datetime.now()})
