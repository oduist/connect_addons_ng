import json

from odoo.addons.connect import compat
from odoo.tests import HttpCase, new_test_user, tagged


@tagged('post_install', '-at_install')
class TestHelpdeskTools(HttpCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env['connect.settings'].sudo().set_param('elevenlabs_enabled', True)
        cls.env['connect.settings'].sudo().set_param('elevenlabs_agent_token', 'helpdesk-test')
        cls.partner = cls.env['res.partner'].create({'name': 'Phone customer'})
        cls.agent = cls.env['connect.elevenlabs_agent'].sudo().create({
            'name': 'Customer tools', 'agent_uid': 'agent_helpdesk_tools'})
        cls.call = cls.env['connect.call'].sudo().create({
            'partner': cls.partner.id, 'elevenlabs_agent': cls.agent.id})
        cls.channel = cls.env['connect.channel'].sudo().create({'call': cls.call.id, 'sid': 'CAhelpdesktools'})
        cls.other = cls.env['helpdesk.ticket'].create({
            'name': 'Other customer', 'partner_id': cls.env.company.partner_id.id,
        })

    def _post(self, tool, **data):
        data.setdefault('call_id', self.call.id)
        data.setdefault('channel_sid', self.channel.sid)
        return self.url_open(
            '/connect_elevenlabs_helpdesk/' + tool, data=json.dumps(data),
            headers={'Content-Type': 'application/json', 'x-elevenlabs-agent-token': 'helpdesk-test'},
        )

    def test_ticket_number_does_not_override_call_partner(self):
        for tool in ('fetch_ticket', 'update_ticket', 'ticket_activity'):
            response = self._post(tool, ticket_id=self.other.id, subject='Changed', note='New note')
            self.assertEqual(response.json(), {'error': 'Ticket not found'})
        self.assertEqual(self.other.name, 'Other customer')
        self.assertEqual(self._post('search_tickets', partner_id=self.other.partner_id.id).status_code, 404)

    def test_invalid_identifiers(self):
        self.assertEqual(self._post('search_tickets', channel_sid='mismatch').status_code, 404)
        for invalid in ('', None, False, 'invalid', -1, 2 ** 32):
            self.assertEqual(self._post('search_tickets', call_id=invalid).status_code, 400)
        self.assertEqual(self._post('search_tickets', call_id=2147483647).status_code, 404)

    def test_unregistered_caller_can_follow_their_own_request(self):
        self.call.write({'partner': False, 'caller': '+41215121140', 'direction': 'incoming'})
        created = self._post('create_ticket', subject='Phone request', priority='2').json()
        ticket = self.env['helpdesk.ticket'].browse(created['ticket_id'])
        self.assertEqual(ticket.partner_phone, self.call.caller)
        self.assertEqual(ticket.priority, '2')
        result = self._post('fetch_ticket', ticket_id=ticket.id).json()
        self.assertEqual(result['ticket_id'], ticket.id)
        self.assertEqual(self._post('search_tickets').json()['tickets'], [])

    def test_withheld_caller_leaves_the_ticket_phone_empty(self):
        for caller in ('anonymous', '+266696687'):
            self.call.write({'partner': False, 'caller': caller, 'direction': 'incoming'})
            created = self._post('create_ticket', subject='Withheld number').json()
            ticket = self.env['helpdesk.ticket'].browse(created['ticket_id'])
            self.assertFalse(ticket.partner_phone)
            compat.invalidate_recordset(self.call)
            self.assertEqual(self.call.ticket, ticket)

    def test_employee_can_create_a_ticket(self):
        self.call.write({'partner': False, 'direction': 'internal',
                         'caller': '+41215121140', 'called': '+41215121199'})
        # Initiation supplies the employee's contact, which is not on the call.
        created = self._post('create_ticket', subject='Internal request', partner_id=self.partner.id).json()
        ticket = self.env['helpdesk.ticket'].browse(created['ticket_id'])
        self.assertEqual(ticket.partner_phone, '+41215121140')
        self.assertFalse(ticket.partner_id)
        self.assertEqual(self._post('search_tickets', partner_id=self.partner.id).json()['tickets'], [])

    def test_employee_contact_stays_valid_after_adding_the_customer(self):
        employee = new_test_user(self.env, login='el_helpdesk_dialer', groups='base.group_user')
        own = self.env['helpdesk.ticket'].create({'name': 'Employee request', 'partner_id': employee.partner_id.id})
        self.call.write({'direction': 'outgoing', 'called': '+41215121140', 'caller_user': employee.id})
        created = self._post('create_ticket', subject='Customer request', partner_id=employee.partner_id.id).json()
        self.assertEqual(self.env['helpdesk.ticket'].browse(created['ticket_id']).partner_id, self.partner)
        listed = self._post('search_tickets', partner_id=employee.partner_id.id).json()['tickets']
        self.assertEqual([ticket['ticket_id'] for ticket in listed], [created['ticket_id']])
        self.assertEqual(self._post('fetch_ticket', ticket_id=own.id).json(), {'error': 'Ticket not found'})
        self.assertEqual(self._post('search_tickets', partner_id=self.other.partner_id.id).status_code, 404)

    def test_contact_of_the_calling_number_does_not_block_the_customer(self):
        owner = self.env['res.partner'].create({'name': 'Number owner', 'phone': '+41215121155'})
        own = self.env['helpdesk.ticket'].create({'name': 'Owner request', 'partner_id': owner.id})
        self.call.write({'direction': 'outgoing', 'caller': '+41215121155', 'called': '+41215121140'})
        created = self._post('create_ticket', subject='Outbound request', partner_id=owner.id).json()
        self.assertEqual(self.env['helpdesk.ticket'].browse(created['ticket_id']).partner_id, self.partner)
        listed = self._post('search_tickets', partner_id=owner.id).json()['tickets']
        self.assertEqual([ticket['ticket_id'] for ticket in listed], [created['ticket_id']])
        self.assertEqual(self._post('fetch_ticket', ticket_id=own.id, partner_id=owner.id).json(),
                         {'error': 'Ticket not found'})
        self.assertEqual(self._post('search_tickets', partner_id=self.other.partner_id.id).status_code, 404)
        self.call.direction = 'incoming'
        self.assertEqual(self._post('search_tickets', partner_id=owner.id).status_code, 404)

    def test_text_is_plain(self):
        text = 'Pressure < 2 bar\nand <b>falling</b>'
        ticket_id = self._post('create_ticket', subject=None, description=text).json()['ticket_id']
        ticket = self.env['helpdesk.ticket'].browse(ticket_id)
        self.assertEqual(ticket.name, 'Ticket from phone call')
        self.assertNotIn('<b>', ticket.description)
        self.assertEqual(self._post('fetch_ticket', ticket_id=ticket_id).json()['description'], text)
        listed = self._post('search_tickets', only_open=None).json()['tickets']
        self.assertEqual(listed[0]['description'], text)
        updated = self._post('update_ticket', ticket_id=ticket_id, description='Now < 1 bar').json()
        self.assertEqual(updated['ticket_id'], ticket_id)
        self.assertEqual(self._post('ticket_activity', ticket_id=ticket_id, note=text).json()['ticket_id'], ticket_id)
        self.env['base'].flush()
        self.env['base'].invalidate_cache()
        self.assertIn('Now &lt; 1 bar', ticket.description)
        self.assertIn('&lt;b&gt;falling', ticket.message_ids[0].body)
        numeric = self._post('create_ticket', subject=404, description=5).json()
        self.assertEqual(numeric['ticket_name'], '404')
        for values in ({'subject': ['x']}, {'team_name': {'x': 1}}, {'description': True}):
            self.assertEqual(self._post('create_ticket', **values).status_code, 400)

    def test_description_has_no_link_references(self):
        text = 'See https://example.invalid/a now'
        ticket_id = self._post('create_ticket', subject='Link', description=text).json()['ticket_id']
        self.assertEqual(self._post('fetch_ticket', ticket_id=ticket_id).json()['description'], text)
        self.assertEqual(self._post('search_tickets').json()['tickets'][0]['description'], text)
        self.env['helpdesk.ticket'].browse(ticket_id).description = (
            '<p>See <a href="https://example.invalid/?access_token=private">the file</a></p>')
        self.assertEqual(self._post('fetch_ticket', ticket_id=ticket_id).json()['description'], 'See the file')

    def test_new_ticket_uses_company_of_the_verified_call(self):
        company = self.env['res.company'].create({'name': 'Phone ticket company'})
        team = self.env['helpdesk.team'].sudo().with_company(company).create({
            'name': 'Regional helpdesk', 'company_id': company.id})
        self.call.routing_company_id = company
        self.agent.company_id = company
        ticket = self._post('create_ticket', subject='Regional request').json()
        record = self.env['helpdesk.ticket'].sudo().browse(ticket['ticket_id'])
        self.assertEqual(record.company_id, team.company_id)
        self.assertEqual(self._post('fetch_ticket', ticket_id=record.id).json()['ticket_id'], record.id)
        self.assertEqual(self._post('search_tickets', only_open='false').status_code, 400)
