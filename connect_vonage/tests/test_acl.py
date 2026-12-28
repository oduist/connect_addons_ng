# -*- coding: utf-8 -*-
"""ACL tests for the connect.ncco model (ADR-149)."""
import json

from odoo.exceptions import AccessError
from odoo.models import check_method_name
from odoo.tests import tagged, new_test_user

from .common import VonageTestCommon


@tagged('at_install', '-post_install')
class TestVonageAcl(VonageTestCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.ncco = cls.env['connect.ncco'].create({
            'name': 'ACL probe',
            'ncco': json.dumps([{'action': 'talk', 'text': 'Hi'}]),
        })
        cls.connect_user = new_test_user(
            cls.env, login='vonage_acl_user',
            groups='base.group_user,connect.group_user')
        cls.plain_user = new_test_user(
            cls.env, login='vonage_acl_plain', groups='base.group_user')

    def test_connect_user_can_read(self):
        record = self.env['connect.ncco'].with_user(
            self.connect_user).browse(self.ncco.id)
        self.assertEqual(record.name, 'ACL probe')

    def test_connect_user_cannot_write(self):
        with self.assertRaises(AccessError):
            self.env['connect.ncco'].with_user(
                self.connect_user).browse(self.ncco.id).write(
                    {'name': 'Hacked'})

    def test_connect_user_cannot_create(self):
        with self.assertRaises(AccessError):
            self.env['connect.ncco'].with_user(self.connect_user).create(
                {'name': 'New', 'ncco': '[]'})

    def test_plain_user_cannot_read(self):
        with self.assertRaises(AccessError):
            self.env['connect.ncco'].with_user(
                self.plain_user).browse(self.ncco.id).read(['name'])

    def test_webhook_user_can_read(self):
        webhook_user = self.env.ref('connect.user_connect_webhook')
        record = self.env['connect.ncco'].with_user(
            webhook_user).browse(self.ncco.id)
        self.assertEqual(record.name, 'ACL probe')

    def test_internal_methods_are_not_public(self):
        for model, method in (
                ('connect.settings', '_vonage_get_client'),
                ('connect.settings', '_vonage_get_jwt_client'),
                ('connect.settings', '_vonage_create_call'),
                ('connect.message', '_receive_vonage'),
                ('connect.message', '_vonage_update_message_status')):
            with self.subTest(method=method), self.assertRaises(AccessError):
                self.assertTrue(callable(getattr(self.env[model], method)))
                check_method_name(method)

    def test_only_admins_run_account_actions(self):
        with self.mock_vonage_client() as client:
            for user in (self.connect_user, self.plain_user):
                settings = self.env['connect.settings'].with_user(user)
                for method in ('sync_vonage', 'sync_vonage_application',
                               'get_vonage_balance'):
                    with self.subTest(user=user.login, method=method):
                        with self.assertRaises(AccessError):
                            getattr(settings, method)()
            self.assertFalse(client.mock_calls)

    def test_webhook_user_cannot_change_callerids(self):
        callerid = self.env['connect.vonage.outgoing_callerid'].create({
            'number': '+15550001111', 'friendly_name': 'Main'})
        with self.assertRaises(AccessError):
            callerid.with_user(self.env.ref('connect.user_connect_webhook')).write(
                {'friendly_name': 'Changed'})
