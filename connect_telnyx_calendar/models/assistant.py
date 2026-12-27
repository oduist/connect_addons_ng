"""Opt-in booking tools on the existing authenticated assistant route."""
from odoo.addons.connect import compat
from datetime import date, datetime
import re

from psycopg2.errors import DeadlockDetected, LockNotAvailable, SerializationFailure

from odoo import _ as translate
from odoo import api, fields, models
from odoo.exceptions import UserError, ValidationError

from odoo.addons.connect_telnyx.models.flow_graph import E164
from .booking import ADMIN, BOOKING, clock_occurrence, free_times, local, utc


TOOLS = {'find_booking_slots', 'book_appointment', 'move_appointment', 'cancel_appointment'}
OPTIONS = {'booking_enabled', 'booking_employee', 'booking_company', 'booking_schedule', 'booking_minutes',
           'booking_sms_sender', 'booking_sms_minutes'}
STAMP = re.compile(r'\d{4}-\d\d-\d\dT\d\d:\d\d(?::\d\d)?(?:Z|[+-]\d\d:\d\d)')


class Assistant(models.Model):
    _inherit = 'connect.telnyx.ai_assistant'

    booking_enabled = fields.Boolean('Offer appointments', groups=ADMIN, copy=False)
    booking_employee = fields.Many2one('connect.user', 'Calendar owner', groups=ADMIN, ondelete='restrict')
    booking_company = fields.Many2one('res.company', 'Company', groups=ADMIN, ondelete='restrict')
    booking_schedule = fields.Many2one('connect.schedule', 'Availability', groups=ADMIN, ondelete='restrict')
    booking_minutes = fields.Integer('Appointment length (minutes)', default=30, groups=ADMIN)

    booking_sms_sender = fields.Many2one('connect.telnyx.number', 'Send reminder from', groups=ADMIN,
                                          ondelete='restrict', copy=False)
    booking_sms_minutes = fields.Integer('Minutes before appointment', default=1440, groups=ADMIN)

    def _local_voice_writes(self):
        return super()._local_voice_writes() | (TOOLS - {'find_booking_slots'})

    def _prepare_voice_tool(self, call, tool_name, payload):
        if not super()._prepare_voice_tool(call, tool_name, payload):
            return False
        if (tool_name in ('book_appointment', 'move_appointment') and payload.get('confirmed') is True
                and self.booking_enabled and self.booking_employee
                and call._telnyx_route_company() == self.booking_company):
            # A competing request must retry before the calendar sees a stale snapshot.
            self.env[BOOKING]._lock_staff_time(self.booking_employee.user)
        return True

    def _sms_profile(self):
        self.ensure_one()
        number = self.booking_sms_sender
        settings = self.env['connect.settings'].sudo()
        profile = settings.get_param('telnyx_messaging_profile_id')
        current = self.env['connect.telnyx.sms.profile']._current()
        if current and current.snapshot and (not current.enabled or not any(
                item['number'] == number.phone_number and item['company'] == self.booking_company.id
                for item in current.snapshot.get('attached', []))):
            return False
        if (not self.active or not self.booking_enabled or not number or not number.active
                or number.is_ignored or number.released_at or number._release_pending()
                or number.routing_company_id != self.booking_company
                or not E164.fullmatch(number.phone_number or '') or not profile
                or not settings.get_param('telnyx_verify_requests')
                or current._blocked_automation()
                or number.phone_number in self.env['connect.telnyx.ai.messaging']._dedicated_numbers()
                or compat.search_count(self.env['connect.telnyx.number'].sudo(), [
                    ('phone_number', '=', number.phone_number)], limit=2) != 1):
            return False
        return profile

    @api.model
    def _telnyx_remote_fields(self):
        return super()._telnyx_remote_fields() | OPTIONS

    def _booking_config(self):
        self.ensure_one()
        user, company, schedule = self.booking_employee.user, self.booking_company, self.booking_schedule
        if self._redaction():
            raise ValidationError('Disable appointments before enabling recording redaction.')
        if self.receptionist_mode == 'employee':
            raise ValidationError('Disable appointments before using an employee assistant.')
        if not self.booking_enabled:
            raise ValidationError('This assistant does not accept appointments.')
        if (not self.booking_employee.active or not user or not user.active or user.share
                or not company or company not in user.company_ids
                or not (user.has_group('connect.group_user') or user.has_group(ADMIN))
                or not schedule or (schedule.calendar_id.company_id and schedule.calendar_id.company_id != company)):
            raise ValidationError('Choose an active staff member and an availability schedule in the same company.')
        if not 15 <= self.booking_minutes <= 180 or self.booking_minutes % 15:
            raise ValidationError('Use a multiple of 15 minutes between 15 and 180.')
        return user, schedule, company, self.booking_minutes

    @api.constrains('recording_redaction', 'receptionist_mode', *sorted(OPTIONS))
    def _check_booking_config(self):
        for rec in self.sudo().filtered('booking_enabled'):
            rec._booking_config()
            if rec.booking_sms_sender and (not rec._sms_profile() or not 15 <= rec.booking_sms_minutes <= 10080):
                raise ValidationError('Use one active company SMS number on the ordinary messaging profile, '
                                      'enable signed requests and choose 15 minutes to 7 days.')

    def unlink(self):
        if compat.search_count(self.env[BOOKING].sudo(), [('assistant_id', 'in', self.ids)], limit=1):
            raise UserError('Keep the assistant while it has appointment history. Archive it instead.')
        return super().unlink()

    def _partner_values(self, partner, match_count=None, fallback_user=None):
        data = super()._partner_values(partner, match_count=match_count, fallback_user=fallback_user)
        if self.sudo().booking_enabled:
            data['odoo_now_utc'] = fields.Datetime.now().isoformat() + 'Z'
        return data

    def _remote_payload(self):
        # Also guard assistants configured before the constraint was introduced.
        if self.sudo().booking_enabled:
            self.sudo()._booking_config()
        return super()._remote_payload()

    def _effective_instructions(self):
        instructions = super()._effective_instructions()
        if self.sudo().booking_enabled:
            tz = self.sudo().booking_schedule._get_tz().zone
            instructions += (
                '\nAppointment policy:\n'
                '- Offer appointments in %s time. The current time is {{odoo_now_utc}}. '
                'Ask for the date and service and use find_booking_slots. Only offer returned times. '
                'Never guess availability. Confirm the local date, time, time zone and service aloud. '
                'For any start listed in repeated_times, say whether it is before or after the clock '
                'change and confirm that exact occurrence, even if only one is offered. '
                'Require an explicit yes before booking or changing an appointment. Pass the exact '
                'returned start with its UTC offset. Only confirm success after the tool returns ok. '
                'Read the reference digit by digit, including leading zeroes. For a move or cancellation '
                'ask for the eight-digit reference. If a slot is taken, offer a new search. '
                'If identity cannot be verified offer a human callback.' % tz)
            if self.sudo().booking_sms_sender:
                instructions += (
                    '\nAsk separately whether the caller wants one appointment reminder by text '
                    'at this calling number. Only set sms_confirmed after an explicit yes. '
                    'Never require a text reminder to reserve a time. Only confirm a reminder '
                    'when the booking result says sms_reminder is scheduled.')
        return instructions

    def _tool_payload(self):
        tools = super()._tool_payload()
        if not self.sudo().booking_enabled:
            return tools
        start = {'type': 'string', 'description': 'Exact ISO start with UTC offset returned by find_booking_slots.'}
        confirmation = {'type': 'boolean', 'description': 'True only after an explicit yes to this exact change.'}
        reference = {'type': 'string', 'description': 'Eight digits from the caller including leading zeroes.'}
        extra = {}
        if self.sudo().booking_sms_sender:
            extra['sms_confirmed'] = {'type': 'boolean', 'description':
                'True only after separate permission for one SMS reminder at the calling number.'}
        tools.extend([
            self._webhook_tool('find_booking_slots', 'Find available appointment times on one local date.', {
                'date': {'type': 'string', 'description': 'Local date YYYY-MM-DD.'},
                'after': {'type': 'string', 'description': 'Optional local earliest time HH:MM.'}}, ['date']),
            self._webhook_tool('book_appointment', 'Book an explicitly confirmed service and time.', {
                'service': {'type': 'string', 'description': 'Short service name without contact details.'},
                'start': start, 'confirmed': confirmation, **extra}, ['start', 'service', 'confirmed']),
            self._webhook_tool('move_appointment', 'Move a confirmed booking from the same caller.', {
                'reference': reference, 'start': start, 'confirmed': confirmation},
                ['reference', 'start', 'confirmed']),
            self._webhook_tool('cancel_appointment', 'Cancel the verified booking after confirmation.', {
                'reference': reference, 'confirmed': confirmation}, ['reference', 'confirmed']),
        ])
        return tools

    def _execute_tool(self, tool_name, payload, call_control_id=None):
        if tool_name not in TOOLS:
            return super()._execute_tool(tool_name, payload, call_control_id)
        self.ensure_one()
        assistant = self.sudo()
        if not assistant.active or not assistant.booking_enabled or not isinstance(payload, dict):
            return {'ok': False, 'error': 'booking_unavailable'}
        call = assistant._voice_tool_call(call_control_id)
        company = assistant.booking_company
        if (not call or call.direction != 'incoming' or call.telnyx_ai_assistant != assistant
                or call._telnyx_route_company() != company or not E164.fullmatch(call.caller or '')
                or (call.telnyx_call_sid and call.telnyx_call_sid != call_control_id)
                or call.answered_user
                or call.channels.filtered(lambda child: child.parent_channel and child.status == 'in-progress')
                or not call._telnyx_ai_line_active()):
            return {'ok': False, 'error': 'call_not_found'}
        try:
            with self.env.cr.savepoint():
                return assistant.with_context({}, allowed_company_ids=[company.id])._handle_booking(
                    tool_name, payload, call)
        except (ValueError, TypeError, OverflowError):
            return {'ok': False, 'error': 'invalid_date_or_time'}
        except (UserError, DeadlockDetected, LockNotAvailable, SerializationFailure):
            return {'ok': False, 'error': 'booking_unavailable'}

    def _handle_booking(self, action, data, call):
        if action == 'cancel_appointment':
            # Releasing an existing reservation does not require an available organizer.
            company = self.booking_company
            if not company:
                return {'ok': False, 'error': 'booking_unavailable'}
        else:
            user, schedule, company, minutes = self._booking_config()
            tz = schedule._get_tz()
        bookings = self.env[BOOKING]
        if action == 'find_booking_slots':
            day = date.fromisoformat(data.get('date', ''))
            # Voice models can send an empty placeholder for the optional time.
            after = data.get('after')
            after = datetime.strptime('00:00' if after in (None, '') else after, '%H:%M').time()
            slots = (local(slot, tz) for slot in free_times(self.env, schedule, user, minutes, day))
            offered = [slot for slot in slots if slot.time() >= after][:5]
            result = {'ok': True, 'timezone': tz.zone, 'minutes': minutes,
                      'slots': [slot.isoformat() for slot in offered]}
            repeated = {slot.isoformat(): occurrence for slot in offered
                        if (occurrence := clock_occurrence(slot, tz))}
            if repeated:
                result['repeated_times'] = repeated
            return result
        if data.get('confirmed') is not True:
            return {'ok': False, 'error': 'confirmation_required'}
        if action != 'cancel_appointment':
            value = data.get('start')
            if not isinstance(value, str) or not STAMP.fullmatch(value):
                return {'ok': False, 'error': 'invalid_date_or_time'}
            stamp = datetime.fromisoformat(value.replace('Z', '+00:00'))
            start = utc(stamp)
            if local(start, tz).utcoffset() != stamp.utcoffset():
                return {'ok': False, 'error': 'invalid_date_or_time'}
        if action == 'book_appointment':
            service = data.get('service')
            if not isinstance(service, str) or not 1 <= len(service.strip()) <= 120:
                return {'ok': False, 'error': 'service_required'}
            row = bookings.search([('source_call_id', '=', call.id)], limit=1)
            if row:
                if (row.assistant_id != self or row.company_id != company or row.phone != call.caller
                        or row.state != 'booked' or row.start_at != start or row.name != service.strip()):
                    return {'ok': False, 'error': 'already_requested'}
            else:
                row = bookings.create({
                    'name': service.strip(), 'phone': call.caller, 'source_call_id': call.id,
                    'start_at': start, 'assistant_id': self.id,
                })
                if data.get('sms_confirmed') is True and self.booking_sms_sender:
                    row._plan_sms('caller')
        else:
            ref = data.get('reference')
            if not isinstance(ref, str) or not re.fullmatch('[0-9]{8}', ref):
                return {'ok': False, 'error': 'booking_not_found'}
            domain = [
                ('company_id', '=', company.id), ('assistant_id', '=', self.id), ('phone', '=', call.caller),
                ('reference', '=', ref)]
            if action == 'cancel_appointment':
                domain.extend(['|', ('state', '=', 'booked'), '&', ('state', '=', 'canceled'),
                               ('cancel_call_id', '=', call.id)])
            else:
                domain.append(('state', '=', 'booked'))
            row = bookings.search(domain, limit=1)
            if not row:
                return {'ok': False, 'error': 'booking_not_found'}
            if action == 'cancel_appointment':
                if row.state == 'booked':
                    row._cancel_visit(call)
            else:
                if row.user_id != user or row.schedule_id != schedule or row.minutes != minutes:
                    return {'ok': False, 'error': 'booking_unavailable'}
                row._change_time(start)
        return {'ok': True, 'reference': row.reference, 'state': row.state,
                'sms_reminder': row.sms_state,
                'start': local(row.start_at, row.schedule_id._get_tz()).isoformat()}


