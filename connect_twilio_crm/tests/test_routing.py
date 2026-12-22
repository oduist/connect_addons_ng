from odoo.tests import TransactionCase


class TestRouting(TransactionCase):

    def test_changing_destination_resets_model_defaults(self):
        number = self.env['connect.twilio.number'].create({'phone_number': '+15552223333'})
        route = self.env['connect.twilio.message_configuration'].create({
            'number': number.id, 'destination': 'crm.lead',
            'default_values': "{'type': 'opportunity'}",
        })
        route.destination = 'res.partner'
        self.assertEqual(route.default_values, '{}')
