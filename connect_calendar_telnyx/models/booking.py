"""Private staff reservations using Connect working hours and Odoo Calendar."""
from datetime import datetime, time, timedelta
import secrets

from psycopg2.errors import ExclusionViolation, UniqueViolation
import pytz

from odoo import api, fields, models, release
from odoo.exceptions import AccessError, UserError, ValidationError
if release.version_info[0] >= 19:
    from odoo.models import Constraint

from odoo.addons.connect_telnyx.models.flow_graph import E164


BOOKING = 'connect.telnyx.booking'
ADMIN = 'connect.group_admin'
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
            start, stop = utc(start), utc(stop)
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
    event_id = fields.Many2one('calendar.event', string='Calendar meeting', readonly=True,
                               copy=False, ondelete='restrict', index=True)
    start_at = fields.Datetime(required=True, index=True)
    stop_at = fields.Datetime(required=True, readonly=True)
    minutes = fields.Integer(required=True, readonly=True)
    proposed_at = fields.Datetime('New time', copy=False)
    note = fields.Text('Staff notes')
    state = fields.Selection([('booked', 'Confirmed'), ('done', 'Completed'), ('canceled', 'Canceled')],
                             required=True, readonly=True, default='booked', copy=False)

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

    @api.model
    def _calendar(self, user):
        # The organizer is the only attendee. Do not copy contact details to calendar invites.
        return self.env['calendar.event'].with_user(user).sudo().with_context(
            {}, telnyx_booking_sync=SYNC, dont_notify=True, skip_attendee_notification=True,
            mail_create_nosubscribe=True, tracking_disable=True, no_mail_to_attendees=True)

    @api.model_create_multi
    def create(self, vals_list):
        self.check_access('create')
        records = self.browse()
        for vals in vals_list:
            if set(vals) - {'name', 'assistant_id', 'phone', 'start_at', 'source_call_id', 'note'}:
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
                          source_call_id=vals.get('source_call_id') or False, proposed_at=False,
                          event_id=False, reference='%08d' % secrets.randbelow(100000000))
            try:
                with self.env.cr.savepoint():
                    row = super().create([values])
                    meeting = self._calendar(user).create({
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
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _keep_booked(self):
        if any(rec.state == 'booked' for rec in self):
            raise UserError('Cancel the reservation first.')

    def _lock_booking(self):
        self.ensure_one()
        self.check_access('write')
        self.flush_recordset()
        self.env.cr.execute('SELECT id FROM connect_telnyx_booking WHERE id=%s FOR UPDATE', [self.id])
        if not self.env.cr.fetchone():
            raise UserError('This appointment no longer exists.')
        self.invalidate_recordset()
        self.check_access('write')
        if self.state != 'booked':
            raise UserError('Only a confirmed appointment can be changed.')
        row = self.sudo()
        if not row.event_id or not row.event_id.active or row.event_id.user_id != row.user_id:
            raise UserError('The linked calendar meeting needs administrator review.')
        return row

    def _change_time(self, at=None):
        row = self._lock_booking()
        start = at or row.proposed_at
        if not start or row.start_at <= fields.Datetime.now():
            raise ValidationError('Choose a new time before the appointment begins.')
        day = local(start, row.schedule_id._get_tz()).date()
        if (not row.user_id.active or row.company_id not in row.user_id.company_ids or
                start not in free_times(row.env, row.schedule_id, row.user_id, row.minutes, day, row.event_id)):
            raise ValidationError(CONFLICT)
        stop = start + timedelta(minutes=row.minutes)
        try:
            with self.env.cr.savepoint():
                super(Booking, row).write({'start_at': start, 'stop_at': stop, 'proposed_at': False})
                row._calendar(row.user_id).browse(row.event_id.id).write({'start': start, 'stop': stop})
        except ExclusionViolation as exc:
            raise ValidationError(CONFLICT) from exc
        return True

    def action_move(self):
        return self._change_time()

    def action_cancel(self):
        row = self._lock_booking()
        if row.start_at <= fields.Datetime.now():
            raise UserError('This appointment has already started.')
        with self.env.cr.savepoint():
            row._calendar(row.user_id).browse(row.event_id.id).write({'active': False})
            super(Booking, row).write({'state': 'canceled', 'proposed_at': False})
        return True

    def action_finish(self):
        row = self._lock_booking()
        if row.stop_at > fields.Datetime.now():
            raise UserError('Wait until the appointment ends to mark it completed.')
        super(Booking, row).write({'state': 'done', 'proposed_at': False})
        return True


class CalendarEvent(models.Model):
    _inherit = 'calendar.event'

    def write(self, vals):
        if (self.env.context.get('telnyx_booking_sync') is not SYNC and GUARDED.intersection(vals)
                and self.env[BOOKING].sudo().search_count([('event_id', 'in', self.ids)], limit=1)):
            raise UserError('Use Telnyx → Appointments to manage this reservation.')
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _keep_linked_booking(self):
        if self.env[BOOKING].sudo().search_count([('event_id', 'in', self.ids)], limit=1):
            raise UserError('Manage this reservation in Telnyx → Appointments.')
