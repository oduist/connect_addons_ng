"""Private staff reservations using Connect working hours and Odoo Calendar."""
from odoo.addons.connect import compat
from datetime import datetime, time, timedelta
import secrets

from psycopg2.errors import ExclusionViolation, UniqueViolation
import pytz

from odoo import _ as translate
from odoo import api, fields, models, release, SUPERUSER_ID
from odoo.exceptions import AccessError, UserError, ValidationError
if release.version_info[0] >= 19:
    from odoo.models import Constraint

from odoo.addons.connect_telnyx.models.ai_results import IDENTIFIER
from odoo.addons.connect_telnyx.models.flow_graph import E164
from odoo.addons.connect_telnyx.models.utils import has_errors
from odoo.addons.connect_telnyx.models.message import FAILED_STATUSES, matches_text_receipt, text_target


BOOKING = 'connect.telnyx.booking'
ADMIN = 'connect.group_admin'
BOOKING_STATES = [('booked', 'Confirmed'), ('done', 'Completed'), ('canceled', 'Canceled')]
SYNC = object()
NO_OVERLAP = """EXCLUDE USING gist (
    int4range(user_id, user_id, '[]') WITH &&,
    tsrange(start_at, stop_at, '[)') WITH &&
) WHERE (state = 'booked')"""
CONFLICT = 'The time is no longer available. Choose another slot.'
GUARDED = {'start', 'stop', 'duration', 'start_date', 'stop_date', 'allday', 'user_id',
           'partner_ids', 'attendee_ids', 'active', 'privacy', 'show_as', 'recurrency',
           'recurrence_id', 'rrule', 'alarm_ids', 'res_id', 'res_model_id'}


def utc(dt):
    return dt.astimezone(pytz.utc).replace(tzinfo=None)


def local(dt, tz):
    return pytz.utc.localize(dt).astimezone(tz)


def clock_options(instant, tz):
    """Map a repeated wall time to both UTC starts without assuming a one-hour shift."""
    wall = instant.replace(tzinfo=None)
    alternatives = {utc(tz.localize(wall, is_dst=flag)) for flag in (True, False)}
    return dict(zip(('before', 'after'), sorted(alternatives))) if len(alternatives) == 2 else {}


def clock_occurrence(instant, tz):
    return next((name for name, dt in clock_options(instant, tz).items() if dt == utc(instant)), None)


def service_time(env, dt, tz):
    if not dt or not tz:
        return False
    instant = local(dt, tz)
    offset = instant.isoformat(timespec='minutes')[-6:]
    label = '%s · %s (UTC%s)' % (instant.strftime('%Y-%m-%d %H:%M'), tz.zone, offset)
    occurrence = clock_occurrence(instant, tz)
    if occurrence:
        label += ' · ' + (translate('Before the clock change') if occurrence == 'before'
                          else translate('After the clock change'))
    return label


def window_boundary(instant, tz):
    """Clamp a nonexistent working-hour boundary to the end of the clock gap."""
    wall = instant.replace(tzinfo=None)
    candidate = utc(instant)
    # Special opening hours have minute precision. Keep valid repeated times intact.
    while local(candidate, tz).replace(tzinfo=None) != wall:
        wall += timedelta(minutes=1)
        candidate = utc(tz.localize(wall))
    return candidate


