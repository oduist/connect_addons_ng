# -*- coding: utf-8 -*-
from contextlib import contextmanager
from io import BytesIO
import logging
import struct
from types import SimpleNamespace

from odoo import release
from odoo.tests import TransactionCase, new_test_user


def phone_jpeg(photo, preview):
    """Join two pictures as phones do. The Pillow of this series reads MPO files but cannot write them."""
    parts = []
    for picture in (photo, preview):
        stream = BytesIO()
        picture.save(stream, format='JPEG')
        parts.append(stream.getvalue())
    # Offsets count from the TIFF header, 10 bytes into the file. The block adds 90 bytes.
    first = len(parts[0]) + 90
    index = b'MM\0*' + struct.pack('>LH', 8, 3)
    index += struct.pack('>HHL4s', 0xB000, 7, 4, b'0100') + struct.pack('>HHLL', 0xB001, 4, 1, 2)
    index += struct.pack('>HHLL', 0xB002, 7, 32, 50) + struct.pack('>L', 0)
    index += struct.pack('>LLLHH', 0x030000, first, 0, 0, 0)
    index += struct.pack('>LLLHH', 0, len(parts[1]), first - 10, 0, 0)
    block = b'\xff\xe2' + struct.pack('>H', len(index) + 6) + b'MPF\0' + index
    return parts[0][:2] + block + parts[0][2:] + parts[1]


class PatcherCase:
    """Test case helpers that Odoo 15 and Python 3.9 do not provide."""

    def startPatcher(self, patcher):
        mock = patcher.start()
        self.addCleanup(patcher.stop)
        return mock

    @contextmanager
    def assertNoLogs(self, logger=None, level=None):
        records = []
        handler = logging.Handler(logging.getLevelName(level or 'INFO'))
        handler.emit = records.append
        target = logging.getLogger(logger)
        target.addHandler(handler)
        try:
            yield
        finally:
            target.removeHandler(handler)
        self.assertFalse([record.getMessage() for record in records])


class TelnyxTestCommon(PatcherCase, TransactionCase):

    @staticmethod
    def _create_application(friendly_name, **kwargs):
        # The provider issues a distinct ID for each stock route during a full sync.
        sid = 'restored-app' if friendly_name == 'Number Calls' else 'app-' + friendly_name.lower().replace(' ', '-')
        return SimpleNamespace(data=SimpleNamespace(id=sid))

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        settings = cls.env['connect.settings'].sudo()
        # A key must be present for get_telnyx_client() to build a client;
        # no test is allowed to reach the network, so its value is fake.
        settings.set_param('telnyx_api_key', 'test-api-key')
        settings.set_param('telnyx_auto_sync', False)
        settings.set_param('telnyx_recording_policy', 'legacy')
        # api_url is a non-stored compute: a set_param only lands in the
        # compute cache, so write the backing config parameter instead to
        # survive cache invalidation within a test.
        cls.env['ir.config_parameter'].sudo().set_param(
            'connect.api_url', 'https://odoo.example.test/')
        cls.env['ir.config_parameter'].sudo().set_param(
            'connect_telnyx.provisioning_binding', settings._telnyx_installation_key())
        routing_app = cls.env['connect.telnyx.texml'].with_context(
            install_mode=True).create({
                'name': 'Test Domain Routing',
                'code_type': 'model_method',
                'model': 'connect.telnyx.domain',
                'method': 'route_call',
            })
        cls.domain = cls.env['connect.telnyx.domain'].with_context(
            no_telnyx_create=True).create({
                'friendly_name': 'Test Domain',
                'subdomain': 'test-connect',
                'sid': 'connection-test',
                'application': routing_app.id,
            })

    @classmethod
    def _create_connect_user(cls, login, **kwargs):
        odoo_user = new_test_user(cls.env, login=login)
        vals = {'user': odoo_user.id}
        vals.update(kwargs)
        return cls.env['connect.user'].with_context(
            no_clear_cache=True, no_telnyx_create=True).create(vals)

    @classmethod
    def _grant_group(cls, user, xmlid):
        # res.users.groups_id was renamed to group_ids in Odoo 19.
        field = 'group_ids' if release.version_info[0] >= 19 else 'groups_id'
        user.write({field: [(4, cls.env.ref(xmlid).id)]})

    @classmethod
    def _create_web_phone_user(cls, login, **kwargs):
        """A PBX user whose web phone is ready to be dialled."""
        vals = {
            'telnyx_domain': cls.domain.id,
            'telnyx_client_enabled': True,
            'telnyx_client_username': 'client-{}'.format(login),
        }
        vals.update(kwargs)
        return cls._create_connect_user(login, **vals)


def subscription(keyword='STOP', sid='sms-stop', recipient='+12025550137', sender='+12025550129',
                 time='2026-03-04T10:01:02.455Z', profile='sms-default'):
    return {'event_type': 'message.received', 'occurred_at': time, 'payload': {
        'id': sid, 'from': {'phone_number': recipient}, 'to': [{'phone_number': sender}],
        'type': 'SMS', 'text': keyword, 'messaging_profile_id': profile,
    }}


def receive_subscription(env, **kwargs):
    from ..models.queue_agent import SIGNED_DOMAIN

    return env['connect.telnyx.sms.consent'].with_user(env.ref('connect.user_connect_webhook')).with_context(
        telnyx_signed_domain=SIGNED_DOMAIN)._receive(subscription(**kwargs))
