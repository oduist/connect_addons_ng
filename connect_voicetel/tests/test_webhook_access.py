# -*- coding: utf-8 -*-
"""Webhook adapters are not RPC entry points.

They run in sudo on parameters the caller supplies, and call_kw checks no
ACL for a public model method: left public, any logged-in user could forge
calls, messages and recordings, or have the server fetch a URL of their
choice. The signature check lives in the controllers, so the adapters and
the dialplan renderers are reachable from Python only.
"""
from odoo.tests import TransactionCase, tagged

PRIVATE_METHODS = {
    'connect.call': (
        'on_voicetel_call_action', 'on_voicetel_call_status',
        'on_voicetel_vm_recording_status'),
    'connect.channel': ('on_voicetel_call_status',),
    'connect.recording': ('on_voicetel_recording_status', 'voicetel_download'),
    'connect.message': ('voicetel_receive', 'voicetel_client_send'),
    'connect.user': ('voicetel_on_call_action', 'voicetel_render'),
    'connect.voicetel.number': ('route_call', 'render'),
    'connect.voicetel.domain': ('route_call', 'originate_external_call'),
    'connect.voicetel.outgoing_callerid': ('update_status',),
    'connect.voicetel.callflow': (
        'gather_action', 'voicetel_on_call_action', 'render'),
    'connect.voicetel.voiceml': ('render', 'render_voiceml', 'render_python'),
    'connect.voicetel.exten': ('render',),
}


@tagged('at_install', '-post_install')
class TestWebhookAccess(TransactionCase):

    def test_adapters_and_renderers_are_private(self):
        for model, methods in PRIVATE_METHODS.items():
            for method in methods:
                with self.subTest(model=model, method=method):
                    self.assertTrue(
                        getattr(getattr(self.env[model], method),
                                '_api_private', False),
                        '{}.{} must not be callable over RPC'.format(
                            model, method))
