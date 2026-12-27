import json
from odoo.addons.connect import compat
import base64
from datetime import timedelta
from io import BytesIO
from unittest.mock import patch
from xml.etree import ElementTree

from PIL import Image

from odoo import fields
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import TransactionCase, tagged
from odoo.tests.common import new_test_user
from odoo.addons.connect.compat import phone_number
from odoo.addons.connect_telnyx.models.queue_agent import SIGNED_DOMAIN


@tagged('post_install', '-at_install')
class TestTelnyxOffers(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.settings = cls.env['connect.settings'].sudo()
        cls.settings.set_param('telnyx_verify_requests', True)
        cls.settings.set_param('telnyx_auto_sync', False)
        cls.env['ir.config_parameter'].sudo().set_param('connect.api_url', 'https://crm.example.test')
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
                (type(self.settings), '_telnyx_check_binding', {'return_value': True})]:
            obj = patch.object(model, method, **kwargs)
            obj.start()
            self.addCleanup(obj.stop)

    def provider(self, method, path, **kwargs):
        if method == 'GET' and path.startswith('messaging/rcs/capabilities/'):
            return {'data': self.features}
        if method == 'POST' and path in ('messages/rcs', 'messages'):
            self.requests.append((path, kwargs['payload']))
            return {'data': {'id': 'rcs-order-%d' % len(self.requests), **getattr(self, 'receipt_data', {})}}
        raise AssertionError((method, path))

    def composer(self, **kw):
        default = dict(self.lead.action_telnyx_offer()['context'], allowed_company_ids=[self.lead.env.company.id])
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

    def test_import_without_country_uses_lead_company_for_both_numbers(self):
        company = self.env.company
        company.country_id = self.env.ref('base.be')
        france = self.env['res.company'].create({'name': 'French office', 'country_id': self.env.ref('base.fr').id})
        self.user.write({'company_ids': [(4, france.id)], 'company_id': france.id})
        self.lead = self.lead.with_company(company)
        self.lead.write({'country_id': False, 'phone': '0456998877', 'mobile': '0456998876'})
        self.phone = '+32456998877'
        self.assertEqual(self.lead.phone_normalized, self.phone)
        self.assertEqual(self.lead.mobile_normalized, '+32456998876')
        for number in (self.phone, self.lead.mobile_normalized):
            self.assertEqual(self.lead.get_lead_by_number(number), self.lead)
            self.assertFalse(self.lead.get_lead_by_number('+33' + number[3:]))
        self.assertEqual(self.send()[1].to_number, self.phone)
        self.features = {'status': 'RCS is disabled or agent is not provisioned for the carrier'}
        with patch.object(type(self.agent), '_check_fallback', return_value=self.agent.profile_id):
            self.assertEqual(self.send(sms_fallback=True, sms_fallback_from='+12025550055')[1].to_number, self.phone)

    def test_offer_for_imported_foreign_lead(self):
        self.env.company.country_id = self.env.ref('base.fr')
        self.lead.write({'country_id': self.env.ref('base.be').id, 'phone': '0456998877'})
        self.phone = phone_number(self.lead, self.lead.phone)
        self.assertEqual(self.phone, '+32456998877')
        self.assertEqual(self.send()[1].to_number, self.phone)
        self.features = {'status': 'RCS is disabled or agent is not provisioned for the carrier'}
        with patch.object(type(self.agent), '_check_fallback', return_value=self.agent.profile_id):
            self.assertEqual(self.send(sms_fallback=True, sms_fallback_from='+12025550055')[1].to_number, self.phone)

    def test_capability_with_singular_error_is_unknown(self):
        with patch.object(type(self.settings), '_telnyx_api_request') as carrier:
            for response in ({'data': self.features, 'error': 'failed'},
                             {'data': dict(self.features, error='failed')}):
                carrier.return_value = response
                self.assertEqual(self.agent._device_mode(self.phone), 'unknown')

    def test_conflicting_capabilities_cannot_authorize_an_offer(self):
        self.features['errors'] = [{'code': 'invalid'}]
        self.assertEqual(self.agent._device_mode(self.phone), 'unknown')
        self.assertFalse(self.requests)

    def test_initial_delivery_is_not_demoted_to_queued(self):
        self.receipt_data = {'to': [{'phone_number': self.phone, 'status': 'delivered'}]}
        _, receipt = self.send()
        self.assertEqual(receipt.status, 'delivered')
        self.assertFalse(receipt.sudo()._chat_delivery('message.sent', self.receipt_data, 'sent'))

    def test_card_snapshot_access_and_single_submit(self):
        self.assertFalse(self.lead.telnyx_offers)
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

    def _variant(self, name='Thermal cup', price=15.99):
        return self.env['product.product'].create({
            'name': name, 'default_code': 'PRIVATE-' + name, 'list_price': price,
            'image_1920': self.product.image_1920,
        })

    def _reply(self, token, sid='response-a'):
        self.signed._telnyx_receive({'data': {'event_type': 'message.received', 'payload': {
            'direction': 'inbound', 'type': 'RCS', 'messaging_profile_id': self.agent.profile_id,
            'id': sid, 'from': {'phone_number': self.phone}, 'to': [{'agent_id': self.agent.agent_id}],
            'body': {'suggestion_response': {'postback_data': token, 'text': 'Untrusted text'}}}}})

    def test_carousel_binds_independent_replies_and_ordered_photos(self):
        self.features = {'features': ['RICHCARD_CAROUSEL', 'RICHCARD_STANDALONE']}
        first, second = self._variant(), self._variant('Backpack', 44)
        wizard, receipt = self.send(additional_product_ids=[(6, 0, [first.id, second.id])])
        self.assertEqual(wizard.capability, 'carousel')
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(receipt.num_media, 3)
        self.assertNotIn('INTERNAL', receipt.body)
        self.assertNotIn('PRIVATE', receipt.body)
        self.assertNotIn('PRIVATE', wizard.preview_cards)
        cards = self.requests[0][1]['agent_message']['content_message']['rich_card']['carousel_card']
        self.assertEqual(cards['card_width'], 'MEDIUM')
        lines = cards['card_contents']
        self.assertEqual([x['title'] for x in lines], ['Travel lamp', 'Backpack', 'Thermal cup'])
        self.assertIn('15.99', lines[2]['description'])
        self.assertEqual(len(set(x['media']['content_info']['file_url'] for x in lines)), 3)
        for i, card in enumerate(lines, 1):
            self.assertIn('/%s?sig=' % i, card['media']['content_info']['file_url'])
            self.assertEqual(len(card['suggestions']), 3)
        tokens = [[option['reply']['postback_data'] for option in line['suggestions']] for line in lines]
        forged = base64.b64decode(tokens[1][1]).decode()
        for replacement in ('.1.', '.10.', '.'):
            self._reply(forged.replace('.2.', replacement))
        self.assertFalse(receipt.telnyx_offer_reply)
        self._reply(tokens[1][1])
        self._reply(tokens[1][2], 'another-response-b')
        self._reply(tokens[2][0], 'another-response-c')
        self.assertEqual(receipt.telnyx_offer_reply, 'details')
        self.assertEqual({k: v['choice'] for k, v in receipt.sudo().telnyx_offer_answers.items()},
                         {'2': 'details', '3': 'yes'})
        self.assertIn('Need details', receipt.telnyx_offer_breakdown)
        self.assertIn('Interested', receipt.telnyx_offer_breakdown)
        self.assertNotIn('Not now', receipt.telnyx_offer_breakdown)
        self.assertNotIn('Untrusted', receipt.telnyx_offer_breakdown)
        with self.assertRaises(AccessError):
            receipt.with_user(self.user).write({'telnyx_offer_answers': {}})
        self.assertFalse(self.lead.with_user(self.peer).telnyx_offers)

    def test_unsaved_selection_previews_every_photo(self):
        extra = self._variant()
        wizard = self.env['connect.telnyx.rcs_composer'].new({
            'telnyx_offer': True, 'product_id': self.product.id, 'body': 'For your next trip.',
            'additional_product_ids': [(6, 0, extra.ids)]})
        for product in (self.product, extra):
            self.assertIn('/web/image/product.product/%d/image_128' % product.id, wizard.preview_cards)

    def test_single_text_fallback_for_the_whole_selection(self):
        extra = self._variant()
        for mode, flags in [('text', {'features': ['RICHCARD_STANDALONE']}),
                            ('sms', {'status': 'RCS is disabled or agent is not provisioned for the carrier'})]:
            self.features = flags
            with patch.object(type(self.agent), '_check_fallback', return_value=self.agent.profile_id):
                wizard, row = self.send(additional_product_ids=[(6, 0, extra.ids)],
                                        sms_fallback=mode == 'sms', sms_fallback_from='+12025550183')
            self.assertEqual(wizard.capability, mode)
            self.assertFalse(row.num_media)
            self.assertIn('1. Travel lamp', row.body)
            self.assertIn('2. Thermal cup', row.body)
            self.assertEqual(row.body.count(wizard.body), 1)
            payload = self.requests[-1][1]
            text = payload['text'] if mode == 'sms' else payload['agent_message']['content_message']['text']
            self.assertEqual(text, row.body)
            self.assertNotIn('rich_card', str(payload))
        self.assertEqual(len(self.requests), 2)

    def test_carousel_rechecks_every_price_photo_and_sale_flag(self):
        self.features = {'features': ['RICHCARD_CAROUSEL']}
        extra = self._variant()
        wizard = self.composer(additional_product_ids=[(6, 0, extra.ids)])
        wizard.action_check_device()
        wizard.offer_consent = True
        extra.list_price += 1
        with self.assertRaises(ValidationError):
            wizard._queue_offer()
        wizard.action_check_device()
        wizard.offer_consent = True
        extra.image_1920 = False
        with self.assertRaises(ValidationError):
            wizard._queue_offer()
        wizard.action_check_device()
        wizard.offer_consent = True
        with self.assertRaisesRegex(ValidationError, 'photo'):
            wizard._queue_offer()
        extra.image_1920 = self.product.image_1920
        wizard.action_check_device()
        wizard.offer_consent = True
        receipt = wizard._queue_offer()
        extra.sale_ok = False
        with self.assertRaises(ValidationError):
            wizard._submit_offer(receipt.id)
        self.assertFalse(self.requests)

    def test_plain_device_check_cannot_refresh_an_old_offer_review(self):
        wizard = self.composer()
        wizard.action_check_device()
        wizard.telnyx_offer = False
        wizard.action_check_device()
        wizard.telnyx_offer = True
        wizard.offer_consent = True
        with self.assertRaises(ValidationError):
            wizard._queue_offer()
        self.assertFalse(self.requests)

    def test_selection_bounds_and_review_are_enforced(self):
        self.features = {'features': ['RICHCARD_CAROUSEL']}
        extras = [self._variant('Item %s' % index).id for index in range(10)]
        for invalid in [self.product.ids, extras]:
            with self.assertRaises(ValidationError):
                self.composer(additional_product_ids=[(6, 0, invalid)]).action_check_device()
        wizard = self.composer(additional_product_ids=[(6, 0, extras[:9])])
        wizard.action_check_device()
        wizard.offer_consent = True
        wizard.additional_product_ids = [(6, 0, extras[:3])]
        self.assertFalse(wizard.offer_consent)
        wizard.offer_consent = True
        with self.assertRaises(ValidationError):
            wizard._queue_offer()
        _, receipt = self.send(additional_product_ids=[(6, 0, extras[:9])])
        self.assertEqual(receipt.num_media, 10)
        self.assertEqual(len(self.requests), 1)

    def test_escaped_labels_do_not_become_preview_or_receipt_markup(self):
        self.features = {'features': ['RICHCARD_CAROUSEL']}
        extra = self._variant('<a href="bad">Lamp</a>')
        wizard, receipt = self.send(additional_product_ids=[(6, 0, extra.ids)])
        for markup in (wizard.preview_cards, receipt.telnyx_offer_breakdown):
            self.assertNotIn('<a href="bad">', markup)
            self.assertIn('Lamp', markup)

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
                         {'record_type': 'other'}, {'id': receipt.message_sid},
                         {'messaging_profile_id': 'other'}, {'body': {'suggestion_response': {
                             'postback_data': base64.b64decode(token).decode().replace('details', 'yes')}}}]:
            self.signed._telnyx_receive({'data': dict(event['data'], payload=dict(payload, **override))})
        self.assertFalse(receipt.telnyx_offer_reply)
        payload['type'] = 'rcs'
        self.signed._telnyx_receive(event)
        self.assertEqual(receipt.telnyx_offer_reply, 'details')
        payload['body']['suggestion_response']['postback_data'] = answers[2]['reply']['postback_data']
        self.signed._telnyx_receive(event)
        self.assertEqual(receipt.telnyx_offer_reply, 'details')
        self.assertEqual(self.lead.stage_id, stage)
        self.assertFalse(self.env['connect.message'].search([('message_sid', '=', 'suggestion-test')]))

    def test_existing_reply_stays_with_original_buyer(self):
        _, receipt = self.send()
        self._reply(receipt.sudo()._suggestion('yes', 'Interested')['reply']['postback_data'])
        self.assertEqual(receipt.telnyx_offer_reply, 'yes')
        self.assertIn(receipt, self.lead.telnyx_offers)
        self.lead.phone = '+12025550176'
        self.assertNotIn(receipt, self.lead.telnyx_offers)
        self.lead.phone = self.phone
        self.assertIn(receipt, self.lead.telnyx_offers)
        self.lead.partner_id = self.env['res.partner'].create({'name': 'Replacement', 'phone': self.phone})
        self.assertNotIn(receipt, self.lead.telnyx_offers)
        self.assertEqual(receipt.telnyx_offer_reply, 'yes')

    def test_early_card_reply_precedes_later_choice_only_after_submission(self):
        wizard = self.composer()
        wizard.action_check_device()
        wizard.offer_consent = True
        receipt = wizard._queue_offer()
        early = receipt.sudo()._suggestion('details', 'Need details')['reply']['postback_data']
        later = receipt.sudo()._suggestion('no', 'Not now')['reply']['postback_data']
        self._reply(early)
        self._reply(early)
        delivery = self.env['connect.telnyx.delivery']
        delivery._reconcile()
        self.assertFalse(receipt.message_sid)
        self.assertFalse(receipt.telnyx_offer_reply)
        wizard._submit_offer(receipt.id)
        delivery.search([('sid', '=', receipt.sudo().telnyx_offer_key)]).write({'installation': 'old-key'})
        settings = self.env['connect.settings'].sudo()
        settings._telnyx_rotate_pending('old-key', settings._telnyx_installation_key())
        self._reply(later, 'response-b')
        self.assertEqual(receipt.telnyx_offer_reply, 'details')
        delivery._reconcile()
        self.assertEqual(receipt.telnyx_offer_reply, 'details')
        self.assertEqual(len(self.requests), 1)

    def test_early_reply_rechecked_against_confirmed_offer(self):
        wizard = self.composer()
        wizard.action_check_device()
        wizard.offer_consent = True
        receipt = wizard._queue_offer()
        self._reply(receipt.sudo()._suggestion('yes', 'Interested')['reply']['postback_data'])
        wizard._submit_offer(receipt.id)
        self.lead.phone = '+12025550049'
        self.env['connect.telnyx.delivery']._reconcile()
        self.assertFalse(receipt.telnyx_offer_reply)

    def test_text_replies_follow_only_the_current_customer_and_company(self):
        self.receipt_data = {'to': [{'phone_number': self.phone, 'status': 'delivered'}]}
        self.send()
        customer = self.env['res.partner'].create({'name': 'Another customer', 'phone': '+12025550049'})

        def receive(sid, expected):
            self.signed._telnyx_receive({'data': {'event_type': 'message.received', 'payload': {
                'direction': 'inbound', 'type': 'RCS', 'messaging_profile_id': self.agent.profile_id,
                'id': sid, 'from': {'phone_number': self.phone}, 'to': [{'agent_id': self.agent.agent_id}],
                'body': {'text': 'Please send details.'}}}})
            incoming = self.messages.sudo().search([('message_sid', '=', sid)]).ensure_one()
            self.assertEqual((incoming.res_model, incoming.res_id) == ('crm.lead', self.lead.id), expected)
            self.assertEqual(bool(self.env['mail.message'].sudo().search_count([
                ('model', '=', 'crm.lead'), ('res_id', '=', self.lead.id),
                ('connect_message', '=', incoming.id)])), expected)

        receive('offer-text-current', True)
        self.lead.sudo().write({'partner_id': customer.id, 'phone': customer.phone})
        receive('offer-text-new-buyer', False)
        self.lead.sudo().write({'partner_id': False, 'phone': self.phone, 'company_id': False})
        receive('offer-text-shared-lead', False)

    def test_send_action_defers_delivery_until_the_receipt_exists(self):
        wizard = self.composer()
        wizard.action_check_device()
        wizard.offer_consent = True
        self.env.cr.postcommit.clear()
        self.assertEqual(wizard.action_send_rcs()['type'], 'ir.actions.act_window_close')
        receipt = self.lead.telnyx_offers.ensure_one()
        self.assertEqual(receipt.status, 'unconfirmed')
        self.assertFalse(self.requests)
        # Run the callback on the test transaction without committing customer data.
        self.env['base'].flush()
        if hasattr(self, 'registry_enter_test_mode'):
            self.registry_enter_test_mode()
        else:
            self.registry.enter_test_mode(self.env.cr)
            self.addCleanup(self.registry.leave_test_mode)
        self.env.cr.postcommit.run()
        compat.invalidate_recordset(receipt)
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(receipt.status, 'queued')
        self.assertEqual(receipt.message_sid, 'rcs-order-1')

    def test_review_expires_both_before_queueing_and_before_submission(self):
        wizard = self.composer()
        wizard.action_check_device()
        wizard.offer_consent = True
        expired = wizard.checked_at + timedelta(minutes=5, seconds=1)
        with patch.object(fields.Datetime, 'now', return_value=expired), self.assertRaises(ValidationError):
            wizard.action_send_rcs()
        self.assertFalse(wizard.telnyx_offer_sent)
        receipt = wizard._queue_offer()
        with patch.object(fields.Datetime, 'now', return_value=expired), self.assertRaises(ValidationError):
            wizard._submit_offer(receipt.id)
        self.assertEqual(receipt.status, 'unconfirmed')
        self.assertFalse(receipt.message_sid)
        self.assertFalse(self.requests)

    def test_review_cannot_be_supplied_by_the_client_or_reused_after_edits(self):
        with self.assertRaises(ValidationError):
            self.composer(telnyx_offer_review='unchecked')
        wizard = self.composer()
        wizard.action_check_device()
        wizard.offer_consent = True
        wizard.body = 'Different note'
        self.assertFalse(wizard.offer_consent)
        wizard.offer_consent = True
        with self.assertRaises(ValidationError):
            wizard.action_send_rcs()
        self.assertFalse(self.requests)

    def test_deleted_contact_cannot_turn_offer_into_contactless_reply(self):
        partner = self.env['res.partner'].create({'name': 'Original customer', 'phone': self.phone})
        self.lead.partner_id = partner
        _, receipt = self.send()
        self.assertEqual(receipt.partner, partner)
        token = self.requests[0][1]['agent_message']['content_message']['rich_card'][
            'standalone_card']['card_content']['suggestions'][0]['reply']['postback_data']
        self.lead.write({'partner_id': False, 'phone': self.phone})
        partner.unlink()
        compat.invalidate_recordset(receipt, ['partner'])
        self.assertFalse(receipt.partner)
        self.assertFalse(self.lead.partner_id)
        self.assertEqual(self.lead.phone_normalized, self.phone)
        self._reply(token)
        self.assertFalse(receipt.telnyx_offer_reply)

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

    def test_receipt_rejects_mismatched_address_status_and_reused_id(self):
        _, first = self.send()
        wizard = self.composer()
        wizard.action_check_device()
        wizard.offer_consent = True
        receipt = wizard._queue_offer()
        target = {'phone_number': self.phone, 'status': 'queued'}
        good = {'id': 'new-offer', 'from': {'agent_id': self.agent.agent_id}, 'to': [target],
                'messaging_profile_id': self.agent.profile_id, 'type': 'RCS', 'direction': 'outbound'}
        conflicts = [
            {'type': 'SMS'}, {'direction': 'inbound'}, {'record_type': 'other'},
            {'id': first.message_sid}, {'messaging_profile_id': 'unrelated'},
            {'from': {'agent_id': 'other'}}, {'to': [dict(target, phone_number='+12025550049')]},
            {'to': [target, target]}, {'to': [dict(target, status='sending_failed')]},
            {'to': [dict(target, errors=[{'code': '40300'}])]}, {'errors': [{'code': '40300'}]},
        ]
        results = [{'data': dict(good, **item)} for item in conflicts]
        results.extend([{'data': good, 'errors': [{'code': '40300'}]},
                        {'data': good, 'error': 'unconfirmed'}, {'data': dict(good, error='unconfirmed')}])
        with patch.object(type(self.settings), '_telnyx_api_request') as carrier:
            for result in results:
                carrier.return_value = result
                with self.assertRaises(ValidationError):
                    wizard._submit_offer(receipt.id)
                self.assertEqual(receipt.status, 'unconfirmed')
                self.assertFalse(receipt.message_sid)
            carrier.return_value = {'data': good}
            wizard._submit_offer(receipt.id)
        self.assertEqual(receipt.message_sid, 'new-offer')
        self.assertEqual(receipt.status, 'queued')

    def test_early_delivery_rechecks_offer_profile_and_recipient(self):
        for phone, profile, status in [
                ('+12025550049', self.agent.profile_id, 'delivered'),
                (self.phone, 'another', 'delivered'),
                (self.phone, self.agent.profile_id, 'delivery_failed')]:
            self.signed._telnyx_receive({'data': {'event_type': 'message.finalized', 'payload': {
                'id': 'rcs-order-1', 'type': 'RCS', 'messaging_profile_id': profile,
                'to': [{'phone_number': phone, 'status': status}]}}})
        _, receipt = self.send()
        self.env['connect.telnyx.delivery']._reconcile()
        self.assertEqual(receipt.status, 'failed')
        self.assertEqual(len(self.requests), 1)

    def test_contradictory_rcs_success_cannot_prevent_failure(self):
        target = {'phone_number': self.phone, 'status': 'delivered'}
        payload = {'id': 'rcs-order-1', 'type': 'RCS', 'messaging_profile_id': self.agent.profile_id,
                   'to': [target]}
        event = {'data': {'event_type': 'message.finalized', 'payload': payload}}
        for early in (True, False):
            for source in (payload, target):
                source['error'] = 'refused'
                self.signed._telnyx_receive(event)
                del source['error']
            if early:
                _, receipt = self.send()
                self.env['connect.telnyx.delivery']._reconcile()
            self.assertNotEqual(receipt.status, 'delivered')
        target['status'] = 'delivery_failed'
        self.signed._telnyx_receive(event)
        self.assertEqual(receipt.status, 'failed')

    def test_early_read_is_not_downgraded_on_offer_delivery(self):
        payload = {'id': 'rcs-order-1', 'type': 'RCS', 'messaging_profile_id': self.agent.profile_id,
                   'to': [{'phone_number': self.phone, 'status': 'read'}]}
        self.signed._telnyx_receive({'data': {'event_type': 'message.read', 'payload': payload}})
        _, receipt = self.send()
        self.env['connect.telnyx.delivery']._reconcile()
        payload['to'][0]['status'] = 'delivered'
        self.signed._telnyx_receive({'data': {'event_type': 'message.finalized', 'payload': payload}})
        self.assertEqual(receipt.status, 'read')

    def test_offer_with_extra_recipient_is_unconfirmed(self):
        self.receipt_data = {'cc': [{'phone_number': '+12025550049'}]}
        with self.assertRaises(ValidationError):
            self.send()

    def test_delivery_matches_the_checked_recipient(self):
        _, receipt = self.send()
        payload = {'from': {'agent_id': self.agent.agent_id}, 'type': 'RCS',
                   'messaging_profile_id': self.agent.profile_id, 'id': receipt.message_sid,
                   'to': [{'phone_number': self.phone, 'status': 'delivered'}]}

        def finish(messages, **changes):
            messages._telnyx_receive({'data': {'event_type': 'message.finalized',
                                               'payload': dict(payload, **changes)}})

        finish(self.messages)
        finish(self.signed, cc=[{'phone_number': '+12025550049'}])
        finish(self.signed, to=[{'phone_number': '+12025550049', 'status': 'delivered'}])
        finish(self.signed, **{'from': {'agent_id': 'another'}})
        finish(self.signed, messaging_profile_id='other')
        finish(self.signed, type='SMS')
        self.assertEqual(receipt.status, 'queued')
        finish(self.signed, type='rCs')
        self.assertEqual(receipt.status, 'delivered')
        finish(self.signed, to=[{'phone_number': self.phone, 'status': 'delivery_failed'}])
        self.assertEqual(receipt.status, 'delivered')
        self.assertFalse(receipt.has_error)

    def test_initial_sms_fallback_statuses(self):
        self.features = {'status': 'RCS is disabled or agent is not provisioned for the carrier'}
        with patch.object(type(self.agent), '_check_fallback', return_value=self.agent.profile_id):
            for status in ('deferred', 'delivery_unconfirmed', 'read'):
                self.receipt_data = {'to': [{'phone_number': self.phone, 'status': status}]}
                if status == 'read':
                    with self.assertRaises(ValidationError):
                        self.send(sms_fallback=True, sms_fallback_from='+12025550055')
                    continue
                _, row = self.send(sms_fallback=True, sms_fallback_from='+12025550055')
                self.assertEqual(row.status, status)
                with self.assertRaises(ValidationError):
                    row.copy()
                self.assertTrue(row.message_sid)
                payload = {'type': 'SMS', 'id': row.message_sid, 'to': [{'status': 'delivered'}],
                           'messaging_profile_id': self.agent.profile_id}
                self.signed._telnyx_receive({'data': {'event_type': 'message.finalized', 'payload': payload}})
                self.assertEqual(row.status, 'delivered')

    def test_offer_delivery_uses_shared_recipient_formats(self):
        _, card = self.send()
        self.features = {'status': 'RCS is disabled or agent is not provisioned for the carrier'}
        with patch.object(type(self.agent), '_check_fallback', return_value=self.agent.profile_id):
            _, sms = self.send(sms_fallback=True, sms_fallback_from='+12025550055')
        for row in (card, sms):
            payload = {'type': row.message_type.upper(), 'id': row.message_sid,
                       'messaging_profile_id': self.agent.profile_id,
                       'to': {'phone_number': '+12025550049', 'status': 'delivered'}}
            event = {'data': {'event_type': 'message.finalized', 'payload': payload}}
            self.signed._telnyx_receive(event)
            self.assertEqual(row.status, 'queued')
            payload['to'] = [{'status': 'delivery_unconfirmed'}]
            self.signed._telnyx_receive(event)
            self.assertEqual(row.status, 'delivery_unconfirmed')
            payload['to'] = {'phone_number': self.phone, 'status': 'delivered'}
            self.signed._telnyx_receive(event)
            self.signed._telnyx_receive(event)
            self.assertEqual(row.status, 'delivered')

    def test_read_requires_signed_original_profile_and_rcs(self):
        _, card = self.send()
        payload = {'type': 'rcs', 'id': card.message_sid, 'to': [{'status': 'read'}]}
        event = {'data': {'event_type': 'message.read', 'payload': payload}}
        self.signed._telnyx_receive(event)
        self.assertEqual(card.status, 'queued')
        payload['messaging_profile_id'] = 'another'
        self.signed._telnyx_receive(event)
        self.assertEqual(card.status, 'queued')
        payload['messaging_profile_id'] = self.agent.profile_id
        self.messages._telnyx_receive(event)
        self.assertEqual(card.status, 'queued')
        self.signed._telnyx_receive(event)
        self.assertEqual(card.status, 'read')

        self.features = {'status': 'RCS is disabled or agent is not provisioned for the carrier'}
        with patch.object(type(self.agent), '_check_fallback', return_value=self.agent.profile_id):
            _, sms = self.send(sms_fallback=True, sms_fallback_from='+12025550055')
        payload.update(id=sms.message_sid, type='SMS')
        self.signed._telnyx_receive(event)
        self.assertEqual(sms.status, 'queued')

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

    def test_unsaved_lead_changes_keep_the_offer_list(self):
        receipt = self.send()[1]
        draft = self.lead.new(origin=self.lead)
        draft.phone = '+12025550049'
        self.assertEqual(draft.telnyx_offers._origin, receipt)

    def test_send_button_keeps_the_document_access_check(self):
        arch = self.env['connect.telnyx.rcs_composer'].fields_view_get(view_type='form')['arch']
        button = ElementTree.fromstring(arch).find(".//button[@name='action_send_rcs']")
        self.assertEqual(json.loads(button.get('modifiers'))['invisible'][:2], ['|', ['document_issue', '!=', False]])