def free_times(env, schedule, user, minutes, day, exclude=None):
    """Use UTC for interval arithmetic, with the schedule's local date as the search key."""
    tz = schedule._get_tz()
    now = fields.Datetime.now()
    today = local(now, tz).date()
    if not today <= day <= today + timedelta(days=60):
        return []
    windows = []
    for row in schedule.sudo().get_day_data(day, 2):
        for start, stop in row['windows']:
            start, stop = window_boundary(start, tz), window_boundary(stop, tz)
            if start >= stop:
                continue
            if windows and windows[-1][1] + timedelta(microseconds=1) >= start:
                windows[-1][1] = max(stop, windows[-1][1])
            else:
                windows.append([start, stop])
    if not windows:
        return []
    domain = [
        ('show_as', '!=', 'free'), ('active', '=', True),
        '|', ('user_id', '=', user.id), ('partner_ids', 'in', [user.partner_id.id]),
        ('start', '<', windows[-1][1] + timedelta(days=1)),
        ('stop', '>', windows[0][0] - timedelta(days=1)),
    ]
    if exclude:
        domain.append(('id', '!=', exclude.id))
    meetings = env['calendar.event'].sudo().search(domain)
    busy = []
    for event in meetings:
        # Calendar keeps declined invitees in partner_ids. The organizer still owns the slot.
        if event.user_id != user and any(
                attendee.partner_id == user.partner_id and attendee.state == 'declined'
                for attendee in event.attendee_ids):
            continue
        if event.allday:
            busy.append((
                utc(tz.localize(datetime.combine(event.start_date, time.min))),
                utc(tz.localize(datetime.combine(event.stop_date + timedelta(days=1), time.min))),
            ))
        else:
            busy.append((event.start, event.stop))
    duration = timedelta(minutes=minutes)
    available = []
    for start, end in windows:
        while start + duration <= end + timedelta(microseconds=1):
            if local(start, tz).date() > day:
                break
            if (start > now and not any(a < start + duration and b > start for a, b in busy)):
                available.append(start)
            start += timedelta(minutes=15)
    return available


class BookingReport(models.Model):
    _inherit = 'connect.call'

    @api.model
    def _telnyx_followup_relations(self):
        return dict(super()._telnyx_followup_relations(), booking='telnyx_report_booking_ids')

    telnyx_report_booking_ids = fields.One2many(
        BOOKING, 'source_call_id', readonly=True, copy=False, groups=ADMIN)
    telnyx_quality_booking = fields.Selection(
        BOOKING_STATES, string='Appointment', compute='_quality_booking_state',
        compute_sudo=False, groups='connect.group_user',
        help='Current status of an appointment you can access from this call. A blank is inconclusive.')

    @api.depends_context('uid', 'company', 'allowed_company_ids')
    @api.depends('telnyx_quality_at', 'routing_company_id', 'telnyx_report_booking_ids.user_id',
                 'telnyx_report_booking_ids.company_id', 'telnyx_report_booking_ids.state')
    def _quality_booking_state(self):
        rows = self._quality_documents('telnyx_report_booking_ids')
        for call in self:
            call.telnyx_quality_booking = rows[call.id].state if call.id in rows else False

    def action_telnyx_quality_booking(self):
        return self._open_quality_document('telnyx_report_booking_ids')


