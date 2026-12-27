"""One authorized Telnyx Scheduled Event and its provider retry history."""
from odoo.addons.connect import compat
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
from .utils import has_errors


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


class EventUnavailable(ValidationError):
    """The provider state could not be read, so no command was sent."""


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
    permission_at = fields.Datetime(readonly=True, copy=False)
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
    retry_conflict = fields.Boolean('Check retry policy', readonly=True, copy=False)
    attempt_receipts = compat.Json(readonly=True, copy=False, groups=ADMIN)
    recording_policy = fields.Char(readonly=True, copy=False, groups=ADMIN)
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
                              permission_at=fields.Datetime.now() if vals.get('permission_confirmed') else False,
                              budget_amount=0.0, budget_month=False,
                              event_sid=False, assistant_sid=False, sender=False, prior_sid=False,
                              sms_profile_sid=False, sms_revoked=False,
                              reconcile_sid=False, cancel_uncertain=False, next_attempt_at=False,
                              checked_at=False, history=False, attempt_count=0, retry_conflict=False, call_ids=False,
                              conversation_sid=False, attempt_receipts=False, recording_policy=False))
        return super().create(clean)

    def write(self, vals):
        if set(vals) - CONFIG - LOCAL:
            raise AccessError('Use the scheduled event actions to update provider data.')
        if (not self.env.su and not self.env.user.has_group(ADMIN)
                and set(vals) - {'scheduled_at', 'note'}):
            raise AccessError('Employees can only process assigned events and change their time.')
        if CONFIG.intersection(vals) and any(rec.state != 'draft' for rec in self):
            raise UserError('Prepare a new time before changing a submitted event.')
        if (CONFIG - {'name', 'scheduled_at', 'permission_confirmed'}).intersection(vals):
            vals = dict(vals, permission_confirmed=vals.get('permission_confirmed', False))
        if 'permission_confirmed' in vals:
            vals = dict(vals, permission_at=fields.Datetime.now() if vals['permission_confirmed'] else False)
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _keep_live_events(self):
        if any(rec.state in ('pending', 'in_progress', 'review') for rec in self):
            raise UserError('Resolve the remote event before deleting its local record.')

    def _lock_event(self, states):
        self.ensure_one()
        compat.check_access(self, 'write')
        self.flush()
        self.env.cr.execute('SELECT id FROM connect_telnyx_scheduled_call WHERE id=%s FOR UPDATE', [self.id])
        if not self.env.cr.fetchone():
            raise UserError('This event no longer exists.')
        compat.invalidate_recordset(self)
        compat.check_access(self, 'write')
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

    def _link_attempt(self, sid, status, duration, conversation, attempted_at):
        # Only a final call with a provider ID belongs in the shared ledger.
        channels = self.env['connect.channel'].search([('sid', '=', sid)], limit=2)
        if channels:
            if len(channels) != 1 or not channels.call:
                raise ValidationError('The attempt does not identify a unique call.')
            call = channels.call
            if (call.company_id != self.company_id or call.caller != self.sender
                    or call.called != self.to_number or call.direction != 'outgoing'
                    or call.telnyx_ai_assistant != self.assistant_id or call.status != status
                    or channels.status != status or channels.technical_direction != 'outbound-api'
                    or (call.telnyx_attempt_at and call.telnyx_attempt_at != attempted_at)
                    or (call.scheduled_datetime and call.scheduled_datetime != self.scheduled_at)
                    or (conversation and not call._telnyx_accepts_conversation(conversation))
                    or compat.search_count(self, [('id', '!=', self.id), ('call_ids', 'in', [call.id])], limit=1)):
                raise ValidationError('The attempt conflicts with an existing call.')
            updates = {}
            if call.started_at != attempted_at:
                updates['started_at'] = attempted_at
            if not call.telnyx_attempt_at:
                updates['telnyx_attempt_at'] = attempted_at
            if conversation and not call.telnyx_ai_conversation_id:
                updates['telnyx_ai_conversation_id'] = conversation
            if self.recording_policy and not call.telnyx_ai_redaction:
                updates['telnyx_ai_redaction'] = self.recording_policy
            if duration and not call.duration and call in self.call_ids:
                updates['duration'] = duration
                if not channels.duration:
                    channels.duration = duration
            if updates:
                call.write(updates)
            return call.id
        if conversation and compat.search_count(self.env['connect.call'],
                [('telnyx_ai_conversation_id', '=', conversation)], limit=1):
            raise ValidationError('This conversation already belongs to another call.')
        common = dict(caller=self.sender, called=self.to_number, status=status, duration=duration)
        call = self.env['connect.call'].create(dict(
            common, direction='outgoing', routing_company_id=self.company_id.id, telnyx_logged=True,
            telnyx_ai_assistant=self.assistant_id.id, telnyx_ai_conversation_id=conversation,
            telnyx_ai_redaction=self.recording_policy, scheduled_datetime=self.scheduled_at,
            telnyx_attempt_at=attempted_at, started_at=attempted_at))
        channel = self.env['connect.channel'].create(dict(
            common, call=call.id, sid=sid, technical_direction='outbound-api',
            telnyx_origin_company_id=self.company_id.id))
        # A scheduled attempt may never receive a TeXML completion callback.
        call._mark_cost(channel)
        return call.id

    def _attempts(self, attempts):
        if attempts is None:
            attempts = []
        if (not isinstance(attempts, list) or len(attempts) > self.retries + 1
                or (attempts and self.channel != 'phone_call')):
            raise ValidationError('Invalid Telnyx attempt list.')
        if len(attempts) < self.attempt_count:
            raise ValidationError('Telnyx returned a shorter attempt history.')
        previous = self.attempt_receipts or {}
        receipts, seen = {}, set()
        for item in attempts:
            if not isinstance(item, dict):
                raise ValidationError('Unexpected attempt data.')
            count = item.get('attempt_number')
            status = item.get('call_status')
            duration = item.get('call_duration')
            if (type(count) is not int or not 1 <= count <= len(attempts) or str(count) in receipts
                    or (duration is not None and (type(duration) is not int or not 0 <= duration < 2**31))
                    or status not in (*ATTEMPT_END, 'ringing', 'in-progress')):
                raise ValidationError('Invalid attempt number, duration or status.')
            prior = previous.get(str(count), {})
            at = fields.Datetime.to_string(_utc(item.get('attempted_at')))
            sid = item.get('telnyx_call_control_id') or prior.get('sid')
            if (sid and (not isinstance(sid, str) or not CONTROL.fullmatch(sid) or sid in seen)
                    or prior.get('sid') and prior['sid'] != sid
                    or prior and prior['at'] != at
                    or prior.get('status') in ATTEMPT_END and prior['status'] != status
                    or count < len(attempts) and (status == 'completed' or status not in ATTEMPT_END)):
                raise ValidationError('The provider returned conflicting attempts.')
            if sid:
                seen.add(sid)
            if prior.get('status') in ATTEMPT_END and prior.get('duration'):
                if duration and duration != prior['duration']:
                    raise ValidationError('An earlier call duration changed.')
                duration = prior['duration']
            receipts[str(count)] = dict(sid=sid, at=at, status=status, duration=duration or 0)
        return receipts

    def _retry_conflict(self, data):
        # Optional response fields may be absent on a later or partial read.
        if self.channel != 'phone_call':
            return False
        expected = {'max_retries_client_errors': self.retries}
        if self.retries:
            expected['retry_interval_secs'] = self.retry_seconds
        return self.retry_conflict or any(
            name in data and (type(data[name]) is not int or data[name] != value)
            for name, value in expected.items())

    def _store_remote(self, data, cancel=False):
        if self.state in ('completed', 'failed') and data['status'] != self.state:
            raise ValidationError('A terminal event cannot be reopened.')
        if self.assistant_sid != self.assistant_id.sid:
            raise ValidationError('The linked assistant has changed. Check this event in Telnyx.')
        next_at = _utc(data.get('scheduled_at_fixed_datetime'))
        conflict = self._retry_conflict(data)
        attempts = data.get('call_attempts')
        if (self.channel == 'phone_call' and isinstance(attempts, list)
                and len(attempts) > self.retries + 1 and (conflict or cancel)):
            # Retain the verified ID for cancellation, never import excess attempts.
            super().write({
                'event_sid': data['scheduled_event_id'], 'state': data['status'],
                'next_attempt_at': next_at if data['status'] == 'pending' else False,
                'retry_conflict': True, 'checked_at': fields.Datetime.now(),
                'cancel_uncertain': False, 'reconcile_sid': False,
            })
            return
        receipts = self._attempts(attempts)
        conversation = _identifier(data['conversation_id']) if data.get('conversation_id') else False
        if self.state == 'completed' and self.conversation_sid:
            if conversation and conversation != self.conversation_sid:
                raise ValidationError('The completed conversation has changed.')
            conversation = self.conversation_sid
        lines, links = [], []
        for count in range(1, len(receipts) + 1):
            item = receipts[str(count)]
            status, duration, sid = item['status'], item['duration'], item['sid']
            lines.append('#%s  %s  %s  (%s s)' % (count, item['at'], status, duration))
            if status in ATTEMPT_END and sid:
                linked = conversation if status == 'completed' and data['status'] == 'completed' else False
                links.append((4, self._link_attempt(
                    sid, status, duration, linked, fields.Datetime.to_datetime(item['at']))))
        super().write({
            'event_sid': data['scheduled_event_id'], 'state': data['status'],
            'next_attempt_at': next_at if data['status'] == 'pending' else False,
            'history': '\n'.join(lines), 'attempt_count': len(lines), 'attempt_receipts': receipts,
            'retry_conflict': conflict,
            'call_ids': links,
            'checked_at': fields.Datetime.now(), 'conversation_sid': conversation,
            'cancel_uncertain': False, 'reconcile_sid': False,
        })

    def _review(self, cancel=False):
        super().write({'state': 'review', 'cancel_uncertain': cancel})
        return True

    def _submission_identity(self):
        self._check_operator()
        self._check_inputs()
        if not self.permission_confirmed or self.sms_revoked or self.scheduled_at <= fields.Datetime.now():
            raise ValidationError('Confirm permission and choose a future date and time.')
        if not self.assistant_id.active:
            raise ValidationError('Choose an active assistant.')
        self.assistant_id._check_outbound_assistant(self.company_id)
        if not self.caller_id.active or not E164.fullmatch(self.caller_id.number or ''):
            raise ValidationError('Choose a valid active outgoing number.')
        inventory = self.env['connect.telnyx.number'].with_context(active_test=False).search(
            [('phone_number', '=', self.caller_id.number)])
        number = inventory.filtered('active')
        if inventory and (len(number) != 1 or number.is_ignored or number.released_at or number._release_pending()):
            raise ValidationError('Choose an unambiguous active outgoing number.')
        if number.routing_company_id and number.routing_company_id != self.company_id:
            raise ValidationError('This outgoing number belongs to another company.')
        profile = False
        if self.channel == 'sms_chat':
            if self.env['connect.telnyx.sms.profile']._current()._blocked_automation():
                raise UserError('Scheduled SMS requires a verified profile with visible incoming numbers.')
            profile = self.env['connect.telnyx.sms.consent']._check_send(self.to_number, self.caller_id.number)
            if not profile:
                raise ValidationError('Confirm the sender’s messaging profile before scheduling an SMS.')
        return {**self._budget_reservation(),
                'assistant_sid': _identifier(self.assistant_id.sid), 'sms_profile_sid': profile,
                'sender': self.caller_id.number, 'recording_policy': self.assistant_id._redaction()}

    def action_submit(self):
        row = self._lock_event({'draft'})
        super(ScheduledCall, row).write(dict(row._submission_identity(), state='review'))
        registry, uid, company, event_id = self.env.registry, self.env.uid, row.company_id.id, self.id
        key = row.request_key
        installation = row.env['connect.settings']._telnyx_installation_key()

        @self.env.cr.postcommit.add
        def submit():
            try:
                with registry.cursor() as cr:
                    env = api.Environment(cr, uid, {'allowed_company_ids': [company]})
                    env[MODEL].browse(event_id)._send_committed(key, installation)
            except Exception:
                _logger.warning('Check the outcome of scheduled Telnyx event %d', event_id)

        return True

    def _send_committed(self, key, installation):
        """Only the callback of a committed submission can dispatch this request."""
        row = self._lock_event({'review'})
        settings = row.env['connect.settings']
        if (row.event_sid or row.request_key != key or row.cancel_uncertain or row.reconcile_sid
                or settings._telnyx_installation_key() != installation):
            return
        try:
            if any(row[name] != value for name, value in row._submission_identity().items()):
                raise ValidationError('Review the changed sender or assistant.')
        except UserError:
            # Nothing has been sent. Force a fresh permission check before another submission.
            super(ScheduledCall, row).write({
                'state': 'draft', 'permission_confirmed': False, 'sms_revoked': False,
                'budget_amount': 0.0, 'budget_month': False,
                'request_key': uuid.uuid4().hex, 'sender': False, 'assistant_sid': False,
                'sms_profile_sid': False, 'recording_policy': False,
            })
            return
        try:
            with self.env.cr.savepoint():
                result = settings._telnyx_api_request(
                    'POST', row._path(), payload=row._payload(), idempotency_key=row.request_key)
                data = row._validate_remote(result)
                if (not data.get('call_attempts') and data['status'] == 'pending'
                        and _utc(data.get('scheduled_at_fixed_datetime')) != row.scheduled_at):
                    raise ValidationError('The provider did not confirm the requested time.')
                row._store_remote(data)
        except (UserError, ValueError, TypeError):
            _logger.warning('Telnyx did not confirm scheduled event %d', row.id)

    def _read_event(self, event, recover=False):
        try:
            response = self.env['connect.settings']._telnyx_api_request('GET', self._path(event), timeout=6)
        except UserError as exc:
            raise EventUnavailable(str(exc)) from exc
        return self._validate_remote(response, event, recover)

    def action_refresh(self):
        row = self._lock_event({'pending', 'in_progress', 'completed', 'failed'})
        row._store_remote(row._read_event(row.event_sid))
        return True

    def action_reconcile(self):
        if not self.env.su and not self.env.user.has_group(ADMIN):
            raise AccessError('Only administrators can reconcile an uncertain remote event.')
        row = self._lock_event({'review'})
        sid = _identifier(row.event_sid or row.reconcile_sid or row._find_submission())
        response = row.env['connect.settings']._telnyx_api_request(
            'GET', row._path(sid), allow_missing=row.cancel_uncertain)
        if response is None and row.cancel_uncertain:
            super(ScheduledCall, row).write({
                'state': 'canceled', 'cancel_uncertain': False, 'next_attempt_at': False})
        else:
            row._store_remote(row._validate_remote(response, sid, recover=not row.event_sid))
        return True

    def _find_submission(self):
        """Look up the unique request key. Never guess from numbers or dispatch time."""
        matches = []
        for page in range(1, 6):
            body = self.env['connect.settings']._telnyx_api_request('GET', self._path(), timeout=6, params={
                'conversation_channel': self.channel, 'page[number]': page, 'page[size]': 100,
            })
            if not isinstance(body, dict) or not isinstance(body.get('data'), list):
                break
            meta = body.get('meta')
            pages = meta.get('total_pages') if isinstance(meta, dict) else None
            if (type(pages) is not int or pages > 5 or page > pages
                    or meta.get('page_number', page) != page):
                break
            for item in body['data']:
                metadata = item.get('conversation_metadata') if isinstance(item, dict) else None
                if isinstance(metadata, dict) and metadata.get('connect_event') == self.request_key:
                    matches.append(_identifier(item.get('scheduled_event_id')))
            if page == pages:
                if len(matches) == 1:
                    return matches[0]
                break
        raise UserError('Cannot identify one submission. Check the request key in Telnyx and enter its event ID.')

    def _cancel_event(self, move):
        row = self._lock_event({'pending'})
        if move and row.sms_revoked:
            raise UserError('This SMS was revoked. Do not reschedule it.')
        current = row._read_event(row.event_sid)
        if current['status'] != 'pending' or _utc(current.get('scheduled_at_fixed_datetime')) <= fields.Datetime.now():
            raise UserError('Dispatch may have started. Refresh this event before proceeding.')
        if move and row._retry_conflict(current):
            raise UserError('Telnyx reported a different retry policy. Cancel this event instead of moving it.')
        if move and (row.attempt_count or current.get('call_attempts') or current.get('retry_count')):
            raise UserError('A retry cannot be moved to a new event. Cancel remaining attempts instead.')
        same_time = row.scheduled_at == _utc(current.get('scheduled_at_fixed_datetime'))
        if move and not same_time:
            raise UserError('The scheduled time changed in Telnyx. Check the event before canceling it.')
        row._store_remote(current, cancel=not move)
        try:
            result = row.env['connect.settings']._telnyx_api_request('DELETE', row._path(row.event_sid))
            if (has_errors(result) or ('data' in result and not isinstance(result['data'], dict))
                    or any(item.get('status', 'canceled') not in ('canceled', 'cancelled', 'deleted')
                           or any(item.get(key, row.event_sid) != row.event_sid for key in ('scheduled_event_id', 'id'))
                           for item in (result, result.get('data', {})))):
                return row._review(cancel=True)
        except UserError:
            return row._review(cancel=True)
        vals = {'state': 'canceled', 'next_attempt_at': False}
        unattempted = (not row.retry_conflict and not row.attempt_count
                       and not current.get('call_attempts') and not current.get('retry_count')
                       and same_time and row.scheduled_at > fields.Datetime.now())
        if unattempted:
            vals.update(budget_month=False, budget_amount=0.0)
        if move and unattempted:
            vals.update(state='draft', prior_sid=row.event_sid, event_sid=False,
                        request_key=uuid.uuid4().hex, assistant_sid=False, sender=False,
                        sms_profile_sid=False, recording_policy=False, conversation_sid=False,
                        attempt_receipts=False, checked_at=False)
        super(ScheduledCall, row).write(vals)
        return True

    def action_cancel(self):
        return self._cancel_event(False)

    def action_prepare_move(self):
        return self._cancel_event(True)

    @api.model
    def _revoke_sms(self, event, *, late=False):
        # The sender may have moved from the ordinary profile since submission.
        # Disconnecting AI replies does not release either phone number.
        dedicated = self.env['connect.telnyx.ai.messaging'].sudo().search([
            ('profile_sid', '=', event.profile_sid)])
        senders = set(dedicated.mapped('whatsapp_id.number') + dedicated.mapped('mms_number_id.phone_number'))
        rows = self.sudo().search([
            ('channel', '=', 'sms_chat'), ('to_number', '=', event.recipient),
            ('state', 'in', ('pending', 'review', 'draft')), ('sms_revoked', '=', False),
            '|', '|', ('sms_profile_sid', '=', event.profile_sid), ('sms_profile_sid', '=', False),
            ('sender', 'in', list(senders))])
        for row in rows:
            if late and (row.permission_at or row.create_date) > event.occurred_at:
                continue
            profile = row.sms_profile_sid or event._profile_for(row.sender or row.caller_id.number)
            if profile == event.profile_sid or row.sender in senders:
                super(ScheduledCall, row).write({
                    'permission_confirmed': False, 'permission_at': False, 'sms_revoked': row.state != 'draft'})

    @api.model
    def _cancel_revoked_sms(self, limit):
        rows = self.sudo().search([('state', '=', 'pending'), ('channel', '=', 'sms_chat'),
                                   ('sms_revoked', '=', True)], order='checked_at, id', limit=limit)
        for row in rows:
            try:
                with self.env.cr.savepoint():
                    row._cancel_event(False)
            except EventUnavailable:
                if row.next_attempt_at and row.next_attempt_at > fields.Datetime.now():
                    # Nothing was canceled yet. Keep trying until the send time.
                    super(ScheduledCall, row).write({'checked_at': fields.Datetime.now()})
                else:
                    row._review()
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
