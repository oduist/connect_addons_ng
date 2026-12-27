# -*- coding: utf-8 -*-
from odoo import release
from odoo.tests import TransactionCase, new_test_user


class EightX8TestCommon(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        settings = cls.env['connect.settings'].sudo()
        # A key and subaccount must be present for the API helper to build
        # a request; no test is allowed to reach the network, so the values
        # are fake and every API call is patched.
        settings.set_param('eightx8_api_key', 'test-api-key')
        settings.set_param('eightx8_voice_subaccount_id', 'sub-test')
        settings.set_param('eightx8_auto_sync', False)
        settings.set_param('eightx8_webhook_token', 'test-webhook-token')
        # Deterministic sender resolution whatever the database holds.
        settings.set_param('eightx8_sms_sender', False)
        # api_url is a non-stored compute: a set_param only lands in the
        # compute cache, so write the backing config parameter instead to
        # survive cache invalidation within a test.
        cls.env['ir.config_parameter'].sudo().set_param(
            'connect.api_url', 'https://odoo.example.test/')
        cls.webhook_user = cls.env.ref('connect.user_connect_webhook')

    @classmethod
    def _create_connect_user(cls, login, **kwargs):
        odoo_user = new_test_user(cls.env, login=login)
        vals = {'user': odoo_user.id}
        vals.update(kwargs)
        return cls.env['connect.user'].with_context(
            no_clear_cache=True).create(vals)

    @classmethod
    def _grant_group(cls, user, xmlid):
        # res.users.groups_id was renamed to group_ids in Odoo 19.
        field = 'group_ids' if release.version_info[0] >= 19 else 'groups_id'
        user.write({field: [(4, cls.env.ref(xmlid).id)]})

    @classmethod
    def _create_phone_user(cls, login, phone='+15550100001', **kwargs):
        """A PBX user whose 8x8 phone is ready to be rung."""
        vals = {
            'eightx8_phone_enabled': True,
            'eightx8_phone_number': phone,
        }
        vals.update(kwargs)
        return cls._create_connect_user(login, **vals)

    def _as_webhook(self, model):
        return self.env[model].with_user(self.webhook_user)

    @staticmethod
    def _vca_event(**payload):
        """A Voice Call Action webhook body as 8x8 posts it."""
        data = {
            'eventId': 'evt-1',
            'callId': 'call-1',
            'sessionId': 'session-1',
            'subAccountId': 'sub-test',
            'callStatus': 'CALL_RECEIVED',
            'callDirection': 'INBOUND',
            'source': '+15550009999',
            'destination': '+15550001234',
            'timestamp': '2026-10-20T10:00:00.000Z',
        }
        data.update(payload)
        return {
            'namespace': 'VOICE',
            'eventType': 'CALL_ACTION',
            'payload': data,
        }
