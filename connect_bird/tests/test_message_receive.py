# -*- coding: utf-8 -*-
from unittest.mock import patch

from psycopg2.extensions import TransactionRollbackError

from odoo.tests import tagged
from odoo.tools import mute_logger

from .common import BirdTestCommon


def inbound_data(message_id='msg-in-1', sender='+31612345678',
                 to='+15550001', text='Hello there', **extra):
    data = {
        'sms_id': message_id,
        'from': sender,
        'to': to,
        'text': text,
        'direction': 'inbound',
    }
    data.update(extra)
    return data


@tagged('at_install', '-post_install')
class TestBirdMessageReceive(BirdTestCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.number = cls._make_number('+15550001', 'sms')

    def test_inbound_sms_creates_message(self):
        self.env['connect.message']._receive_bird(
            inbound_data(), 'sms.received')
        message = self.env['connect.message'].search(
            [('bird_message_id', '=', 'msg-in-1')])
        self.assertEqual(len(message), 1)
        self.assertEqual(message.from_number, '+31612345678')
        self.assertEqual(message.to_number, '+15550001')
        self.assertEqual(message.body, 'Hello there')
        self.assertEqual(message.status, 'received')
        self.assertEqual(message.direction, 'incoming')
        self.assertEqual(message.message_type, 'sms')
        self.assertEqual(message.bird_number, self.number)

    def test_inbound_is_idempotent(self):
        data = inbound_data(message_id='msg-dup')
        self.env['connect.message']._receive_bird(data, 'sms.received')
        self.env['connect.message']._receive_bird(data, 'sms.received')
        self.assertEqual(self.env['connect.message'].search_count(
            [('bird_message_id', '=', 'msg-dup')]), 1)

    def test_inbound_whatsapp_type(self):
        data = inbound_data(message_id='msg-wa')
        del data['sms_id']
        data['whatsapp_id'] = 'msg-wa'
        self.env['connect.message']._receive_bird(data, 'whatsapp.received')
        message = self.env['connect.message'].search(
            [('bird_message_id', '=', 'msg-wa')])
        self.assertEqual(message.message_type, 'WhatsApp')

    def test_inbound_whatsapp_object_shape(self):
        # WhatsApp objects carry contact/business phone number objects
        # instead of plain from/to.
        self.env['connect.message']._receive_bird({
            'id': 'wam-in-1',
            'direction': 'inbound',
            'contact': {'phone_number': '+31655555555'},
            'business': {'phone_number': '+15550001'},
            'text': 'hello from wa',
        }, 'whatsapp.received')
        message = self.env['connect.message'].search(
            [('bird_message_id', '=', 'wam-in-1')])
        self.assertEqual(len(message), 1)
        self.assertEqual(message.from_number, '+31655555555')
        self.assertEqual(message.to_number, '+15550001')
        self.assertEqual(message.bird_number, self.number)
        self.assertEqual(message.message_type, 'WhatsApp')

    def test_inbound_media(self):
        data = inbound_data(
            message_id='msg-img', text='see this',
            media=[{'url': 'https://media.example.com/a.jpg',
                    'content_type': 'image/jpeg'}])
        self.env['connect.message']._receive_bird(data, 'sms.received')
        message = self.env['connect.message'].search(
            [('bird_message_id', '=', 'msg-img')])
        self.assertEqual(message.media_url, 'https://media.example.com/a.jpg')
        self.assertEqual(message.media_content_type, 'image/jpeg')
        self.assertEqual(message.num_media, 1)
        self.assertEqual(message.body, 'see this')

    def test_inbound_links_partner(self):
        partner = self.env['res.partner'].create({
            'name': 'Bird Caller',
            'phone': '+31699999999',
        })
        self.env['connect.message']._receive_bird(
            inbound_data(message_id='msg-partner', sender='+31699999999'),
            'sms.received')
        message = self.env['connect.message'].search(
            [('bird_message_id', '=', 'msg-partner')])
        self.assertEqual(message.partner, partner)

    def test_message_configuration_routing(self):
        self.env['connect.bird.message_configuration'].create({
            'number': self.number.id,
            'destination': 'res.partner',
            'default_values': "{'comment': 'from bird'}",
        })
        self.env['connect.message']._receive_bird(
            inbound_data(message_id='msg-route', sender='+31688888888'),
            'sms.received')
        message = self.env['connect.message'].search(
            [('bird_message_id', '=', 'msg-route')])
        self.assertEqual(message.res_model, 'res.partner')
        self.assertTrue(message.res_id)
        partner = self.env['res.partner'].browse(message.res_id)
        self.assertEqual(partner.phone, '+31688888888')
        self.assertEqual(message.partner, partner)

    def test_inbound_threads_into_conversation(self):
        # An earlier outgoing message established the conversation target.
        partner = self.env['res.partner'].create({
            'name': 'Thread Partner', 'phone': '+31677777777'})
        first = self.env['connect.message'].sudo().create({
            'bird_message_id': 'msg-out-th',
            'from_number': self.number.number,
            'to_number': '+31677777777',
            'body': 'hi',
            'status': 'sent',
            'res_model': 'res.partner',
            'res_id': partner.id,
        })
        self.env['connect.message']._receive_bird(
            inbound_data(message_id='msg-reply', sender='+31677777777'),
            'sms.received')
        message = self.env['connect.message'].search(
            [('bird_message_id', '=', 'msg-reply')])
        self.assertEqual(message.parent_message, first)
        self.assertEqual(message.res_model, 'res.partner')
        self.assertEqual(message.res_id, partner.id)

    def test_thread_is_scoped_to_provider_and_product(self):
        partner = self.env['res.partner'].create({'name': 'Unrelated thread'})
        for bird_id, product in ((False, 'sms'), ('wam_other', 'WhatsApp')):
            self.env['connect.message'].sudo().create({
                'bird_message_id': bird_id, 'message_type': product,
                'from_number': self.number.number, 'to_number': '+31676543210',
                'sender_user': self.env.uid, 'status': 'sent',
                'res_model': 'res.partner', 'res_id': partner.id,
            })
        Message = self.env['connect.message']
        Message._receive_bird(
            inbound_data(message_id='sms_isolated', sender='+31676543210'),
            'sms.received')
        reply = Message.search([('bird_message_id', '=', 'sms_isolated')])
        self.assertTrue(reply)
        self.assertFalse(reply.parent_message)
        self.assertNotEqual(reply.res_id, partner.id)

    def test_reply_survives_removed_target_model(self):
        self.env['connect.message'].sudo().create({
            'bird_message_id': 'sms_gone', 'message_type': 'sms',
            'from_number': self.number.number, 'to_number': '+31676543211',
            'status': 'sent', 'res_model': 'connect.removed.model', 'res_id': 1,
        })
        self.env['connect.message']._receive_bird(
            inbound_data(message_id='sms_after', sender='+31676543211'),
            'sms.received')
        reply = self.env['connect.message'].search(
            [('bird_message_id', '=', 'sms_after')])
        self.assertEqual(reply.res_model, 'res.partner')
        self.assertTrue(reply.res_id)

    def test_failed_destination_keeps_message(self):
        self.env['connect.bird.message_configuration'].create({
            'number': self.number.id,
            'default_values': "{'country_id': 999999999}",
        })
        with mute_logger('odoo.sql_db'):
            self.env['connect.message']._receive_bird(
                inbound_data(message_id='sms_kept', sender='+31676543212'),
                'sms.received')
        message = self.env['connect.message'].search(
            [('bird_message_id', '=', 'sms_kept')])
        self.assertEqual(message.body, 'Hello there')
        self.assertFalse(message.res_id)

    def test_inbound_whatsapp_published_shape(self):
        Message = self.env['connect.message']
        common = {
            'direction': 'inbound',
            'from': {'phone_number': '+31655555556', 'display_name': 'Alex'},
            'to': {'phone_number': self.number.number},
        }
        media = {'url': 'https://media.example.com/a.jpg',
                 'mime_type': 'image/jpeg', 'caption': 'My order'}
        for bird_id, content, body in (
                ('wam_text', {'text': {'body': 'Hello'}}, 'Hello'),
                ('wam_image', {'image': media}, 'My order'),
                ('wam_tap', {'interactive_reply': {
                    'type': 'button', 'button': {'slug': 'yes', 'text': 'Yes'}}}, 'Yes')):
            Message._receive_bird(
                dict(common, whatsapp_id=bird_id, **content), 'whatsapp.received')
            message = Message.search([('bird_message_id', '=', bird_id)])
            self.assertEqual(message.from_number, '+31655555556')
            self.assertEqual(message.to_number, self.number.number)
            self.assertEqual(message.bird_number, self.number)
            self.assertEqual(message.body, body)
            if 'image' in content:
                self.assertEqual(message.media_url, media['url'])
                self.assertEqual(message.media_content_type, 'image/jpeg')

    def test_inbound_whatsapp_user_without_phone_number(self):
        self.env['connect.message']._receive_bird({
            'whatsapp_id': 'wam_bsuid', 'direction': 'inbound',
            'from': {'bsuid': 'US.13491208655302741918'},
            'to': {'phone_number': self.number.number}, 'text': {'body': 'Hi'},
        }, 'whatsapp.received')
        message = self.env['connect.message'].search(
            [('bird_message_id', '=', 'wam_bsuid')])
        self.assertEqual(message.from_number, 'US.13491208655302741918')
        self.assertEqual(message._format_bird_recipient(message.from_number),
                         message.from_number)

    def test_inbound_mms_published_shape(self):
        self.env['connect.message']._receive_bird(inbound_data(
            message_id='sms_mms', media=[
                {'mime_type': 'image/png', 'url': None},
                {'mime_type': 'image/jpeg', 'url': 'https://media.example.com/b.jpg'},
            ]), 'sms.received')
        message = self.env['connect.message'].search(
            [('bird_message_id', '=', 'sms_mms')])
        self.assertEqual(message.media_url, 'https://media.example.com/b.jpg')
        self.assertEqual(message.media_content_type, 'image/jpeg')
        self.assertEqual(message.num_media, 2)

    def test_inbound_mms_with_only_a_subject(self):
        data = inbound_data(message_id='sms_subject', subject='Order 42')
        del data['text']
        self.env['connect.message']._receive_bird(data, 'sms.received')
        self.assertEqual(self.env['connect.message'].search(
            [('bird_message_id', '=', 'sms_subject')]).body, 'Order 42')

    def test_concurrent_update_reaches_the_controller(self):
        partner = type(self.env['res.partner'])
        for method in ('create_record_from_message', 'get_partner_by_number'):
            with patch.object(partner, method, autospec=True,
                              side_effect=TransactionRollbackError()), \
                    self.assertRaises(TransactionRollbackError):
                self.env['connect.message']._receive_bird(
                    inbound_data(message_id='sms_' + method, sender='+31676543213'),
                    'sms.received')

    def test_reply_belongs_to_the_contact_written_to(self):
        Message = self.env['connect.message']
        partners = self.env['res.partner'].create([
            {'name': name, 'phone': '+31676543215'} for name in ('First', 'Second')])
        for partner in partners:
            sent = Message._register_bird_outgoing_message(
                {'id': 'sms_to_%s' % partner.id, 'status': 'accepted',
                 'from': self.number.number}, self.number, 'sms',
                '+31676543215', 'hi', partner.id, 'res.partner')
            self.assertEqual(sent.partner, partner)
            bird_id = 'sms_from_%s' % partner.id
            Message._receive_bird(
                inbound_data(message_id=bird_id, sender='+31676543215'), 'sms.received')
            reply = Message.search([('bird_message_id', '=', bird_id)])
            self.assertEqual(reply.partner, partner)
            self.assertEqual(reply.res_id, partner.id)
            chatter = partner.message_ids.filtered(
                lambda rec: rec.connect_message == reply)
            self.assertEqual(chatter.author_id, partner)

    def test_reply_threads_past_unmerged_receipt(self):
        Message = self.env['connect.message']
        partner = self.env['res.partner'].create({'name': 'Without a number'})
        values = {
            'bird_message_id': 'sms_overtaken', 'message_type': 'sms',
            'from_number': self.number.number, 'to_number': '+31676543216',
            'status': 'sent',
        }
        sent = Message.sudo().create(dict(
            values, sender_user=self.env.uid, bird_status_only=False,
            res_model='res.partner', res_id=partner.id))
        Message.sudo().create(dict(values, bird_status_only=True))
        Message._receive_bird(
            inbound_data(message_id='sms_threaded', sender='+31676543216'),
            'sms.received')
        reply = Message.search([('bird_message_id', '=', 'sms_threaded')])
        self.assertEqual(reply.parent_message, sent)
        self.assertEqual(reply.res_id, partner.id)

    def test_failed_post_keeps_message(self):
        with patch.object(type(self.env['res.partner']), 'message_post', autospec=True,
                          side_effect=ValueError('post')), \
                self.assertLogs('odoo.addons.connect_bird.models.message', 'ERROR'):
            self.env['connect.message']._receive_bird(
                inbound_data(message_id='sms_nopost', sender='+31676543214'),
                'sms.received')
        self.assertTrue(self.env['connect.message'].search(
            [('bird_message_id', '=', 'sms_nopost')]))