class Booking(models.Model):
    _name = BOOKING
    _description = 'Telnyx customer appointment'
    _order = 'start_at desc'

    name = fields.Char('Service', required=True, readonly=True)
    reference = fields.Char(readonly=True, required=True, copy=False, index=True)
    phone = fields.Char(required=True, readonly=True)
    company_id = fields.Many2one('res.company', required=True, index=True, readonly=True)
    user_id = fields.Many2one('res.users', string='Assigned to', required=True, ondelete='restrict',
                              index=True, readonly=True)
    assistant_id = fields.Many2one('connect.telnyx.ai_assistant', required=True, ondelete='restrict')
    schedule_id = fields.Many2one('connect.schedule', required=True, ondelete='restrict', readonly=True,
                                  groups=ADMIN)
    source_call_id = fields.Many2one('connect.call', readonly=True, copy=False, groups=ADMIN, ondelete='set null')
    cancel_call_id = fields.Many2one('connect.call', string='Cancellation call', readonly=True, copy=False,
                                     groups=ADMIN, ondelete='set null')
    event_id = fields.Many2one('calendar.event', string='Calendar meeting', readonly=True,
                               copy=False, ondelete='restrict', index=True)
    start_at = fields.Datetime(required=True, index=True)
    stop_at = fields.Datetime(required=True, readonly=True)
    minutes = fields.Integer(required=True, readonly=True)
    proposed_at = fields.Datetime('New time', copy=False)
    service_start = fields.Char('Service time', compute='_compute_service_time')
    service_proposal = fields.Char('Proposed service time', compute='_compute_service_time')
    service_occurrence = fields.Selection([('before', 'Before'), ('after', 'After')],
                                          compute='_compute_service_time')
    clock_span = fields.Char('Your local time', compute='_compute_clock_span')
    note = fields.Text('Staff notes')
    state = fields.Selection(BOOKING_STATES, required=True, readonly=True, default='booked', copy=False)

    sms_state = fields.Selection([
        ('off', 'No reminder'), ('scheduled', 'Scheduled'), ('canceled', 'Canceled'),
        ('blocked', 'Unavailable'), ('missed', 'Too late'), ('review', 'Check in Telnyx'),
        ('submitted', 'Submitted'), ('delivered', 'Delivered'), ('failed', 'Failed'),
        ('unconfirmed', 'Delivery unconfirmed'),
    ], string='SMS reminder', default='off', required=True, readonly=True, index=True, copy=False)
    sms_due = fields.Datetime('Send at', readonly=True, copy=False, index=True)
    sms_for_start = fields.Datetime('Appointment time in SMS', readonly=True, copy=False)
    sms_planned_at = fields.Datetime(readonly=True, copy=False)
    sms_source = fields.Selection([('caller', 'Caller confirmed'), ('admin', 'Recorded by administrator')],
                                  string='SMS permission', readonly=True, copy=False)
    sms_sender = fields.Char('Reminder number', readonly=True, copy=False, groups=ADMIN)
    sms_profile = fields.Char('Messaging profile', readonly=True, copy=False, groups=ADMIN)
    sms_minutes = fields.Integer(readonly=True, copy=False, groups=ADMIN)
    sms_revoked = fields.Boolean(readonly=True, copy=False, groups='base.group_no_one')
    sms_token = fields.Char(readonly=True, copy=False, groups='base.group_no_one')
    sms_sid = fields.Char('Message ID', readonly=True, copy=False, groups=ADMIN, index=True)

    if release.version_info[0] >= 19:
        _no_overlap = Constraint(NO_OVERLAP, CONFLICT)
        _one_call = Constraint('UNIQUE(source_call_id)', 'This call already has a booking.')
        _reference_unique = Constraint('UNIQUE(reference)', 'Booking reference already in use.')
    else:
        _sql_constraints = [
            ('no_overlap', NO_OVERLAP, CONFLICT),
            ('one_call', 'UNIQUE(source_call_id)', 'This call already has a booking.'),
            ('reference_unique', 'UNIQUE(reference)', 'Booking reference already in use.'),
        ]

    connect_matches_start_at = fields.Boolean(compute='_compute_connect_matches_start_at')
    connect_matches_stop_at = fields.Boolean(compute='_compute_connect_matches_start_at')

    @api.depends('start_at', 'stop_at')
    def _compute_connect_matches_start_at(self):
        for rec in self:
            rec.connect_matches_start_at = rec.start_at and rec.start_at <= fields.Datetime.now()
            rec.connect_matches_stop_at = rec.stop_at and rec.stop_at > fields.Datetime.now()

    @api.depends('start_at', 'proposed_at', 'schedule_id.calendar_id.tz')
    @api.depends_context('lang')
    def _compute_service_time(self):
        for booking in self:
            # Only the zone is needed from the admin-only calendar binding.
            schedule = booking.sudo().schedule_id
            tz = schedule._get_tz() if schedule else None
            booking.service_start = service_time(self.env, booking.start_at, tz)
            booking.service_proposal = service_time(self.env, booking.proposed_at, tz)
            choice = booking.proposed_at or booking.start_at
            booking.service_occurrence = clock_occurrence(local(choice, tz), tz) if choice and tz else False

    @api.depends('start_at', 'stop_at')
    @api.depends_context('uid', 'tz')
    def _compute_clock_span(self):
        for booking in self:
            booking.clock_span = False
            if not booking.start_at or not booking.stop_at:
                continue
            begin = fields.Datetime.context_timestamp(booking, booking.start_at)
            end = fields.Datetime.context_timestamp(booking, booking.stop_at)
            if begin.utcoffset() != end.utcoffset():
                booking.clock_span = ' → '.join(
                    '%s (UTC%s)' % (dt.strftime('%Y-%m-%d %H:%M'), dt.isoformat(timespec='minutes')[-6:])
                    for dt in (begin, end))

    def _calendar(self):
        self.ensure_one()
        # The organizer is the only attendee. Do not copy contact details to calendar invites.
        return self.env['calendar.event'].with_user(self.user_id).sudo().with_context(
            {}, allowed_company_ids=[self.company_id.id], telnyx_booking_sync=SYNC,
            dont_notify=True, skip_attendee_notification=True,
            mail_create_nosubscribe=True, tracking_disable=True, no_mail_to_attendees=True)

    @api.model
    def _lock_staff_time(self, user):
        # A plain lock does not refresh the caller's repeatable-read snapshot.
        # Serialize on the employee before inserting any customer data.
        self.env.cr.execute(
            'UPDATE connect_user SET write_date=write_date WHERE "user"=%s', [user.id], log_exceptions=False)
        if self.env.cr.rowcount != 1:
            raise ValidationError(CONFLICT)

    @api.model_create_multi
    def create(self, vals_list):
        compat.check_access(self, 'create')
        records = self.browse()
        for vals in vals_list:
            # The web form also submits the hidden, empty proposal for a new record.
            if (vals.get('proposed_at') or set(vals) - {
                    'name', 'assistant_id', 'phone', 'start_at', 'source_call_id', 'note', 'proposed_at'}):
                raise AccessError('Staff and availability are defined on the assistant.')
            assistant = self.env['connect.telnyx.ai_assistant'].browse(vals.get('assistant_id')).exists()
            if not assistant:
                raise ValidationError('Choose an assistant with booking enabled.')
            user, schedule, company, minutes = assistant._booking_config()
            start = fields.Datetime.to_datetime(vals.get('start_at'))
            name = (vals.get('name') or '').strip()
            if not E164.fullmatch(vals.get('phone') or '') or not 1 <= len(name) <= 120 or not start:
                raise ValidationError('A service, a full phone number and a start time are required.')
            if start not in free_times(self.env, schedule, user, minutes, local(start, schedule._get_tz()).date()):
                raise ValidationError(CONFLICT)
            stop = start + timedelta(minutes=minutes)
            values = dict(vals, name=name, start_at=start, stop_at=stop, minutes=minutes,
                          user_id=user.id, company_id=company.id, schedule_id=schedule.id, state='booked',
                          source_call_id=vals.get('source_call_id') or False, cancel_call_id=False, proposed_at=False,
                          sms_state='off', sms_due=False, sms_for_start=False, sms_source=False,
                          sms_sender=False, sms_profile=False, sms_minutes=0, sms_sid=False,
                          event_id=False, reference='%08d' % secrets.randbelow(100000000))
            try:
                with self.env.cr.savepoint():
                    self._lock_staff_time(user)
                    row = super().create([values])
                    meeting = row._calendar().create({
                        'name': 'Customer appointment', 'start': start, 'stop': stop,
                        'user_id': user.id, 'privacy': 'private', 'show_as': 'busy',
                        'partner_ids': [(6, 0, [user.partner_id.id])], 'alarm_ids': [(5, 0, 0)],
                    })
                    super(Booking, row).write({'event_id': meeting.id})
            except (ExclusionViolation, UniqueViolation) as exc:
                raise ValidationError(CONFLICT) from exc
            records |= row
        return records

    def write(self, vals):
        if set(vals) - {'note', 'proposed_at'}:
            raise AccessError('Use the booking actions to move or cancel a reservation.')
        if vals.get('proposed_at'):
            for booking in self.sorted('id'):
                if booking._lock_booking().start_at <= fields.Datetime.now():
                    raise ValidationError('Choose a new time before the appointment begins.')
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _keep_booked(self):
        if any(rec.state == 'booked' for rec in self):
            raise UserError('Cancel the reservation first.')

    def _lock_booking(self):
        self.ensure_one()
        compat.check_access(self, 'write')
        self.flush()
        self.env.cr.execute('SELECT id FROM connect_telnyx_booking WHERE id=%s FOR UPDATE', [self.id])
        if not self.env.cr.fetchone():
            raise UserError('This appointment no longer exists.')
        compat.invalidate_recordset(self)
        compat.check_access(self, 'write')
        if self.state != 'booked':
            raise UserError('Only a confirmed appointment can be changed.')
        row = self.sudo()
        if not row.event_id or not row.event_id.active or row.event_id.user_id != row.user_id:
            raise UserError('The linked calendar meeting needs administrator review.')
        return row

    def _change_time(self, at=None):
        row = self._lock_booking()
        if not at and 'telnyx_proposed_at' in self.env.context:
            if fields.Datetime.to_string(row.proposed_at) != self.env.context['telnyx_proposed_at']:
                raise ValidationError('The proposed time changed. Reload and confirm the new time.')
        start = at or row.proposed_at
        if not start or row.start_at <= fields.Datetime.now():
            raise ValidationError('Choose a new time before the appointment begins.')
        if start == row.start_at:
            if not at:
                self.proposed_at = False
            return True
        day = local(start, row.schedule_id._get_tz()).date()
        calendar_company = row.schedule_id.calendar_id.company_id
        # The assistant may have a different employee now. Check the original organizer.
        if ((calendar_company and calendar_company != row.company_id)
                or not row.user_id.active or row.company_id not in row.user_id.company_ids
                or not compat.search_count(row.env['connect.user'], [
                    ('user', '=', row.user_id.id), ('active', '=', True)], limit=1)
                or start not in free_times(row.env, row.schedule_id, row.user_id, row.minutes, day, row.event_id)):
            raise ValidationError(CONFLICT)
        stop = start + timedelta(minutes=row.minutes)
        try:
            with self.env.cr.savepoint():
                self._lock_staff_time(row.user_id)
                super(Booking, row).write({'start_at': start, 'stop_at': stop, 'proposed_at': False})
                row._calendar().browse(row.event_id.id).write({'start': start, 'stop': stop})
                row._move_sms(start)
        except ExclusionViolation as exc:
            raise ValidationError(CONFLICT) from exc
        return True

    def action_propose_before(self):
        return self._propose_occurrence('before')

    def action_propose_after(self):
        return self._propose_occurrence('after')

    def _propose_occurrence(self, occurrence):
        """Only change the proposal. Moving the meeting still requires confirmation."""
        row = self._lock_booking()
        tz = row.schedule_id._get_tz()
        choices = clock_options(local(row.proposed_at or row.start_at, tz), tz)
        if row.start_at <= fields.Datetime.now() or occurrence not in choices:
            raise UserError('Select a repeated service time before the appointment begins.')
        proposed = choices[occurrence]
        self.proposed_at = proposed if proposed != row.start_at else False
        return True

    def action_move(self):
        return self._change_time()

    def action_cancel(self):
        return self._cancel_visit()

    def _cancel_visit(self, call=None):
        row = self._lock_booking()
        if row.start_at <= fields.Datetime.now():
            raise UserError('This appointment has already started.')
        with self.env.cr.savepoint():
            row._calendar().browse(row.event_id.id).write({'active': False})
            row._withdraw_sms()
            super(Booking, row).write({
                'state': 'canceled', 'proposed_at': False, 'cancel_call_id': call.id if call else False})
        return True

    def action_finish(self):
        row = self._lock_booking()
        if row.stop_at > fields.Datetime.now():
            raise UserError('Wait until the appointment ends to mark it completed.')
        row._withdraw_sms()
        super(Booking, row).write({'state': 'done', 'proposed_at': False})
        return True

    def _plan_sms(self, source):
        self.ensure_one()
        assistant = self.assistant_id
        profile = assistant._sms_profile()
        minutes = assistant.booking_sms_minutes
        due = self.start_at - timedelta(minutes=minutes)
        values = {'sms_source': source, 'sms_planned_at': fields.Datetime.now(), 'sms_for_start': self.start_at,
                  'sms_sender': assistant.booking_sms_sender.phone_number,
                  'sms_profile': profile, 'sms_minutes': minutes}
        if (not profile or not self._matches_service() or not 15 <= minutes <= 10080
                or self.env['connect.telnyx.sms.consent']._latest(self.phone, profile).blocked):
            state = 'blocked'
        elif due <= fields.Datetime.now():
            state = 'missed'
        else:
            state = 'scheduled'
        super().write(dict(values, sms_state=state, sms_due=due if state == 'scheduled' else False))

    def _matches_service(self):
        assistant = self.assistant_id
        calendar_company = self.schedule_id.calendar_id.company_id
        return (assistant.booking_company == self.company_id
                and (not calendar_company or calendar_company == self.company_id)
                and assistant.booking_employee.active and assistant.booking_employee.user == self.user_id
                and self.user_id.active and self.company_id in self.user_id.company_ids
                and assistant.booking_schedule == self.schedule_id and assistant.booking_minutes == self.minutes)

    def action_plan_sms(self):
        if not self.env.su and not self.env.user.has_group(ADMIN):
            raise AccessError('Only a Connect administrator can record SMS permission.')
        row = self._lock_booking()
        if row.sms_state != 'off' or not row.assistant_id.booking_sms_sender:
            raise UserError('Set an SMS number on the assistant and use an appointment without a reminder.')
        row._plan_sms('admin')
        return True

    def action_stop_sms(self):
        row = self._lock_booking()
        if row.sms_state != 'scheduled':
            raise UserError('Only a scheduled reminder can be stopped.')
        row._withdraw_sms()
        return True

    def _withdraw_sms(self):
        active = self.filtered(lambda rec: rec.sms_state == 'scheduled' or (
            rec.sms_state == 'review' and rec._pending_sms()))
        # An interrupted dispatch remains uncertain. Retain a STOP even when
        # a later START has already superseded it in the consent ledger.
        uncertain = (self - active).filtered(lambda rec: rec.sms_state == 'review')
        if uncertain:
            super(Booking, uncertain.sudo()).write({'sms_revoked': True})
        if active:
            super(Booking, active).write({'sms_state': 'canceled', 'sms_due': False, 'sms_token': False})

    def _pending_sms(self):
        # Legacy tokens might already have been sent before a transaction rollback.
        return (self.sudo().sms_token or '').startswith('pending:')

    def _move_sms(self, start):
        if self.sms_state == 'scheduled' or (self.sms_state == 'review' and self._pending_sms()):
            due = start - timedelta(minutes=self.sms_minutes)
            future = due > fields.Datetime.now()
            super(Booking, self.sudo()).write({'sms_token': False, 'sms_due': due if future else False,
                                              'sms_for_start': start,
                                              'sms_state': 'scheduled' if future else 'missed'})

    def _sms_check(self, now):
        """Revalidate both the appointment and the original sender before dispatch."""
        assistant = self.assistant_id
        meeting = self.event_id
        if (self.state != 'booked' or not self.sms_source or not self.sms_due
                or self.start_at != self.sms_for_start or not meeting or not meeting.active
                or meeting.start != self.start_at or meeting.stop != self.stop_at
                or meeting.user_id != self.user_id or not self._matches_service()
                or assistant.booking_sms_minutes != self.sms_minutes
                or assistant.booking_sms_sender.phone_number != self.sms_sender
                or not self.sms_profile or assistant._sms_profile() != self.sms_profile
                or self.env['connect.telnyx.sms.consent']._latest(self.phone, self.sms_profile).blocked):
            return 'blocked'
        if self.start_at <= now or now > self.sms_due + timedelta(minutes=10) or now < self.sms_due:
            return 'missed'
        return False

    @api.model
    def _claim_sms(self, now):
        self.flush(['sms_state', 'sms_due'])
        self.env.cr.execute("""
            SELECT id FROM connect_telnyx_booking
             WHERE sms_state='scheduled' AND sms_due <= %s
             ORDER BY sms_due, id LIMIT 1 FOR UPDATE SKIP LOCKED
        """, [now])
        item = self.env.cr.fetchone()
        if not item:
            return False
        row = self.browse(item[0])
        compat.invalidate_recordset(row)
        reason = row._sms_check(now)
        token = secrets.token_hex(16) if not reason else False
        super(Booking, row).write({'sms_state': reason or 'review', 'sms_revoked': False,
                                   'sms_token': 'pending:' + token if token else False})
        return row.id, token

    def _sms_text(self):
        when = local(self.start_at, self.schedule_id._get_tz())
        company = ' '.join(self.company_id.name.split())[:48]
        return ('%s appointment on %s (%s, UTC%s). Reply STOP to opt out.'
                % (company, when.strftime('%Y-%m-%d at %H:%M'), when.tzinfo.zone, when.strftime('%z')))

    def _lock_sms_review(self):
        self.ensure_one()
        self.flush()
        self.env.cr.execute('SELECT id FROM connect_telnyx_booking WHERE id=%s FOR UPDATE', [self.id])
        if not self.env.cr.fetchone():
            return
        compat.invalidate_recordset(self)
        return self.sms_state == 'review'

    def _begin_sms_dispatch(self, token):
        if not token or not self._lock_sms_review() or self.sms_token != 'pending:' + token:
            return False
        # Commit this transition in the worker before any provider I/O.
        super().write({'sms_token': False})
        return True

    def _submit_sms(self, token, now):
        if not token or not self._lock_sms_review() or self.sms_token:
            return
        reason = 'canceled' if self.sudo().sms_revoked else self._sms_check(now)
        if reason:
            super().write({'sms_state': reason})
            return
        settings = self.env['connect.settings'].sudo().with_company(self.company_id)
        try:
            settings._telnyx_check_binding()
            result = settings._telnyx_api_request(
                'POST', 'messages', timeout=5, idempotency_key=token,
                payload={'from': self.sms_sender, 'to': self.phone, 'type': 'SMS',
                         'text': self._sms_text(), 'messaging_profile_id': self.sms_profile})
        except UserError:
            return
        item = result.get('data') if isinstance(result, dict) else None
        if (isinstance(item, dict) and not has_errors(result)
                and isinstance(item.get('id'), str)
                and IDENTIFIER.fullmatch(item['id'])
                and not compat.search_count(self.env['connect.message'].sudo(), [('message_sid', '=', item['id'])], limit=1)
                and not compat.search_count(self.sudo(), [('sms_sid', '=', item['id'])], limit=1)
                and matches_text_receipt(item, 'SMS', self.sms_sender, self.phone, self.sms_profile)):
            super().write({'sms_sid': item['id'], 'sms_state': 'submitted'})

    @api.model
    def _cron_booking_sms(self, limit=8):
        if not self.env.su and not self.env.user.has_group(ADMIN):
            return
        if self.env['connect.settings'].sudo()._telnyx_binding_state() != 'ready':
            return
        processed = 0
        for _i in range(limit):
            # A committed review state prevents a second worker or retry from sending twice.
            with self.env.registry.cursor() as cr:
                worker = api.Environment(cr, SUPERUSER_ID, {})[BOOKING]
                claim = worker._claim_sms(fields.Datetime.now())
            if not claim:
                break
            processed += 1
            if claim[1]:
                with self.env.registry.cursor() as cr:
                    worker = api.Environment(cr, SUPERUSER_ID, {})[BOOKING]
                    ready = worker.browse(claim[0])._begin_sms_dispatch(claim[1])
                if ready:
                    with self.env.registry.cursor() as cr:
                        worker = api.Environment(cr, SUPERUSER_ID, {})[BOOKING]
                        worker.browse(claim[0])._submit_sms(claim[1], fields.Datetime.now())

        if processed:
            # The scheduler's original transaction cannot see committed worker progress.
            with self.env.registry.cursor() as cr:
                worker = api.Environment(cr, SUPERUSER_ID, {})[BOOKING]
                remaining = worker.search_count([
                    ('sms_state', '=', 'scheduled'), ('sms_due', '<=', fields.Datetime.now())])
            if remaining:
                # Cron jobs report no progress before Odoo 18. Request the next run directly.
                self.env.ref('connect_telnyx_calendar.cron_telnyx_booking_sms').sudo()._trigger()

    @api.model
    def _delivery_event(self, data):
        if data.get('event_type') != 'message.finalized' or not self.env['connect.call']._telnyx_signed_event():
            return False
        payload = data.get('payload')
        if not isinstance(payload, dict) or not isinstance(payload.get('id'), str) or not payload['id']:
            return False
        rows = self.sudo().search([('sms_sid', '=', payload['id'])], limit=2)
        if len(rows) != 1:
            return False
        if (rows.sms_state not in ('submitted', 'unconfirmed') or not matches_text_receipt(
                payload, 'SMS', rows.sms_sender, rows.phone, rows.sms_profile, delivery=True)):
            return True
        target = text_target(payload)
        status = target.get('status')
        if status in FAILED_STATUSES:
            super(Booking, rows).write({'sms_state': 'failed'})
        elif has_errors(payload) or has_errors(target):
            return True
        elif status == 'delivered':
            super(Booking, rows).write({'sms_state': 'delivered'})
        elif status == 'delivery_unconfirmed' and rows.sms_state == 'submitted':
            super(Booking, rows).write({'sms_state': 'unconfirmed'})
        return True


