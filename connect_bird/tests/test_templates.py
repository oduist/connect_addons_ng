# -*- coding: utf-8 -*-
import json
from unittest.mock import patch

from odoo.tests import tagged

from .common import BirdApiMock, BirdTestCommon, FakeResponse, patch_bird_request

# Live item of GET /v1/sms/templates (trimmed).
SMS_TEMPLATE_ITEM = {
    'id': 'smt_6w8134jzjbadbteeca4p9e0dtm',
    'name': 'bird_otp_verification',
    'description': 'One-time passcode verification',
    'body': '{{ code }} is your verification code. Do not share it.',
    'category': 'authentication',
    'status': 'active',
    'scope': 'system',
    'available_languages': ['en'],
    'variables': [{'constraint': '4-8 digits', 'key': 'code',
                   'required': True, 'type': 'code'}],
}

# Live item of GET /v1/whatsapp/templates (trimmed).
WA_TEMPLATE_ITEM = {
    'category': 'authentication',
    'components': [
        {'example_parameters': [{'text': '123456', 'type': 'text'}],
         'text': '*{{1}}* is your verification code. For your security, '
                 'do not share this code.',
         'type': 'body'},
        {'buttons': [{'text': 'Copy code', 'type': 'url',
                      'url': 'https://example.com/{{1}}'}],
         'type': 'buttons'},
    ],
    'language': 'en',
    'name': 'bird_otp',
    'scope': 'system',
    'status': 'approved',
}


