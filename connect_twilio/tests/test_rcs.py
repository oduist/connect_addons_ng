"""RCS delivery evidence, fallback, Content and inbound button replies."""

from odoo.addons.connect.compat import has_access
import base64
import json
from unittest.mock import patch
from urllib.parse import urlsplit
from uuid import uuid4

from odoo import fields, release
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import Form, tagged

from .common import response
from .service_http import ACCOUNT, OTHER, SERVICE, PHONE, PREFIX, ServiceSendHTTP
from .test_content import EXAMPLES
from .test_messaging_service import ServiceCommon

AGENT = 'rcs:pickup_' + SERVICE[2:14] + '_agent'
# The native single-recipient composer validates the numbering plan as well as E.164.
CUSTOMER = '+12025550165'
HX = 'HX' + uuid4().hex
MESSAGE_PATH = PREFIX + '/Messages.json'
TYPING_PATH = '/v3/Indicators/Typing.json'
PNG = base64.b64decode(
    'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jRZkAAAAASUVORK5CYII=')


class RcsHTTP(ServiceSendHTTP):
    def __init__(self):
        super().__init__()
        self.service.update(friendly_name='Pickup notifications')
        self.members['ChannelSenders'].update(sender=AGENT, sender_type='RCS')
        self.content = {'account_sid': ACCOUNT, 'sid': HX, 'language': 'en', 'friendly_name': 'pickup',
                        'types': {'twilio/card': EXAMPLES['twilio/card'][0],
                                  'twilio/text': {'body': 'Order {{1}} is ready for pickup.'}}}
        self.timeout = False

    def __call__(self, method, url, **kwargs):
        path = urlsplit(url).path
        if path == '/v1/Content/' + HX:
            self.calls.append((method, path, {}, {}))
            return response(self.content)
        if path == TYPING_PATH:
            self.calls.append((method, path, kwargs.get('data') or {}, {}))
            return response({'success': True})
        result = super().__call__(method, url, **kwargs)
        if self.timeout and path == MESSAGE_PATH:
            raise TimeoutError('no provider confirmation')
        return result

    @property
    def sends(self):
        return [body for method, path, body in self.changes if path == MESSAGE_PATH and method == 'POST']


