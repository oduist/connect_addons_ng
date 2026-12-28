# -*- coding: utf-8 -*-
from unittest.mock import MagicMock

from odoo.tests import TransactionCase, new_test_user


def make_response(status_code=200, json_data=None, content=b'{}'):
    """Build a requests.Response-like mock for _infobip_api_request tests."""
    response = MagicMock()
    response.status_code = status_code
    response.content = content
    if json_data is None:
        json_data = {}
    response.json.return_value = json_data
    return response


def call_log_event(call_id, etype, direction='INBOUND', **log):
    """A final call event: Infobip sends a callLog instead of a call."""
    return {
        'callId': call_id,
        'timestamp': '2026-07-11T10:02:00.000Z',
        'type': etype,
        'properties': {'callLog': dict(log, callId=call_id, direction=direction)},
    }


def count_locks(cr, key):
    """How often this database session holds the event lock of a key."""
    cr.execute("""
        SELECT count(*) FROM pg_locks
         WHERE locktype = 'advisory' AND pid = pg_backend_pid() AND objsubid = 1
           AND objid::bigint = hashtext(%s)::bigint & 4294967295
    """, [key])
    return cr.fetchone()[0]


class InfobipTestCommon(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.settings = cls.env['connect.settings'].sudo()
        # Seed the singleton: fake credentials, verification off so tests
        # never hit the network or the webhook auth path.
        cls.settings.set_param('infobip_base_url', 'https://test.api.infobip.com')
        cls.settings.set_param('infobip_api_key', 'TESTKEY123')
        cls.settings.set_param('infobip_verify_requests', False)
        cls.settings.set_param('infobip_auto_sync', False)
        cls.settings.set_param('infobip_calls_configuration_id', 'cfg-test')

    @classmethod
    def _create_connect_user(cls, login, **kwargs):
        odoo_user = new_test_user(cls.env, login=login)
        vals = {'user': odoo_user.id}
        vals.update(kwargs)
        return cls.env['connect.user'].with_context(
            no_clear_cache=True, no_infobip_create=True).create(vals)