@tagged('at_install', '-post_install')
class TestBirdTemplates(BirdTestCommon):

    def test_map_sms_template(self):
        values = self.env['connect.bird.message_template'] \
            ._map_remote_sms_template(SMS_TEMPLATE_ITEM)
        self.assertEqual(values['sid'], 'smt_6w8134jzjbadbteeca4p9e0dtm')
        self.assertEqual(values['product'], 'sms')
        self.assertEqual(values['name'], 'bird_otp_verification')
        self.assertEqual(values['locale'], 'en')
        self.assertEqual(values['status'], 'active')
        self.assertEqual(
            values['body_preview'],
            '{{ code }} is your verification code. Do not share it.')
        self.assertEqual(
            json.loads(values['variables'])[0]['key'], 'code')

    def test_map_whatsapp_template(self):
        values = self.env['connect.bird.message_template'] \
            ._map_remote_whatsapp_template(WA_TEMPLATE_ITEM)
        self.assertEqual(values['sid'], 'wa:bird_otp:en')
        self.assertEqual(values['product'], 'whatsapp')
        self.assertEqual(values['name'], 'bird_otp')
        self.assertEqual(values['locale'], 'en')
        self.assertEqual(values['status'], 'approved')
        self.assertIn('verification code', values['body_preview'])
        # Positional {{1}} placeholder becomes a '1' variable key.
        self.assertEqual(
            [v['key'] for v in json.loads(values['variables'])], ['1'])

    def test_sync_both_products(self):
        pages = {
            '/sms/templates': {'data': [SMS_TEMPLATE_ITEM]},
            '/whatsapp/templates': {'data': [WA_TEMPLATE_ITEM]},
        }

        def fake_request(method, url, json=None, params=None, headers=None,
                         timeout=None):
            for path, page in pages.items():
                if url.endswith('/v1' + path):
                    return FakeResponse(200, page)
            return FakeResponse(404, {'error': {'message': 'not found'}},
                                content=b'x')

        with patch('odoo.addons.connect_bird.models.settings.httpx.request',
                   side_effect=fake_request):
            self.env['connect.bird.message_template'].sync()
        templates = self.env['connect.bird.message_template'].search([])
        self.assertEqual(len(templates), 2)
        self.assertEqual(set(templates.mapped('product')),
                         {'sms', 'whatsapp'})
        wa = templates.filtered(lambda t: t.product == 'whatsapp')
        self.assertEqual(wa.get_variable_keys(), ['1'])

    def test_sync_failure_keeps_existing_product_templates(self):
        self.env['connect.bird.message_template'].create({
            'sid': 'smt_stale',
            'product': 'sms',
            'name': 'old_sms',
            'status': 'active',
        })
        whatsapp = self.env['connect.bird.message_template'].create({
            'sid': 'wa:kept:en',
            'product': 'whatsapp',
            'name': 'kept',
            'locale': 'en',
            'status': 'approved',
        })

        def fake_request(method, url, json=None, params=None, headers=None,
                         timeout=None):
            if url.endswith('/v1/sms/templates'):
                return FakeResponse(200, {'data': [SMS_TEMPLATE_ITEM]})
            if url.endswith('/v1/whatsapp/templates'):
                return FakeResponse(
                    403, {'error': {'message': 'missing scope'}},
                    content=b'x')
            return FakeResponse(404, {'error': {'message': 'not found'}},
                                content=b'x')

        with patch('odoo.addons.connect_bird.models.settings.httpx.request',
                   side_effect=fake_request):
            self.env['connect.bird.message_template'].sync()

        self.assertFalse(self.env['connect.bird.message_template'].search(
            [('sid', '=', 'smt_stale')]))
        self.assertTrue(self.env['connect.bird.message_template'].search(
            [('sid', '=', 'smt_6w8134jzjbadbteeca4p9e0dtm')]))
        self.assertTrue(whatsapp.exists())

    def test_sync_reads_content_from_live_version(self):
        pages = {
            '/sms/templates': {'data': [{
                'id': 'smt_order', 'slug': 'order-shipped', 'name': 'Order shipped',
                'status': 'active', 'scope': 'workspace', 'category': 'transactional',
                'live_version_id': 'smv_1', 'default_language': 'de',
                'available_languages': ['de', 'en'],
            }]},
            '/sms/templates/smt_order/versions/smv_1': {
                'variables': [{'key': 'order', 'type': 'text', 'required': True,
                               'constraint': ''}],
                'languages': {'en': {'text': 'Order {{ order }}'},
                              'de': {'text': 'Bestellung {{ order }}'}},
            },
            '/whatsapp/templates': {'data': [{
                'id': 'wat_order', 'slug': 'order_update', 'name': 'Order update',
                'status': 'active', 'scope': 'workspace', 'category': 'utility',
                'live_version_id': 'wav_1', 'default_language': 'en',
                'available_languages': ['en', 'de'],
                'languages': {'en': {'status': 'approved'},
                              'de': {'status': 'approved'},
                              'fr': {'status': 'rejected'}},
            }]},
            '/whatsapp/templates/wat_order/versions/wav_1': {
                'variables': [{'key': 'order_id', 'type': 'text', 'required': True,
                               'constraint': ''}],
                'languages': {
                    lang: {'components': [{'type': 'body', 'text': text}]}
                    for lang, text in (('en', 'Order {{order_id}}'),
                                       ('de', 'Bestellung {{order_id}}'))},
            },
        }

        def fake_request(method, url, json=None, params=None, headers=None,
                         timeout=None):
            return FakeResponse(200, pages[url.split('/v1', 1)[1]])

        Template = self.env['connect.bird.message_template']
        with patch('odoo.addons.connect_bird.models.settings.httpx.request',
                   side_effect=fake_request):
            self.assertTrue(Template.sync())
        sms = Template.search([('sid', '=', 'smt_order')])
        self.assertEqual(sms.locale, 'de')
        self.assertEqual(sms.body_preview, 'Bestellung {{ order }}')
        self.assertEqual(sms.get_variable_keys(), ['order'])
        whatsapp = Template.search([('product', '=', 'whatsapp')])
        self.assertEqual(set(whatsapp.mapped('sid')),
                         {'wa:order_update:en', 'wa:order_update:de'})
        self.assertEqual(set(whatsapp.mapped('name')), {'order_update'})
        self.assertEqual(set(whatsapp.mapped('status')), {'approved'})
        self.assertEqual(whatsapp[0].get_variable_keys(), ['order_id'])
        self.assertIn('Order {{order_id}}', whatsapp.mapped('body_preview'))

    def test_sms_language_comes_from_the_live_version(self):
        Template = self.env['connect.bird.message_template']
        version = {
            'default_language': 'en', 'variables': [],
            'languages': {'de': {'text': 'Hallo'}, 'en': {'text': 'Hello'}},
        }
        item = {'id': 'smt_draft', 'name': 'Draft', 'live_version_id': 'smv_1',
                'default_language': 'fr', 'available_languages': ['de', 'en']}
        with patch_bird_request(BirdApiMock(default=version)):
            rows = [Template._map_remote_sms_template(row)
                    for row in Template._with_remote_content(item, 'sms')]
        self.assertEqual([(row['locale'], row['body_preview']) for row in rows],
                         [('en', 'Hello')])

    def test_whatsapp_language_lists_only_its_variables(self):
        Template = self.env['connect.bird.message_template']
        version = {
            'variables': [{'key': key, 'type': 'text', 'required': True}
                          for key in ('first_name', 'last_name', 'vip', 'header_url')],
            'languages': {
                'en': {'components': [{'type': 'body', 'text': 'Hi {{first_name}}'}]},
                'fr': {'components': [{'type': 'body', 'text': 'Bonjour {{ last_name }}'}],
                       'parameter_bindings': {
                           'last_name': '{% if vip %}VIP {% endif %}{{ last_name }}'}},
            },
        }
        item = {'id': 'wat_names', 'slug': 'names', 'live_version_id': 'wav_1',
                'available_languages': ['en', 'fr']}
        with patch_bird_request(BirdApiMock(default=version)):
            rows = [Template._map_remote_whatsapp_template(row)
                    for row in Template._with_remote_content(item, 'whatsapp')]
        self.assertEqual(
            [[v['key'] for v in json.loads(row['variables'])] for row in rows],
            [['first_name', 'header_url'], ['last_name', 'vip', 'header_url']])
