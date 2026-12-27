from odoo import fields, models


class CalendarEvent(models.Model):
    _inherit = 'calendar.event'

    elevenlabs_booking_partner_id = fields.Many2one(
        'res.partner', readonly=True, index=True, copy=False, ondelete='set null',
        groups='connect.group_admin')
    elevenlabs_booking_company_id = fields.Many2one(
        'res.company', readonly=True, index=True, copy=False, ondelete='set null',
        groups='connect.group_admin')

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
