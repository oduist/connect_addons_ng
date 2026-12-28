# -*- coding: utf-8 -*-

from lxml import html
from werkzeug.exceptions import BadRequest, NotFound

from odoo import http
from odoo.addons.connect_elevenlabs.controllers.main import ConnectElevenlabsController
from odoo.tools import html2plaintext, plaintext2html


class ConnectElevenlabsHelpdeskController(ConnectElevenlabsController):

    def _record_id(self, value):
        number = self._tool_id(value)
        if not number:
            raise BadRequest('Invalid record ID')
        return number

    def _tool_request(self):
        data = self._tool_payload()
        call_id = self._record_id(data.get('call_id'))
        call = http.request.env['connect.call'].sudo()._elevenlabs_tool_call(dict(data, call_id=call_id))
        if not call:
            raise NotFound()
        if 'partner_id' in data and data['partner_id'] != '':
            partner_id = self._record_id(data['partner_id'])
            # Initiation can suggest a contact that is not on the call, such as
            # the employee who dialed or the owner of the calling number. It must
            # not grant or block access, also when the customer is added later.
            if call.partner and partner_id not in (call.partner | call.caller_user.partner_id).ids:
                # An incoming caller is the customer, so another contact is a mismatch.
                suggested = call.direction in ('outgoing', 'internal') and call._elevenlabs_partner(
                    call.caller, call.elevenlabs_agent.company_id)
                if not suggested or partner_id != suggested.id:
                    raise NotFound()
        return data, call

    @staticmethod
    def _text_value(data, key):
        value = data.get(key)
        if value is None:
            return ''
        if isinstance(value, bool) or not isinstance(value, (str, int, float)):
            raise BadRequest('Expected text for %s' % key)
        return str(value).strip()

    @staticmethod
    def _description_text(ticket):
        if not ticket.description:
            return ''
        # Numbered references would come back as text in the next update and
        # expose access tokens of images and links.
        tree = html.fragment_fromstring(ticket.description, create_parent='div')
        for node in tree.iter('a', 'img'):
            node.attrib.pop('href', None)
            node.attrib.pop('src', None)
        return html2plaintext(html.tostring(tree, encoding='unicode')).strip()

    @staticmethod
    def _caller_phone(call):
        phone = call.called if call.direction == 'outgoing' else call.caller
        # A withheld or display-only caller has no number to call back.
        return phone if http.request.env['helpdesk.ticket'].sudo()._connect_phone_digits(phone) else False

    def _ticket(self, data, call):
        ticket_id = self._record_id(data.get('ticket_id'))
        ticket = http.request.env['helpdesk.ticket'].sudo().with_company(
            call.elevenlabs_agent.company_id).browse(ticket_id).exists()
        if ticket and ticket.company_id and ticket.company_id != call.elevenlabs_agent.company_id:
            return ticket.browse()
        if ticket and call.partner and ticket.partner_id == call.partner:
            return ticket
        if ticket and not call.partner and not ticket.partner_id and call.ticket == ticket:
            return ticket
        return ticket.browse()

    @staticmethod
    def _priority(data):
        priority = str(data['priority'])
        if priority not in ('0', '1', '2', '3'):
            raise BadRequest('Invalid priority')
        return priority

    @http.route('/connect_elevenlabs_helpdesk/create_ticket', methods=['POST'], type='http',
                auth='public', csrf=False)
    def helpdesk_create_ticket(self):
        data, call = self._tool_request()
        partner = call.partner
        company = call.elevenlabs_agent.company_id
        teams = http.request.env['helpdesk.team'].sudo().with_company(company)
        domain = [('company_id', 'in', [False, company.id])]
        team_name = self._text_value(data, 'team_name')
        if team_name:
            team = teams.search(domain + [('name', '=', team_name)], limit=2)
            if len(team) != 1:
                return http.request.make_json_response({'error': 'Unknown or ambiguous team'})
        else:
            # The stock sudo default can choose a team in an unrelated company.
            team = teams.search([('company_id', '=', company.id)], limit=1) or teams.search(domain, limit=1)
        if not team:
            return http.request.make_json_response({'error': 'No helpdesk team in this company'})
        tickets = http.request.env['helpdesk.ticket'].sudo().with_company(company)
        description = self._text_value(data, 'description')
        ticket_vals = {
            'name': self._text_value(data, 'subject') or 'Ticket from phone call',
            'description': plaintext2html(description) if description else False,
            'partner_id': partner.id if partner else False,
            'team_id': team.id,
            # A supplied email could auto-link an anonymous ticket to another partner.
            'partner_email': partner.email if partner else False,
            'partner_phone': partner.phone or self._caller_phone(call),
        }
        if data.get('priority') not in (None, ''):
            ticket_vals['priority'] = self._priority(data)
        ticket = tickets.with_context(connect_ticket_call_id=call.id).create(ticket_vals)
        call.ticket = ticket.id
        return http.request.make_json_response({
            'ticket_id': ticket.id,
            'ticket_number': ticket.id,
            'ticket_name': ticket.name,
            'message': 'Ticket created successfully'
        })

    @http.route('/connect_elevenlabs_helpdesk/search_tickets', methods=['POST'], type='http',
                auth='public', csrf=False)
    def helpdesk_search_tickets(self):
        data, call = self._tool_request()
        if not call.partner:
            return http.request.make_json_response({'tickets': []})
        domain = [('partner_id', '=', call.partner.id), ('company_id', 'in', [False, call.elevenlabs_agent.company_id.id])]
        if data.get('only_open') is not None and not isinstance(data['only_open'], bool):
            raise BadRequest('Expected a boolean for only_open')
        if data.get('only_open'):
            domain += ['|', ('stage_id', '=', False), ('stage_id.fold', '=', False)]
        tickets = http.request.env['helpdesk.ticket'].sudo().search(domain, order='id desc', limit=10)
        if not tickets:
            return http.request.make_json_response({'message': 'No tickets found for this partner', 'tickets': []})
        result = []
        for ticket in tickets:
            result.append({
                'ticket_id': ticket.id,
                'ticket_name': ticket.name,
                'stage': ticket.stage_id.name if ticket.stage_id else 'New',
                'create_date': str(ticket.create_date),
                'description': self._description_text(ticket),
            })
        return http.request.make_json_response({'tickets': result})

    @http.route('/connect_elevenlabs_helpdesk/fetch_ticket', methods=['POST'], type='http',
                auth='public', csrf=False)
    def helpdesk_fetch_ticket(self):
        data, call = self._tool_request()
        ticket = self._ticket(data, call)
        if not ticket:
            return http.request.make_json_response({'error': 'Ticket not found'})
        result = {
            'ticket_id': ticket.id,
            'ticket_name': ticket.name,
            'description': self._description_text(ticket),
            'stage': ticket.stage_id.name if ticket.stage_id else 'New',
            'partner_name': ticket.partner_id.name if ticket.partner_id else '',
            'partner_email': ticket.partner_email or '',
            'partner_phone': ticket.partner_phone or '',
            'team': ticket.team_id.name if ticket.team_id else '',
            'assigned_user': ticket.user_id.name if ticket.user_id else 'Unassigned',
            'create_date': str(ticket.create_date),
            'priority': ticket.priority or '0',
        }
        return http.request.make_json_response(result)

    @http.route('/connect_elevenlabs_helpdesk/update_ticket', methods=['POST'], type='http',
                auth='public', csrf=False)
    def helpdesk_update_ticket(self):
        data, call = self._tool_request()
        ticket = self._ticket(data, call)
        if not ticket:
            return http.request.make_json_response({'error': 'Ticket not found'})
        update_vals = {}
        subject = self._text_value(data, 'subject')
        if subject:
            update_vals['name'] = subject
        description = self._text_value(data, 'description')
        if description:
            update_vals['description'] = plaintext2html(description)
        if data.get('priority') not in (None, ''):
            update_vals['priority'] = self._priority(data)
        stage_name = self._text_value(data, 'stage_name')
        if stage_name:
            stage = http.request.env['helpdesk.stage'].sudo().search([
                ('name', '=', stage_name),
                '|', ('team_ids', '=', False), ('team_ids', 'in', ticket.team_id.ids),
            ], limit=2)
            if len(stage) != 1:
                return http.request.make_json_response({'error': 'Unknown or ambiguous stage for this team'})
            update_vals['stage_id'] = stage.id
        if update_vals:
            ticket.write(update_vals)
            return http.request.make_json_response({'message': 'Ticket updated successfully', 'ticket_id': ticket.id})
        return http.request.make_json_response({'message': 'No updates provided', 'ticket_id': ticket.id})

    @http.route('/connect_elevenlabs_helpdesk/ticket_activity', methods=['POST'], type='http',
                auth='public', csrf=False)
    def helpdesk_ticket_activity(self):
        data, call = self._tool_request()
        ticket = self._ticket(data, call)
        if not ticket:
            return http.request.make_json_response({'error': 'Ticket not found'})
        note = self._text_value(data, 'note')
        if not note:
            return http.request.make_json_response({'error': 'Note content is required'})
        ticket.message_post(body=plaintext2html(note), message_type='comment', subtype_xmlid='mail.mt_note')
        return http.request.make_json_response({'message': 'Note added to ticket successfully', 'ticket_id': ticket.id})
