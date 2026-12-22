# -*- coding: utf-8 -*-
import json

from odoo.tests import TransactionCase, new_test_user
from twilio.http.response import Response


def response(payload=None, status=200):
    return Response(status, json.dumps(payload) if payload is not None else '', {})


class TwilioTestCommon(TransactionCase):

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