@tagged('at_install', '-post_install')
class TestRcs(ServiceCommon):
    http = RcsHTTP

    def setUp(self):
        super().setUp()
        self.startPatcher(patch.object(type(self.settings), '_get_message_provider', return_value='twilio'))
        self.operator.write({'group_ids' if release.version_info[0] >= 19 else 'groups_id': [
            (4, self.env.ref('base.group_partner_manager').id)]})
        self.link(pool=True)
        self.phone = self.service.sender_ids.filtered(lambda m: m.kind == 'phone')
        self.settings.twilio_rcs_service_id = self.service
        self.messages = self.env['connect.message'].with_user(self.operator)
        self.events = self.env['connect.twilio.message.event']
        self.partner = self.env['res.partner'].create({'name': 'RCS customer', 'phone': CUSTOMER})
        self.composer = self.env['sms.composer'].with_user(self.operator)
        self.templates = self.env['connect.message_content_template']

    def template(self, **kw):
        card = self.api.content['types']['twilio/card']
        return self.templates.create(dict({
            'twilio_account_sid': ACCOUNT, 'sid': HX, 'language': self.env.ref('base.lang_en').id,
            'content_type': 'twilio/card', 'friendly_name': 'pickup', 'variables': '{"1":"Do not send me"}',
            'twilio_details': json.dumps({k: v for k, v in card.items() if k != 'actions'}),
            'twilio_alternatives': json.dumps({'twilio/text': self.api.content['types']['twilio/text']}),
            'actions': json.dumps(card['actions']), 'twilio_for_rcs': True}, **kw))

    def send(self, **kw):
        return self.messages.send(CUSTOMER, 'Ready for collection', res_model='res.partner',
                                  res_id=self.partner.id, twilio_rcs=True, **kw)

    def receipt(self, sid, source=AGENT, status='delivered', verified=True, **kw):
        return self.events._ingest(dict({
            'MessageSid': sid, 'AccountSid': ACCOUNT, 'From': source, 'To': CUSTOMER,
            'MessageStatus': status, 'MessagingServiceSid': SERVICE}, **kw), verified=verified)

    def inbound(self, *, signed=True, recovered=False, **kw):
        data = dict({
            'AccountSid': ACCOUNT, 'MessagingServiceSid': SERVICE, 'MessageSid': 'SM' + uuid4().hex,
            'MessageStatus': 'received', 'From': 'rcs:' + CUSTOMER, 'To': AGENT, 'Body': ''}, **kw)
        self.messages.sudo()._receive_twilio(
            data, verified=signed, recovered_at=fields.Datetime.now() if recovered else None)
        msg = self.messages.sudo().search([('message_sid', '=', data['MessageSid'])])
        return msg.with_user(self.operator)

    def test_explicit_mixed_pool_only_and_no_config_access(self):
        self.settings.write({'twilio_rcs_service_id': False, 'twilio_sms_service_id': self.service.id})
        with self.assertRaises(ValidationError):
            self.send()
        with self.assertRaises(ValidationError):
            self.messages.send(CUSTOMER, 'Ordinary SMS')
        self.assertFalse(self.composer.new({}).twilio_rcs_label)
        self.settings.twilio_rcs_service_id = self.service
        self.assertFalse(self.settings.with_user(self.operator).get_param('twilio_rcs_service_id'))
        self.assertFalse(self.composer.new({}).twilio_use_rcs)
        with self.assertRaises(AccessError):
            self.phone.with_user(self.operator).read(['address'])
        self.settings.write({'twilio_sms_policy': 'fixed', 'twilio_sms_sender_id': self.phone.id})
        self.messages.send(CUSTOMER, 'Ordinary SMS')
        self.assertEqual(self.api.sends[0]['From'], PHONE)
        msg = self.send()
        self.assertNotIn('From', self.api.sends[1])
        self.assertEqual(msg.twilio_service_name, 'Pickup notifications')
        self.assertEqual(msg.twilio_sender_policy, 'rcs')
        self.assertEqual(msg.message_type, 'RCS')
        self.assertFalse(msg.twilio_actual_sender or msg.twilio_delivery_channel)
        self.assertNotIn('twilio_rcs_senders', msg.fields_get())
        self.assertEqual(self.api.sends[1]['To'], CUSTOMER)
        self.assertEqual(self.api.sends[1]['MessagingServiceSid'], SERVICE)
        self.assertNotIn('FallbackFrom', self.api.sends[1])

    def test_one_request_for_rcs_and_one_for_sms_fallback(self):
        self.settings.twilio_rcs_fallback_id = self.phone
        first, second = self.send(), self.send()
        for call in self.api.sends:
            self.assertEqual(call['FallbackFrom'], PHONE)
            self.assertNotIn('From', call)
        for _ in range(2):
            self.receipt(first.message_sid, To='rcs:' + CUSTOMER)
            self.receipt(second.message_sid, PHONE)
        self.assertEqual((first.twilio_actual_sender, first.twilio_delivery_channel), (AGENT, 'rcs'))
        self.assertEqual((second.from_number, second.twilio_delivery_channel), (PHONE, 'sms'))
        self.assertIn('SMS fallback', second.name)
        self.assertEqual((first.status, second.status), ('delivered', 'delivered'))
        self.receipt(first.message_sid, PHONE, 'sent')
        self.receipt(second.message_sid, AGENT, 'read')
        self.assertEqual((first.twilio_actual_sender, second.twilio_actual_sender), (AGENT, PHONE))
        reply = self.inbound(From=CUSTOMER, To=PHONE, OriginalRepliedMessageSid=second.message_sid, Body='SMS reply')
        self.assertEqual((reply.message_type, reply.parent_message.id), ('sms', second.id))
        self.assertEqual(len(self.api.sends), 2)

    def test_provisional_channel_can_fall_back_once_and_never_undo_delivery(self):
        self.api.assigned = AGENT
        msg = self.send()
        self.assertEqual(msg.twilio_actual_sender, AGENT)
        self.receipt(msg.message_sid, AGENT, 'sent')
        self.receipt(msg.message_sid, PHONE, 'delivered')
        self.receipt(msg.message_sid, AGENT, 'sent')
        self.assertEqual((msg.twilio_delivery_channel, msg.status), ('sms', 'delivered'))
        self.receipt(msg.message_sid, AGENT, 'read')
        self.assertEqual((msg.status, msg.from_number), ('delivered', PHONE))
        self.assertEqual(len(self.api.sends), 1)

    def test_phone_exclusion_blocks_rcs_with_sms_fallback(self):
        self.env['phone.blacklist'].sudo().create({'number': CUSTOMER})
        with self.assertRaisesRegex(ValidationError, 'phone blacklist'):
            self.send()
        self.assertFalse(self.api.sends)

    def test_senderless_status_and_checked_fetch(self):
        msg = self.send()
        self.receipt(msg.message_sid, source=None)
        self.assertEqual(msg.status, 'delivered')
        self.assertFalse(msg.twilio_delivery_channel)
        row = self.api.sent[msg.message_sid]
        row.update({'from': AGENT, 'to': 'rcs:' + CUSTOMER, 'status': 'read'})
        msg.action_twilio_refresh()
        self.assertEqual((msg.status, msg.twilio_actual_sender), ('read', AGENT))
        for bad in [{'from': PHONE}, {'to': PHONE}, {'messaging_service_sid': None}, {'direction': 'inbound'}]:
            with patch.dict(row, bad), self.assertRaises(UserError):
                msg.action_twilio_refresh()

    def test_early_callback_and_invalid_senders(self):
        self.api.on_send = lambda row: self.receipt(row['sid'])
        msg = self.send()
        self.events._reconcile()
        self.assertEqual((msg.twilio_delivery_channel, msg.status), ('rcs', 'delivered'))
        self.api.on_send = None
        self.settings.twilio_rcs_fallback_id = self.phone
        other = self.send()
        for params in [{'To': PHONE}, {'MessagingServiceSid': 'MG' + uuid4().hex}, {'From': CUSTOMER},
                       {'From': 'rcs:another_agent'}, {'From': 'whatsapp:' + PHONE}, {'verified': False}]:
            self.receipt(other.message_sid, **params)
            self.assertFalse(other.twilio_actual_sender)
            self.assertEqual(other.status, 'accepted')
        self.receipt(other.message_sid, source=PHONE)
        self.assertEqual(other.twilio_actual_sender, PHONE)

    def test_no_blind_retry_and_reject_foreign_submission(self):
        self.api.timeout = True
        msg = self.send()
        self.assertEqual(msg.status, 'unconfirmed')
        self.assertFalse(msg._twilio_matchable())
        self.api.timeout = False
        for bad in [{'from': 'rcs:unknown_agent'}, {'account_sid': OTHER}, {'to': PHONE},
                    {'messaging_service_sid': 'MG' + uuid4().hex}]:
            self.api.on_send = lambda row: row.update(bad)
            receipt = self.send()
            self.assertEqual(receipt.status, 'unconfirmed')
            self.assertFalse(receipt.message_sid)
        self.assertEqual(len(self.api.sends), 5)

    def test_rcs_template_revalidates_variables_and_contents(self):
        template = self.template()
        for raw in [None, '{}', '[]', '{"1":1}', '{"1":" "}', '{"1":"ok","2":"extra"}', '{"1":"A","1":"B"}']:
            with self.assertRaises(ValidationError):
                self.send(content_sid=template.sid, content_variables=raw)
        params = {'content_sid': template.sid, 'content_variables': '{"1":"A142"}'}
        for bad in [{'language': 'fr'}, {'account_sid': OTHER}, {'sid': 'HX' + uuid4().hex}, {'types': {}}]:
            with patch.dict(self.api.content, bad), self.assertRaises(ValidationError):
                self.send(**params)
        self.assertFalse(self.api.sends)
        msg = self.send(**params)
        sent = self.api.sends[0]
        self.assertFalse({'From', 'MediaUrl', 'Body'}.intersection(sent))
        self.assertEqual(sent['ContentSid'], HX)
        self.assertEqual(json.loads(sent['ContentVariables']), {'1': 'A142'})
        self.assertIn('Order A142', msg.body)
        self.assertIn('A142 is ready', msg.twilio_rcs_alternatives)
        template.twilio_for_rcs = False
        with self.assertRaises(ValidationError):
            self.send(**params)

    def test_fallback_required_and_template_opt_in_resets(self):
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            self.template(twilio_alternatives=False)
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            self.template(twilio_account_sid=OTHER)
        template = self.template()
        template.body = 'New body'
        self.assertFalse(template.sid or template.twilio_for_rcs)
        self.assertFalse(template.copy().twilio_for_rcs)

    def test_rcs_content_composer_without_sample_data_and_switch_back_to_sms(self):
        template = self.template()
        form = Form(self.composer.with_context(
            default_res_model='res.partner', default_res_id=self.partner.id, default_composition_mode='comment'))
        self.assertTrue(form.twilio_can_send_sms)
        self.assertEqual(form.twilio_rcs_label, 'Pickup notifications')
        self.assertFalse(form.twilio_use_rcs)
        form.body = 'Draft text'
        form.twilio_use_rcs = True
        form.twilio_rcs_template_id = template
        self.assertEqual(json.loads(form.twilio_rcs_variables), {'1': ''})
        self.assertNotIn('Do not send me', form.twilio_rcs_preview)
        form.twilio_rcs_variables = '{"1":"A142"}'
        self.assertIn('A142', form.twilio_rcs_preview)
        self.assertIn('A142', form.twilio_rcs_alternatives)
        form.twilio_use_rcs = False
        self.assertEqual(form.body, 'Draft text')
        form.twilio_use_rcs = True
        form.twilio_rcs_template_id = template
        form.twilio_rcs_variables = '{"1":"B97"}'
        wizard = form.save()
        wizard.action_send_sms()
        self.assertEqual(json.loads(self.api.sends[0]['ContentVariables']), {'1': 'B97'})
        with self.assertRaises(ValidationError):
            self.messages._check_composer_provider(wizard, 'telnyx')
        self.settings.twilio_rcs_fallback_id = self.phone
        with self.assertRaises(ValidationError):
            wizard.action_send_sms()
        self.assertEqual(len(self.api.sends), 1)

    def test_verify_live_pool_company_fallback_and_options(self):
        self.settings.twilio_rcs_fallback_id = self.phone
        for opts in [{'twilio_feedback': True}, {'twilio_shorten_urls': True}, {'whatsapp': True},
                     {'twilio_send_at': fields.Datetime.now()}, {'content_variables': '{"1":"A"}'}]:
            with self.assertRaises(ValidationError):
                self.send(**opts)
        with self.assertRaises(ValidationError):
            self.messages.send('rcs:' + CUSTOMER, 'No prefix', twilio_rcs=True)
        for change in ({'sender': 'rcs:new'}, {'sender_type': 'WhatsApp'}):
            with patch.dict(self.api.members['ChannelSenders'], change), self.assertRaises(ValidationError):
                self.send()
        with patch.dict(self.api.members['PhoneNumbers'], capabilities=['Voice']), self.assertRaises(ValidationError):
            self.send()
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            self.settings.twilio_rcs_fallback_id = self.service.sender_ids.filtered(lambda r: r.kind == 'short')
        with self.assertRaises(UserError):
            self.service.action_unlink_service()
        self.settings.twilio_verify_requests = False
        with self.assertRaises(ValidationError):
            self.send()
        self.assertFalse(self.api.sends)

    def test_one_explicit_retry_preserves_original_policy(self):
        first = self.send()
        self.receipt(first.message_sid, status='failed')
        first.action_retry()
        self.assertEqual(self.api.sends[0], self.api.sends[1])
        with self.assertRaises(ValidationError):
            first.action_retry()
        second = self.send()
        self.receipt(second.message_sid, status='undelivered')
        self.settings.twilio_rcs_fallback_id = self.phone
        with self.assertRaises(ValidationError):
            second.action_retry()
        self.assertEqual(len(self.api.sends), 3)

    def test_retry_uses_the_receipt_company_when_another_company_is_current(self):
        company = self.env.company
        second = self.env['res.company'].create({'name': 'Another current office'})
        self.operator.write({'company_ids': [(4, second.id)]})
        msg = self.send()
        self.receipt(msg.message_sid, status='failed')
        msg.with_context(allowed_company_ids=[second.id, company.id]).action_retry()
        self.assertEqual(self.api.sends[0], self.api.sends[1])

    def test_incoming_button_is_data_and_retains_the_original_document(self):
        outgoing = self.send()
        self.receipt(outgoing.message_sid, To='rcs:' + CUSTOMER)
        data = dict(ButtonText='Confirm <pickup>', ButtonType='REPLY', ButtonPayload='pickup:42',
                    OriginalRepliedMessageSid=outgoing.message_sid)
        msg = self.inbound(**data)
        self.inbound(MessageSid=msg.message_sid, **data)
        self.assertEqual((msg.from_number, msg.to_number, msg.message_type), (CUSTOMER, AGENT, 'RCS'))
        self.assertEqual((msg.res_model, msg.res_id), ('res.partner', self.partner.id))
        self.assertEqual(msg.parent_message.id, outgoing.id)
        self.assertEqual((msg.twilio_button_text, msg.twilio_button_type), ('Confirm <pickup>', 'REPLY'))
        self.assertEqual(msg.sudo().twilio_button_payload, 'pickup:42')
        self.assertNotIn('twilio_button_payload', msg.fields_get())
        self.assertEqual(msg.body, 'Confirm <pickup>')
        mail = self.env['mail.message'].search([('connect_message', '=', msg.id)])
        self.assertEqual(len(mail), 1)
        self.assertEqual(mail.message_type, 'RCS')
        self.assertNotIn('<pickup>', mail.body)
        self.assertTrue(msg.twilio_can_reply_rcs)
        ctx = self.messages.action_twilio_chatter_reply(mail.id)['context']
        self.assertTrue(ctx['default_twilio_use_rcs'])
        self.assertEqual(ctx['default_recipient_single_number_itf'], CUSTOMER)
        wizard = Form(self.composer.with_context(**ctx))
        self.assertTrue(wizard.twilio_use_rcs)
        self.assertEqual(wizard.recipient_single_number_itf, CUSTOMER)
        wizard.body = 'Thank you'
        wizard.save().action_send_sms()
        self.assertEqual((len(self.api.sends), self.api.sends[-1]['To']), (2, CUSTOMER))

    def test_unsigned_or_unknown_agent_never_enters_a_thread(self):
        for kw in [dict(signed=False), dict(To='rcs:unknown'), dict(From=CUSTOMER), dict(From='rcs:private'),
                   dict(MessagingServiceSid='MG' + uuid4().hex), dict(From='whatsapp:' + CUSTOMER)]:
            msg = self.inbound(ButtonPayload='ACCEPTED', ButtonText='VOICE_CALL_REQUEST', **kw)
            self.assertTrue(msg.sudo().twilio_unmatched, str(kw))
            self.assertFalse(msg.sudo().twilio_can_reply_rcs or msg.sudo().partner or msg.sudo().res_id)
            with self.assertRaises(AccessError):
                msg.read(['body'])
            self.assertFalse(self.env['mail.message'].search_count([('connect_message', '=', msg.id)]))
        msg = self.inbound(MessagingServiceSid=False, ButtonText='VOICE_CALL_REQUEST', ButtonPayload='ACCEPTED')
        self.assertEqual(msg.messaging_service_sid, SERVICE)
        self.assertEqual(self.env['connect.twilio.whatsapp.permission']._state(ACCOUNT, PHONE, CUSTOMER), 'unknown')
        self.inbound(From='whatsapp:' + CUSTOMER, To='whatsapp:' + PHONE, ButtonPayload='ACCEPTED',
                     ButtonText='VOICE_CALL_REQUEST')
        self.assertEqual(self.env['connect.twilio.whatsapp.permission']._state(ACCOUNT, PHONE, CUSTOMER), 'unknown')

    def test_typing_is_opt_in_bound_to_verified_rcs_and_throttled(self):
        msg = self.inbound(Body='Can I collect?')
        self.assertFalse(self.api.changes)
        with self.assertRaises(ValidationError):
            msg.action_twilio_typing()
        self.settings.twilio_rcs_typing = True
        self.assertTrue(msg.twilio_can_type)
        msg.action_twilio_typing()
        self.assertEqual(self.api.changes, [('POST', TYPING_PATH, {
            'channel': 'RCS', 'from': AGENT, 'to': 'rcs:' + CUSTOMER, 'event': 'START'})])
        with self.assertRaises(UserError):
            msg.action_twilio_typing()
        with self.assertRaises(ValidationError):
            self.inbound(recovered=True, signed=False).action_twilio_typing()
        self.settings.write({'twilio_rcs_service_id': False, 'twilio_rcs_typing': False})
        with self.assertRaises(ValidationError):
            msg.action_twilio_rcs_reply()
        self.assertEqual(len(self.api.changes), 1)

    def test_mms_fallback_uses_confirmed_count_and_upload_after_commit(self):
        self.settings.twilio_allow_uploads = True
        wizard = self.composer.create({'composition_mode': 'numbers', 'twilio_use_rcs': True,
                                       'numbers': CUSTOMER, 'body': 'Photo'})
        wizard.twilio_upload_ids = self.env['ir.attachment'].with_user(self.operator).create({
            'name': 'picture.png', 'raw': PNG, 'res_model': wizard._name, 'res_id': wizard.id})
        with patch.object(type(self.messages), '_twilio_after_commit', autospec=True) as staged:
            msg = self.send(twilio_composer_id=wizard.id).sudo()
        self.assertFalse(self.api.sends)
        payload = staged.call_args.args[-1]
        msg._twilio_submit_files(payload)
        msg._twilio_submit_files(payload)
        self.assertEqual(len(self.api.sends), 1)
        self.assertNotIn('From', self.api.sends[0])
        self.assertEqual(self.api.sends[0]['MediaUrl'], payload['media_url'])
        self.receipt(msg.message_sid, PHONE)
        self.assertEqual(msg.twilio_delivery_channel, 'fallback')
        self.api.sent[msg.message_sid].update({'from': PHONE, 'status': 'delivered'})
        msg.action_twilio_refresh()
        self.assertEqual(msg.twilio_delivery_channel, 'mms')
        self.receipt(msg.message_sid, PHONE)
        self.assertEqual(msg.twilio_delivery_channel, 'mms')

    def test_missing_service_sid_requires_a_unique_agent(self):
        other = self.env['connect.twilio.messaging.service'].create({'friendly_name': 'Other'})
        other._save_service({'sid': 'MG' + uuid4().hex})
        other.sender_ids._record_pool(other, [{'kind': 'channel', 'channel_type': 'RCS',
                                               'sid': 'XE' + uuid4().hex, 'address': AGENT}])
        ambiguous = self.inbound(MessagingServiceSid=False)
        self.assertTrue(ambiguous.sudo().twilio_unmatched)
        self.assertFalse(has_access(ambiguous, 'read'))
        known = self.inbound(Body='Ready?')
        self.assertEqual(known.messaging_service_sid, SERVICE)
        self.assertTrue(known.twilio_can_reply_rcs)
        unselected = self.inbound(MessagingServiceSid=other.sid)
        self.assertTrue(unselected.sudo().twilio_unmatched)

    def test_receive_and_recover_an_agent_addressed_message_without_new_typing(self):
        sid = 'SM' + uuid4().hex
        self.api.sent[sid] = {'from': 'rcs:' + CUSTOMER, 'to': AGENT, 'sid': sid, 'body': 'Opening hours?',
                              'account_sid': ACCOUNT, 'direction': 'inbound', 'status': 'received',
                              'date_created': 'Wed, 01 Jan 2025 10:00:00 +0000', 'num_media': '0'}
        self.settings.write({'twilio_recover_message_sid': sid, 'twilio_rcs_typing': True})
        action = self.settings.action_twilio_recover_message()
        restored = self.messages.browse(action['res_id'])
        self.assertEqual((restored.from_number, restored.to_number), (CUSTOMER, AGENT))
        self.assertEqual(restored.messaging_service_sid, SERVICE)
        self.assertEqual(restored.twilio_received_at.year, 2025)
        self.assertFalse(restored.twilio_verified_arrival or restored.twilio_can_type)
        restored.action_twilio_refresh()
        self.assertEqual(self.settings.action_twilio_recover_message()['res_id'], restored.id)
        self.assertFalse(self.api.changes)

    def test_reject_cross_company_service_and_disabled_sender_removal(self):
        company = self.env['res.company'].create({'name': 'Different company'})
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            self.settings.sudo().with_company(company).twilio_rcs_service_id = self.service
        agent = self.service.sender_ids.filtered(lambda m: m.kind == 'channel')
        self.service.write({'operation': 'remove', 'selected_sender': agent.id})
        with self.assertRaises(ValidationError):
            self.service._check_pending_messages()
        self.settings.twilio_rcs_fallback_id = self.phone
        self.service.selected_sender = self.phone
        with self.assertRaises(ValidationError):
            self.service._check_pending_messages()
        self.assertFalse(self.api.changes)
