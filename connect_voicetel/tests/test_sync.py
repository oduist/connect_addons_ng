# -*- coding: utf-8 -*-
"""Account sync against an SDK whose iter() is a single-use generator.

The voiceml SDK's ``iter()`` yields lazily, page by page. The sync walks the
account listing twice -- once to upsert, once to find what exists only in
Odoo -- and an exhausted generator made that second pass match every record:
a sync deleted all numbers, and all verified caller IDs on the account.
"""
from types import SimpleNamespace
from unittest.mock import patch

from odoo.tests import tagged, new_test_user

from .common import VoiceTelTestCommon


class _FakeResource:
    """An SDK list resource: iter() hands out a generator, like the SDK."""

    def __init__(self, items):
        self.items = list(items)
        self.updated = []
        self.deleted = []

    def iter(self, **kwargs):
        return (item for item in self.items)

    def update(self, sid, **kwargs):
        self.updated.append(sid)

    def delete(self, sid):
        self.deleted.append(sid)


class _FakeClient:

    def __init__(self, numbers=(), caller_ids=()):
        self.incoming_phone_numbers = _FakeResource(numbers)
        self.outgoing_caller_ids = _FakeResource(caller_ids)


def _remote(sid, phone_number, friendly_name=None):
    return SimpleNamespace(
        sid=sid, phone_number=phone_number,
        friendly_name=friendly_name or phone_number)


@tagged('at_install', '-post_install')
class TestAccountSync(VoiceTelTestCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env['connect.settings'].sudo().set_param('voicetel_auto_sync', True)
        cls.Settings = type(cls.env['connect.settings'])

    def _client(self, client):
        """Everything that may reach the account goes to the fake client:
        creating a caller ID with a SID already pushes its friendly name."""
        return patch.object(
            self.Settings, 'get_voicetel_client', return_value=client)

    def test_number_sync_keeps_the_numbers_still_on_the_account(self):
        Number = self.env['connect.voicetel.number'].with_context(
            skip_voicetel_sync=True)
        client = _FakeClient(numbers=[_remote('PNkept', '+15551230001')])
        with self._client(client):
            kept = Number.create(
                {'phone_number': '+15551230001', 'sid': 'PNkept'})
            gone = Number.create(
                {'phone_number': '+15551230002', 'sid': 'PNgone'})
            self.env['connect.voicetel.number'].sync()

        self.assertTrue(kept.exists(), 'a number on the account must survive')
        self.assertFalse(gone.exists(), 'a number gone from the account goes')

    def test_callerid_sync_keeps_the_verified_caller_ids(self):
        Cid = self.env['connect.voicetel.outgoing_callerid'].with_context(
            skip_validation=True)
        client = _FakeClient(
            caller_ids=[_remote('PNcidkept', '+15551240001', 'Kept')])
        with self._client(client):
            kept = Cid.create({
                'friendly_name': 'Kept', 'number': '+15551240001',
                'sid': 'PNcidkept', 'status': 'validated',
            })
            pending = Cid.create({
                'friendly_name': 'Pending', 'number': '+15551240002',
            })
            gone = Cid.create({
                'friendly_name': 'Gone', 'number': '+15551240003',
                'sid': 'PNcidgone', 'status': 'validated',
            })
            self.env['connect.voicetel.outgoing_callerid'].sync()

        self.assertTrue(kept.exists(), 'a verified caller ID must survive')
        self.assertTrue(
            pending.exists(),
            'a caller ID waiting for its verification call has no SID yet')
        self.assertFalse(gone.exists())
        # Nothing is deleted on the account: the removed row was absent there.
        self.assertEqual(client.outgoing_caller_ids.deleted, [])

    def test_callerid_sync_drops_an_owned_number_gone_from_the_account(self):
        """The cleanup must not trip over unlink()'s owned-number guard."""
        Cid = self.env['connect.voicetel.outgoing_callerid'].with_context(
            skip_validation=True)
        with self._client(_FakeClient()):
            gone = Cid.create({
                'friendly_name': 'Released', 'number': '+15551250001',
                'sid': 'PNreleased', 'callerid_type': 'number',
            })
            self.env['connect.voicetel.outgoing_callerid'].sync()

        self.assertFalse(gone.exists())

    def test_sms_composer_lists_the_voicetel_numbers(self):
        """A user whose messaging provider is VoiceTel picks a VoiceTel sender."""
        self.env['connect.voicetel.number'].with_context(
            skip_voicetel_sync=True).create(
                {'phone_number': '+15551260001', 'sid': 'PNsms'})
        odoo_user = new_test_user(
            self.env, login='vtsmsuser',
            groups='base.group_user,connect.group_user')
        self.env['connect.user'].with_context(
            no_clear_cache=True, no_voicetel_create=True).create({
                'user': odoo_user.id,
                'voicetel_sip_enabled': False,
                'message_provider': 'voicetel',
            })

        numbers = self.env['sms.composer'].with_user(
            odoo_user)._list_all_numbers()

        self.assertIn(('+15551260001', '+15551260001'), numbers)