class Number(models.Model):
    _inherit = 'connect.telnyx.number'

    def _check_unused(self, remote, account):
        super()._check_unused(remote, account)
        # Assistants in other companies or the archive also keep this link after the permanent release.
        if compat.search_count(self.env['connect.telnyx.ai_assistant'].sudo().with_context(active_test=False), [
                ('booking_sms_sender', '=', self.id)], limit=1):
            raise UserError(translate(
                'Choose another appointment reminder sender on the AI assistants before releasing this number.'))


class AccountChange(models.Model):
    _inherit = 'connect.settings'

    def _check_telnyx_booking_history(self):
        # Account reset removes all assistants across companies, including archived ones.
        if compat.search_count(self.env[BOOKING].sudo(), [], limit=1):
            raise ValidationError(translate(
                'Appointment history requires the original Telnyx assistants. '
                'Account switching is unavailable in this database.'))

    def _telnyx_account_preview(self, key, public):
        result = super()._telnyx_account_preview(key, public)
        if result[0]['switching']:
            self._check_telnyx_booking_history()
        return result

    def _telnyx_reset_bindings(self):
        self.ensure_one()
        self._check_telnyx_booking_history()
        # Numbers go before assistants. Disable booking on these retiring assistants
        # so an obsolete staff assignment cannot prevent clearing the sender.
        assistants = self.env['connect.telnyx.ai_assistant'].with_context(
            active_test=False, skip_telnyx_ai_sync=True, skip_telnyx_sync=True)
        assistants.search([('booking_sms_sender', '!=', False)]).write({
            'booking_enabled': False, 'booking_sms_sender': False,
        })
        return super()._telnyx_reset_bindings()
