# -*- coding: utf-8 -*-
"""Access of ordinary users to the web phone and the PBX configuration."""
import json

from lxml import etree

from odoo.exceptions import AccessError
from odoo.tests import Form, HttpCase, new_test_user, tagged


@tagged('post_install', '-at_install', 'connect_freeswitch')
class TestClientAccess(HttpCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.user = new_test_user(
            cls.env, login='fs_client_user', password='fs_client_user',
            groups='base.group_user,connect.group_user')
        cls.connect_user = cls.env['connect.user'].create({
            'user': cls.user.id, 'webrtc_enabled': True})
        cls.gateway = cls.env['connect.freeswitch.gateway'].create({
            'name': 'client-access-gw', 'proxy': 'sip.example.com'})
        cls.route = cls.env['connect.freeswitch.outgoing_route'].create({
            'name': 'Client access', 'pattern': r'^\+999\d+$',
            'gateway': cls.gateway.id, 'priority': -100})
        settings = cls.env['connect.settings'].sudo()
        settings.set_param('freeswitch_socket_url', 'wss://fs.example.com:8082')
        settings.set_param('freeswitch_domain', 'fs.example.com')
        settings.set_param('freeswitch_ice_servers', 'stun:stun.example.com:3478')

    def test_infrastructure_is_hidden_from_users(self):
        for model in ('gateway', 'outgoing_route', 'template'):
            records = self.env['connect.freeswitch.%s' % model]
            with self.assertRaises(AccessError):
                records.with_user(self.user).search([], limit=1).read(['name'])

    def test_only_admins_can_assign_extensions(self):
        admin = new_test_user(
            self.env, login='fs_client_admin',
            groups='base.group_user,connect.group_admin')
        for view, button in (
                ('view_freeswitch_callflow_form', 'create_extension'),
                ('view_connect_fs_fifo_form', 'create_extension'),
                ('view_connect_user_form_freeswitch', 'create_freeswitch_extension')):
            view = self.env.ref('connect_freeswitch.%s' % view)
            form = view.inherit_id or view
            for user, visible in ((self.user, False), (admin, True)):
                arch = etree.fromstring(self.env[view.model].with_user(
                    user).fields_view_get(form.id, 'form')['arch'])
                # Odoo 15 keeps a group-restricted node and makes it invisible.
                modifiers = json.loads(
                    arch.find('.//button[@name="%s"]' % button).get('modifiers') or '{}')
                self.assertEqual(modifiers.get('invisible') is not True, visible)

    def test_forms_require_what_freeswitch_needs(self):
        admin = new_test_user(
            self.env, login='fs_client_forms',
            groups='base.group_user,connect.group_admin')
        gateway = Form(self.env['connect.freeswitch.gateway'].with_user(admin))
        gateway.name = 'client-form-gw'
        gateway.proxy = 'sip.example.com'
        with self.assertRaisesRegex(AssertionError, 'username'):
            gateway.save()
        gateway.register = False
        gateway.save()

        flow = Form(self.env['connect.freeswitch.callflow'].with_user(admin))
        flow.name = 'Client form'
        flow.voicemail_enabled = True
        with self.assertRaisesRegex(AssertionError, 'voicemail_prompt'):
            flow.save()
        flow.voicemail_prompt = 'Leave a message.'
        flow.save()

    def test_routing_works_without_model_access(self):
        route = self.env['connect.freeswitch.outgoing_route'].with_user(
            self.user)._matching_route('+99912345')
        self.assertEqual(route.id, self.route.id)
        self.assertEqual(route.gateway.name, 'client-access-gw')

    def test_legacy_config_route_matches_the_phone_config(self):
        self.authenticate('fs_client_user', 'fs_client_user')
        config = self.url_open(
            '/connect/webrtc/config',
            data=json.dumps({'jsonrpc': '2.0', 'method': 'call', 'params': {}}),
            headers={'Content-Type': 'application/json'}).json()['result']
        expected = self.env['connect.settings'].with_user(
            self.user).get_webrtc_config()
        self.assertTrue(config['enabled'])
        self.assertTrue(config.pop('password'))
        expected.pop('password')
        self.assertEqual(config, expected)
        self.assertEqual(
            config['iceServers'], [{'urls': 'stun:stun.example.com:3478'}])
