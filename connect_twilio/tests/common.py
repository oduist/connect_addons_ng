# -*- coding: utf-8 -*-
import json
from contextlib import nullcontext
from unittest.mock import patch
from uuid import uuid4

from odoo.tests import TransactionCase, new_test_user
from twilio.http.response import Response

_NUMBER_BLOCK = uuid4().int % 100000


def fixture_number(slot):
    # Keep one disjoint range per test process, away from saved demo contacts.
    return '+1555%05d%02d' % (_NUMBER_BLOCK, slot)


def response(payload=None, status=200):
    return Response(status, json.dumps(payload) if payload is not None else '', {})


class PatcherCase:
    """Odoo 15 test cases have no startPatcher()."""

    def startPatcher(self, patcher):
        mock = patcher.start()
        self.addCleanup(patcher.stop)
        return mock


class TwilioTestCommon(PatcherCase, TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # Separate real connections cannot see uncommitted fixtures and
        # would commit a rejected recipient past TransactionCase rollback.
        isolated = patch.object(type(cls.env['connect.twilio.messaging.consent']),
                                '_independent_cursor', side_effect=lambda: nullcontext(cls.env.cr))
        isolated.start()
        cls.addClassCleanup(isolated.stop)
        # Isolate tests that turn verification off from an installed
        # database's stricter shared-key policy. Rolled back by TransactionCase.
        settings = cls.env['connect.settings'].sudo()
        settings.set_param('twilio_signature_mode', 'token')
        settings.set_param('twilio_auto_sync', False)
        settings.search([], limit=1).write({'twilio_sms_ie_key': False, 'display_twilio_sms_ie_secret': False,
                                            'twilio_region': 'us1', 'twilio_edge': 'ashburn'})
        settings.search([], limit=1).write({'twilio_sms_service_id': False, 'twilio_wa_service_id': False,
                                            'twilio_sms_sender_id': False, 'twilio_sms_policy': 'pool',
                                            'twilio_rcs_service_id': False, 'twilio_rcs_fallback_id': False,
                                            'twilio_rcs_typing': False, 'twilio_require_consent': False, 'twilio_manage_consent': False,
                                            'twilio_quiet_rule': 'off'})

    @classmethod
    def _create_connect_user(cls, login, **kwargs):
        odoo_user = new_test_user(cls.env, login=login)
        vals = {
            'user': odoo_user.id,
            'sip_enabled': False,
            'client_enabled': False,
        }
        vals.update(kwargs)
        return cls.env['connect.user'].with_context(
            no_clear_cache=True, no_twilio_create=True).create(vals)
