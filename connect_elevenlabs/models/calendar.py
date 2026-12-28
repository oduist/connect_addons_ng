from datetime import datetime, time, timedelta, timezone

import pytz

from odoo import api, fields, models


class CalendarEvent(models.Model):
    _inherit = 'calendar.event'

    elevenlabs_booking_partner_id = fields.Many2one(
        'res.partner', readonly=True, index=True, copy=False, ondelete='set null',
        groups='connect.group_admin')
    elevenlabs_booking_company_id = fields.Many2one(
        'res.company', readonly=True, index=True, copy=False, ondelete='set null',
        groups='connect.group_admin')

    @api.model
    def _elevenlabs_busy(self, organizer, start, stop):
        """Return the organizer's sorted busy intervals between two UTC times."""
        partner = organizer.partner_id
        # A day off is a day where the organizer lives, not where the caller does.
        tz = pytz.timezone(partner.tz or 'UTC')
        # All-day events store fixed hours instead of UTC times, so widen the search.
        events = self.search([
            ('show_as', '!=', 'free'), '|', ('user_id', '=', organizer.id), ('partner_ids', 'in', partner.ids),
            ('start', '<', stop + timedelta(days=1)), ('stop', '>', start - timedelta(days=1)),
        ])

        def midnight(day):
            value = datetime.combine(day, time.min)
            try:
                value = tz.localize(value, is_dst=None)
            except pytz.InvalidTimeError as exc:
                # The clock changes at midnight. The day starts at the first valid instant.
                value = tz.localize(value, is_dst=isinstance(exc, pytz.AmbiguousTimeError))
            return value.astimezone(timezone.utc).replace(tzinfo=None)

        busy = []
        for event in events:
            # A declined invitation stays on the event. The organizer still owns the slot.
            if event.user_id != organizer and any(
                    attendee.partner_id == partner and attendee.state == 'declined'
                    for attendee in event.attendee_ids):
                continue
            begin, end = event.start, event.stop
            if event.allday:
                begin, end = midnight(event.start_date), midnight(event.stop_date + timedelta(days=1))
            if begin < stop and end > start:
                busy.append((begin, end))
        return sorted(busy)

    def _elevenlabs_bookings(self, call, event_id=None):
        """Only expose single appointments booked for this caller through Connect."""
        partner = call.partner
        company = call.elevenlabs_agent.company_id
        domain = [
            ('elevenlabs_booking_partner_id', '=', partner.id),
            ('elevenlabs_booking_company_id', '=', company.id),
            ('partner_ids', 'in', partner.ids), ('user_id', '!=', False),
            ('recurrency', '=', False), ('recurrence_id', '=', False),
        ]
        if event_id:
            domain.append(('id', '=', event_id))
        return self.search(domain, order='start desc').filtered(
            lambda event: company in event.user_id.company_ids and
            not (event.partner_ids - partner - event.user_id.partner_id))
