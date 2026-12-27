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

    def test_lead_receives_one_message_and_two_files(self):
        self._route_message(duplicate=False)

    def test_ambiguous_lead_stays_unmatched(self):
        self._route_message(duplicate=True)

    def test_ambiguous_unformatted_leads_stay_unmatched(self):
        self.env['connect.settings'].set_param('disable_phone_format', True)
        self._route_message(duplicate=True, lead_phone='12025550181')

    def _route_message(self, duplicate, lead_phone='+12025550181'):
        account = 'AC' + '1' * 32
        sid = 'MM' + '1' * 32
        self.env['connect.settings'].set_param('account_sid', account)
        number = self.env['connect.twilio.number'].create({'phone_number': '+12025550180'})
        self.env['connect.twilio.message_configuration'].create({
            'number': number.id, 'destination': 'crm.lead', 'default_values': "{'type': 'opportunity'}"})
        customer = '+12025550181'
        if duplicate:
            for company in (self.env.company, self.env['res.company'].create({'name': 'Second office'})):
                self.env['crm.lead'].create({'name': 'Example', 'company_id': company.id, 'phone': lead_phone})
        params = dict(MessageSid=sid, AccountSid=account, From=customer, To=number.phone_number,
                      SmsStatus='received', NumMedia='2', Body='Request')
        for index in range(2):
            params['MediaUrl%d' % index] = (
                'https://api.twilio.com/2010-04-01/Accounts/%s/Messages/%s/Media/ME%s'
                % (account, sid, str(index) * 32))
            params['MediaContentType%d' % index] = 'image/jpeg'
        messages = self.env['connect.message']
        for _ in range(2):
            messages._receive_twilio(params, verified=True)
        msg = messages.search([('message_sid', '=', sid)])
        self.assertEqual(len(msg), 1)
        self.assertEqual(len(msg.twilio_media_ids), 2)
        self.assertEqual(msg.twilio_unmatched, duplicate)
        if duplicate:
            self.assertFalse(msg.res_id)
        else:
            self.assertEqual(msg.res_model, 'crm.lead')
            self.assertEqual(msg.ref.type, 'opportunity')
        posts = self.env['mail.message'].search([('connect_message', '=', msg.id)])
        self.assertEqual(len(posts), 0 if duplicate else 1)
