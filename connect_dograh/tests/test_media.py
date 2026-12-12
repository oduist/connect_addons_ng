import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

from odoo.tests import TransactionCase, tagged

from ..deploy.media import outbound_media_url, resolve_call_uuid


@tagged('post_install', '-at_install', 'connect_dograh')
class TestDograhMedia(TransactionCase):

    def test_dograh_scope_versions(self):
        for key in ('organization_id', 'user_id'):
            self.assertEqual(
                outbound_media_url('wss://dograh.example.com/', 3, {'workflow_id': 1, key: 2}),
                'wss://dograh.example.com/api/v1/telephony/ws/1/2/3')
        with self.assertRaises(ValueError):
            outbound_media_url('wss://dograh.example.com', 3, {'workflow_id': 1})

    def test_wait_for_outbound_metadata(self):
        get_run = AsyncMock(side_effect=[
            SimpleNamespace(gathered_context=None),
            SimpleNamespace(gathered_context={'call_id': 'uuid-1'}),
        ])
        result = asyncio.run(resolve_call_uuid(get_run, 3, {'user_id': 2}))
        self.assertEqual(result, 'uuid-1')
        self.assertEqual(get_run.await_count, 2)
        get_run.assert_awaited_with(3, user_id=2)

    def test_missing_run_rejected(self):
        with self.assertRaises(ValueError):
            asyncio.run(resolve_call_uuid(AsyncMock(return_value=None), 3, {'organization_id': 2}))
