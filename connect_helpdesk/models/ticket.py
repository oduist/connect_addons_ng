from odoo.addons.connect.compat import group_rows, has_access
import logging

from odoo import api, fields, models

from odoo.addons.connect.models.settings import debug, MAX_EXTEN_LEN
from odoo.addons.connect.models.res_partner import format_number, strip_number

logger = logging.getLogger(__name__)

# Twilio spells the label of a hidden caller on a phone keypad: ANONYMOUS,
# RESTRICTED, BLOCKED, UNKNOWN and UNAVAILABLE.
WITHHELD_NUMBERS = ('+266696687', '+7378742833', '+2562533', '+8656696', '+86282452253')


class Ticket(models.Model):
    _inherit = 'helpdesk.ticket'

    # Helpdesk users without a Connect role must still be able to read whole tickets.
    connect_calls = fields.One2many('connect.call', 'ticket', groups='connect.group_user')
    connect_calls_count = fields.Integer(
        compute='_get_connect_calls_count', string='Calls',
    )
    phone_normalized = fields.Char(
        compute='_get_phone_normalized', index=True, store=True,
    )

    @api.depends('connect_calls')
    @api.depends_context('uid')
    def _get_connect_calls_count(self):
        if not has_access(self.env['connect.call'], 'read'):
            # Helpdesk users do not need a Connect role to read tickets.
            self.connect_calls_count = 0
            return
        counts = dict(group_rows(self.env['connect.call'],
            [('ticket', 'in', self.ids)], ['ticket'], ['__count']))
        for rec in self:
            rec.connect_calls_count = counts.get(rec._origin, 0)

    @api.depends('partner_phone', 'partner_id.country_id', 'company_id.country_id')
    def _get_phone_normalized(self):
        raw = self.env['connect.settings'].sudo().get_param('disable_phone_format')
        for rec in self:
            if rec.partner_phone:
                phone = rec.partner_phone
                if not raw:
                    country = (rec.partner_id.country_id or rec.company_id.country_id
                               or self.env.company.country_id)
                    phone = format_number(self, phone, country.code)
                rec.phone_normalized = '+{}'.format(strip_number(phone))
            else:
                rec.phone_normalized = ''

    @api.model_create_multi
    def create(self, vals_list):
        recs = super().create(vals_list)
        # connect_call_id is not enough: contacts opened from a call carry it too,
        # and a ticket created from those is not about the call.
        call_id = self.env.context.get('connect_ticket_call_id')
        if call_id and recs:
            # The context comes from the client. A deleted or hidden call must
            # not block the new ticket.
            call = self.env['connect.call'].browse(call_id).exists()
            if call and has_access(call, 'read') and not call.ticket:
                call.ticket = recs[0]
        return recs

    @api.model
    def _connect_routing_team(self, company):
        """An elevated Helpdesk default may select any company's team."""
        teams = self.env['helpdesk.team'].with_context(active_test=True)
        default = self.env['connect.settings'].get_param('auto_create_tickets_team')
        domain = [('company_id', '=', company.id), ('active', '=', True)]
        if default:
            selected = teams.search(domain + [('id', '=', default.id)], limit=1)
            if selected:
                return selected
        candidates = teams.search(domain, limit=2)
        return candidates if len(candidates) == 1 else teams

    def _search_ticket_by_number(self, number):
        open_stages_ids = self.env['helpdesk.stage'].sudo().search(
            [('fold', '=', False)],
        ).ids
        domain = [
            ('company_id', 'in', [False, self.env.company.id]),
            ('active', '=', True),
            '|',
            ('stage_id', 'in', open_stages_ids),
            ('stage_id', '=', False),
            ('phone_normalized', '=', number),
        ]
        if self.env.context.get('connect_scoped_call'):
            domain.extend([('company_id', '=', self.env.company.id), '|',
                           ('partner_id', '=', False), ('partner_id.company_id', 'in', [False, self.env.company.id])])
        found = self.search(domain, order='id desc')
        if len(found) > 1:
            logger.warning(
                '[CONNECT_HELPDESK] MULTIPLE OPEN TICKETS FOUND BY NUMBER: %s, '
                'SELECTING THE 1ST', found.ids,
            )
        debug(self, 'Number {} belongs to tickets: {}'.format(
            number, found.mapped('id'),
        ))
        return found[:1]

    @api.model
    def _connect_phone_digits(self, number):
        """Digits of a phone number, or False for a withheld caller."""
        # Withheld callers are different people, so they share no ticket.
        if number in WITHHELD_NUMBERS:
            return False
        digits = strip_number(number)
        return digits if digits and digits.isdigit() else False

    def get_ticket_by_number(self, number, country=None):
        digits = self._connect_phone_digits(number)
        if not digits or len(digits) <= MAX_EXTEN_LEN:
            debug(self, 'Ticket by number {}: skip search'.format(number))
            return self.env['helpdesk.ticket']
        e164 = format_number(self, number, country or self.env.company.country_id.code)
        # Without its leading zero a local number can look like a number of another
        # country, so the reading in the company's country goes first.
        for candidate in dict.fromkeys(['+' + strip_number(e164), '+' + digits, digits]):
            ticket = self._search_ticket_by_number(candidate)
            if ticket:
                return ticket
        return self.env['helpdesk.ticket']
