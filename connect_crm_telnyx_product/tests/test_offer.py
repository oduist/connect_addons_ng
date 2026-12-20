import base64
from io import BytesIO
from unittest.mock import patch

from PIL import Image

from odoo.exceptions import AccessError, ValidationError
from odoo.tests import TransactionCase, tagged
from odoo.tests.common import new_test_user
from odoo.addons.connect_telnyx.models.queue_agent import SIGNED_DOMAIN


@tagged('post_install', '-at_install')
class TestTelnyxOffers(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.settings = cls.env['connect.settings'].sudo()
        cls.settings.set_param('telnyx_verify_requests', True)
        cls.settings.set_param('telnyx_auto_sync', False)
        cls.env['ir.config_parameter'].sudo().set_param('connect.api_url', 'https://crm.example.test/')
        groups = 'base.group_user,connect.group_user,sales_team.group_sale_salesman_all_leads'
        cls.user = new_test_user(cls.env, login='tnx_catalog_owner', groups=groups)
        cls.peer = new_test_user(cls.env, login='tnx_catalog_peer', groups=groups)
        cls.phone = '+12025550048'
        cls.lead = cls.env['crm.lead'].create({
            'name': 'Customer', 'phone': cls.phone, 'company_id': cls.env.company.id,
            'user_id': cls.user.id}).with_user(cls.user)
        image = BytesIO()
        Image.new('RGB', (32, 32), 'navy').save(image, format='PNG')
        cls.product = cls.env['product.product'].create({
            'name': 'Travel lamp', 'default_code': 'INTERNAL', 'list_price': 49.50,
            'image_1920': base64.b64encode(image.getvalue())})
        cls.agent = cls.env['connect.telnyx.rcs_agent'].create({
            'agent_id': 'travel@rbm.goog', 'agent_name': 'Travel', 'enabled': True, 'profile_id': 'catalog-1'})
        cls.messages = cls.env['connect.message'].with_user(cls.user)
        cls.signed = cls.messages.with_user(cls.env.ref('connect.user_connect_webhook')).with_context(
            telnyx_signed_domain=SIGNED_DOMAIN)

    def setUp(self):
        super().setUp()
        self.requests = []
        self.features = {'features': ['RICHCARD_STANDALONE']}
        for model, method, kwargs in [
                (type(self.settings), '_telnyx_api_request', {'side_effect': self.provider}),
                (type(self.settings), '_telnyx_check_binding', {'return_value': True}),
                (type(self.env['oduist.license']), 'check_license', {'return_value': True})]:
            obj = patch.object(model, method, **kwargs)
            obj.start()
            self.addCleanup(obj.stop)

    def provider(self, method, path, **kwargs):
        if method == 'GET' and path.startswith('messaging/rcs/capabilities/'):
            return {'data': self.features}
        if method == 'POST' and path in ('messages/rcs', 'messages'):
            self.requests.append((path, kwargs['payload']))
            return {'data': {'id': 'rcs-order-%d' % len(self.requests)}}
        raise AssertionError((method, path))

    def composer(self, **kw):
        default = self.lead.action_telnyx_offer()['context']
        wizard = self.env['connect.telnyx.rcs_composer'].with_user(self.user).with_context(**default).create({
            'product_id': self.product.id, 'body': 'For your next trip.', 'rcs_agent_id': self.agent.id, **kw})
        self.assertEqual(wizard.phone, self.phone)
        return wizard

    def send(self, **kwargs):
        wizard = self.composer(**kwargs)
        wizard.action_check_device()
        wizard.offer_consent = True
        receipt = wizard._queue_offer()
        wizard._submit_offer(receipt.id)
        return wizard, receipt

    def test_card_snapshot_access_and_single_submit(self):
        wizard, receipt = self.send()
        self.assertEqual(receipt.status, 'queued')
        self.assertEqual(receipt.telnyx_offer_mode, 'card')
        self.assertIn(receipt, self.lead.telnyx_offers)
        self.assertFalse(self.lead.with_user(self.peer).telnyx_offers)
        self.assertNotIn('INTERNAL', receipt.body)
        self.assertEqual(self.requests[0][0], 'messages/rcs')
        data = self.requests[0][1]
        self.assertNotIn('sms_fallback', data)
        card = data['agent_message']['content_message']['rich_card']['standalone_card']['card_content']
        self.assertEqual(card['title'], 'Travel lamp')
        self.assertIn(receipt.telnyx_offer_price, card['description'])
        self.assertIn('/telnyx/media/mms/', card['media']['content_info']['file_url'])
        self.assertEqual(len(card['suggestions']), 3)
        with self.assertRaises(ValidationError):
            wizard.action_send_rcs()
        with self.assertRaises(ValidationError):
            wizard._submit_offer(receipt.id)
        with self.assertRaises(AccessError):
            receipt.with_user(self.user).write({'telnyx_offer_reply': 'yes'})
        with self.assertRaises(AccessError):
            self.messages.with_context(default_telnyx_offer_mode='card').create({
                'from_number': 'fake', 'to_number': self.phone})
        self.assertEqual(len(self.requests), 1)

    def test_first_verified_reply_only(self):
        wizard, receipt = self.send()
        stage = self.lead.stage_id
        answers = self.requests[0][1]['agent_message']['content_message']['rich_card'][
            'standalone_card']['card_content']['suggestions']
        token = answers[1]['reply']['postback_data']
        payload = {'from': {'phone_number': self.phone}, 'to': [{'agent_id': self.agent.agent_id}],
                   'direction': 'inbound', 'type': 'RCS', 'messaging_profile_id': self.agent.profile_id,
                   'id': 'suggestion-test', 'body': {'suggestion_response': {
                       'postback_data': token, 'text': 'Untrusted text'}}}
        event = {'data': {'event_type': 'message.received', 'payload': payload}}
        self.messages._telnyx_receive(event)
        for override in [{'from': {'phone_number': '+12025550049'}}, {'to': [{'agent_id': 'different'}]},
                         {'messaging_profile_id': 'other'}, {'body': {'suggestion_response': {
                             'postback_data': base64.b64decode(token).decode().replace('details', 'yes')}}}]:
            self.signed._telnyx_receive({'data': dict(event['data'], payload=dict(payload, **override))})
        self.assertFalse(receipt.telnyx_offer_reply)
        self.signed._telnyx_receive(event)
        self.assertEqual(receipt.telnyx_offer_reply, 'details')
        payload['body']['suggestion_response']['postback_data'] = answers[2]['reply']['postback_data']
        self.signed._telnyx_receive(event)
        self.assertEqual(receipt.telnyx_offer_reply, 'details')
        self.assertEqual(self.lead.stage_id, stage)
        self.assertFalse(self.env['connect.message'].search([('message_sid', '=', 'suggestion-test')]))

    def test_lost_or_changed_permission(self):
        wizard = self.composer()
        wizard.action_check_device()
        with self.assertRaises(ValidationError):
            wizard.action_send_rcs()
        wizard.offer_consent = True
        self.product.list_price = 70
        with self.assertRaises(ValidationError):
            wizard.action_send_rcs()
        wizard.action_check_device()
        wizard.offer_consent = True
        receipt = wizard._queue_offer()
        self.lead.phone = '+12025550049'
        with self.assertRaises(ValidationError):
            wizard._submit_offer(receipt.id)
        self.assertFalse(self.requests)

    def test_text_or_unavailable(self):
        self.features = {'features': ['SUGGESTED_ACTION_DIAL']}
        wizard, receipt = self.send()
        self.assertEqual(self.requests[0][1]['agent_message']['content_message'], {'text': receipt.body})
        self.assertFalse(receipt.num_media)
        self.features = {}
        with self.assertRaises(ValidationError):
            self.send()
        self.features = {'status': 'RCS is disabled or agent is not provisioned for the carrier'}
        with self.assertRaises(ValidationError):
            self.send()
        with self.assertRaises(ValidationError):
            self.send(sms_fallback=True, sms_fallback_from='+12025550055')
        self.assertEqual(len(self.requests), 1)
        with patch.object(type(self.agent), '_check_fallback', return_value=self.agent.profile_id):
            wizard, receipt = self.send(sms_fallback=True, sms_fallback_from='+12025550055')
        self.assertEqual(receipt.message_type, 'sms')
        self.assertEqual(self.requests[-1][0], 'messages')
        self.assertEqual(self.requests[-1][1]['text'], receipt.body)
        with self.assertRaises(ValidationError):
            receipt.action_retry()
