import json

from odoo.tests import HttpCase, tagged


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
