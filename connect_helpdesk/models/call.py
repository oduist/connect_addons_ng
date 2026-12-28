import logging

from psycopg2.extensions import TransactionRollbackError

from odoo import api, fields, models
from odoo.exceptions import ValidationError

from odoo.addons.connect.compat import check_access
from odoo.addons.connect.models.res_partner import strip_number
from odoo.addons.connect.models.settings import debug, MAX_EXTEN_LEN

logger = logging.getLogger(__name__)


class HelpdeskCall(models.Model):
    _inherit = 'connect.call'

    ticket = fields.Many2one(
        'helpdesk.ticket', ondelete='set null', tracking=True,
    )
    # Later call events must not restore a link that somebody removed.
    ticket_unlinked = fields.Boolean(copy=False, readonly=True)
    ref = fields.Reference(selection_add=[('helpdesk.ticket', 'Ticket')])

    @api.constrains('ticket', 'routing_company_id')
    def _check_ticket_company(self):
        for call in self:
            call._check_routed_document(call.ticket)

    @api.depends('ticket')
    def _get_ref(self):
        for rec in self:
            if rec.ticket:
                rec.ref = 'helpdesk.ticket,{}'.format(rec.ticket.id)
            else:
                super(HelpdeskCall, rec)._get_ref()

    @api.model_create_multi
    def create(self, vals_list):
        calls = super().create(vals_list)
        # The ticket can also come from a context default.
        calls._check_ticket_access(calls.sudo().ticket)
        return calls

    def write(self, vals):
        if 'ticket' in vals:
            ticket = self.env['helpdesk.ticket'].browse(vals['ticket'] or [])
            if any(call.ticket != ticket for call in self.sudo()):
                self._check_ticket_access(ticket)
            vals = dict(vals, ticket_unlinked=not vals['ticket'])
        return super().write(vals)

    def _check_ticket_access(self, tickets):
        # Not a constraint: Odoo 19 runs constraints as superuser. Call events
        # also run as superuser, and their lookup already scopes the ticket.
        if tickets and not self.env.su:
            check_access(tickets.with_env(self.env), 'read')

    def _mail_track(self, tracked_fields, initial_values):
        # Odoo names the old ticket with the rights of the user who removed it.
        # A Connect user may unlink a ticket they cannot read.
        if initial_values.get('ticket'):
            initial_values = dict(initial_values, ticket=initial_values['ticket'].sudo())
        return super()._mail_track(tracked_fields, initial_values)

    def _get_origin_ticket(self):
        """Return the ticket a click-to-call started from, if this call may use it."""
        self.ensure_one()
        tickets = self.env['helpdesk.ticket']
        origin = self._get_origin_record()
        if not origin or origin._name != 'helpdesk.ticket':
            return tickets
        try:
            self._check_routed_document(origin)
        except ValidationError:
            return tickets
        return origin

    def _find_ticket(self):
        """Return the ticket this call may be linked to automatically."""
        self.ensure_one()
        tickets = self._routed_business_model('helpdesk.ticket')
        if self.ticket_unlinked:
            return tickets
        ticket = self._get_origin_ticket()
        number = self._get_contact_number()
        if number and not ticket:
            ticket = tickets.get_ticket_by_number(number)
        return ticket

    def _match_call_records(self):
        super()._match_call_records()
        call = self
        try:
            with self.env.cr.savepoint():
                if not call.ticket:
                    ticket = call._find_ticket()
                    if ticket:
                        debug(self, 'Call {} assign <{}> "{}"'.format(
                            call.id, ticket.id, ticket.name,
                        ))
                        call.ticket = ticket
        except TransactionRollbackError:
            raise
        except Exception:
            logger.exception('Helpdesk call matching error:')

    def register_call(self, channel, params):
        try:
            with self.env.cr.savepoint():
                channel.call.sudo()._auto_create_ticket()
        except TransactionRollbackError:
            # Entering the savepoint flushes pending call updates. A
            # conflict there requires a fresh transaction from Odoo.
            raise
        except Exception:
            logger.exception('Auto create ticket error (handled):')
        return super().register_call(channel, params)

    def _auto_create_ticket(self):
        self.ensure_one()
        if self.ticket:
            debug(self, '{} ticket already set: {}'.format(self.id, self.ticket))
            return False
        if self.ticket_unlinked:
            debug(self, 'Ticket was unlinked from call {}'.format(self.id))
            return False
        if not self.direction:
            debug(self, 'Call direction undefined for: {}'.format(self.id))
            return False
        Settings = self.env['connect.settings']
        in_calls = Settings.get_param('auto_create_tickets_for_in_calls')
        in_answered = Settings.get_param('auto_create_tickets_for_in_answered_calls')
        in_missed = Settings.get_param('auto_create_tickets_for_in_missed_calls')
        in_unknown = Settings.get_param('auto_create_tickets_for_in_unknown_callers')
        out_calls = Settings.get_param('auto_create_tickets_for_out_calls')
        out_answered = Settings.get_param('auto_create_tickets_for_out_answered_calls')
        out_missed = Settings.get_param('auto_create_tickets_for_out_missed_calls')
        default_team = Settings.get_param('auto_create_tickets_team')
        default_user = Settings.get_param('auto_create_tickets_user')
        data = {}
        if self.direction == 'incoming':
            if not in_calls:
                debug(self, 'Autocreate not enabled for incoming calls')
                return False
            if self.status == 'completed' and in_answered:
                debug(self, 'Creating a ticket for answered incoming call.')
            elif self.status != 'completed' and in_missed:
                debug(self, 'Creating a ticket for missed incoming call.')
            elif not self.partner and in_unknown:
                debug(self, 'Creating a ticket for unknown incoming caller.')
            else:
                debug(self, 'No helpdesk call auto create rule matched for {}'.format(self.id))
                return False
            # The PBX user may belong to someone else by now, so the account
            # recorded on the call goes first.
            user_id = (self.answered_user.id or self.answered_pbx_user.user.id
                       or self.called_pbx_users[:1].user.id or default_user.id)
            data = {
                'name': self.partner.name or self.caller or self.name,
                'partner_id': self.partner.id,
                'user_id': user_id,
            }
        elif self.direction == 'outgoing':
            if not out_calls:
                debug(self, 'Autocreate not enabled for outgoing calls')
                return False
            if self.called_pbx_users:
                debug(self, 'Autocreate skip "out" call to local users')
                return False
            if not self.partner and len(strip_number(self.called or '')) <= MAX_EXTEN_LEN:
                debug(self, 'Autocreate skip "out" call to an extension or service code')
                return False
            if self.status == 'completed' and out_answered:
                debug(self, 'Creating a ticket for answered outgoing call.')
            elif self.status != 'completed' and out_missed:
                debug(self, 'Creating a ticket for missed outgoing call.')
            else:
                debug(self, 'No outgoing rule matched for {}'.format(self.id))
                return False
            user_id = self.caller_user.id or (
                default_user.id if default_user else False
            )
            data = {
                'name': self.partner.name or self.called or self.name,
                'partner_id': self.partner.id,
                'user_id': user_id,
            }
        if data:
            number = self._get_contact_number()
            tickets = self._routed_business_model('helpdesk.ticket')
            if not self.partner and tickets._connect_phone_digits(number):
                data['partner_phone'] = number
            if self.sudo().routing_company_id:
                team = tickets._connect_routing_team(tickets.env.company)
                if not team:
                    debug(self, 'Choose a Helpdesk team for the company of call {}'.format(self.id))
                    return False
                data.update(team_id=team.id, user_id=self._routed_assignee(data['user_id']))
            elif default_team:
                data['team_id'] = default_team.id
            debug(self, 'Ticket create data: {}'.format(data))
            ticket = tickets.create(data)
            debug(self, 'Set ticket {} for call {}'.format(ticket.id, self.id))
            self.ticket = ticket
            return True
        return False

    def create_ticket_button(self):
        self.ensure_one()
        number = self._get_contact_number()
        tickets = self._routed_business_model('helpdesk.ticket')
        if not self.ticket:
            ticket = self._find_ticket()
            if ticket:
                self.ticket = ticket
        company = tickets.env.company if self.sudo().routing_company_id else False
        context = {'allowed_company_ids': [company.id]} if company else {}
        if not self.ticket:
            # Only a new ticket links back. On an existing ticket the call ID would
            # make a contact created from the form the caller of an unmatched call.
            context.update(connect_call_id=self.id, connect_ticket_call_id=self.id,
                           default_partner_id=self.partner.id)
            if tickets._connect_phone_digits(number):
                context['default_partner_phone'] = number
            if company:
                context['default_team_id'] = tickets._connect_routing_team(company).id
        return {
            'type': 'ir.actions.act_window',
            'res_model': 'helpdesk.ticket',
            'res_id': self.ticket.id,
            'name': self.ticket.name if self.ticket else 'New ticket',
            'view_mode': 'form',
            'target': 'current',
            'context': context,
        }

    def unlink_ticket(self):
        self.ensure_one()
        self.ticket = False

    def get_widget_fields(self):
        fields = super().get_widget_fields()
        fields.append('ticket')
        return fields

    def _get_registration_targets(self):
        targets = super()._get_registration_targets()
        record = self.ticket
        if record:
            # Posting runs as superuser. Resolving the contact must not fail
            # for a user who cannot read a ticket of a private team.
            targets.append(record.sudo())
        return targets
