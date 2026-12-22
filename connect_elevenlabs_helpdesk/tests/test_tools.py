import json

from odoo.tests import HttpCase, tagged


@tagged('post_install', '-at_install')
class TestHelpdeskTools(HttpCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env['connect.settings'].sudo().set_param('elevenlabs_agent_token', 'helpdesk-test')
        cls.partner = cls.env['res.partner'].create({'name': 'Phone customer'})
        cls.call = cls.env['connect.call'].create({'partner': cls.partner.id})
        cls.other = cls.env['helpdesk.ticket'].create({
            'name': 'Other customer', 'partner_id': cls.env.company.partner_id.id,
        })

    def _post(self, tool, **data):
        data.setdefault('call_id', self.call.id)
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