class SmsProfile(models.Model):
    _inherit = 'connect.telnyx.sms.profile'

    def _check_strict(self):
        super()._check_strict()
        if compat.search_count(self.env[BOOKING].sudo(), [
                ('sms_state', 'in', ('scheduled', 'review', 'unconfirmed')),
                ('sms_profile', '=', self.profile_sid)], limit=1):
            raise UserError('Resolve appointment reminders before masking incoming webhooks.')


class SmsConsent(models.Model):
    _inherit = 'connect.telnyx.sms.consent'

    @api.model
    def _has_pending_sms(self, recipient, profile):
        return super()._has_pending_sms(recipient, profile) or bool(compat.search_count(self.env[BOOKING].sudo(), [
            ('sms_profile', '=', profile), ('phone', '=', recipient),
            ('sms_state', 'in', ('scheduled', 'review'))], limit=1))

    def _stop_sending(self):
        super()._stop_sending()
        self._pending_reminders()._withdraw_sms()

    def _late_stop(self):
        super()._late_stop()
        self._pending_reminders().filtered(
            lambda row: (row.sms_planned_at or row.create_date) <= self.occurred_at)._withdraw_sms()

    def _pending_reminders(self):
        return self.env[BOOKING].sudo().search([
            ('sms_profile', '=', self.profile_sid), ('phone', '=', self.recipient),
            ('sms_state', 'in', ('scheduled', 'review')),
        ])


class Message(models.Model):
    _inherit = 'connect.message'

    @api.model
    def _pending_delivery_target(self, sid):
        rows = self.env[BOOKING].sudo().search([('sms_sid', '=', sid)], limit=2)
        if len(rows) == 1:
            return rows.phone, False
        return super()._pending_delivery_target(sid)

    @api.model
    def _telnyx_receive(self, event):
        if self.env[BOOKING]._delivery_event(event.get('data') or {}):
            return ''
        return super()._telnyx_receive(event)


class CalendarEvent(models.Model):
    _inherit = 'calendar.event'

    def write(self, vals):
        if (self.env.context.get('telnyx_booking_sync') is not SYNC and GUARDED.intersection(vals)
                and compat.search_count(self.env[BOOKING].sudo(), [('event_id', 'in', self.ids)], limit=1)):
            raise UserError('Use Telnyx → Appointments to manage this reservation.')
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _keep_linked_booking(self):
        if compat.search_count(self.env[BOOKING].sudo(), [('event_id', 'in', self.ids)], limit=1):
            raise UserError('Manage this reservation in Telnyx → Appointments.')
