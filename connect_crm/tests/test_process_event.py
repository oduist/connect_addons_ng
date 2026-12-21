from unittest.mock import patch

from psycopg2.errors import SerializationFailure

from odoo.exceptions import AccessError
from odoo.tests import tagged

from .common import ConnectCrmTestCommon


@tagged('post_install', '-at_install', 'connect_crm_process_event')
class TestProcessCallEvent(ConnectCrmTestCommon):
    def test_conflicting_call_updates_reach_odoo_retry(self):
        call = self._create_call()
        channel = self.env['connect.channel'].create({
            'sid': 'journal-conflict', 'call': call.id, 'caller': call.caller, 'called': call.called,
            'technical_direction': 'inbound', 'status': 'completed',
        })
        with self.mock_license_check():
            with patch.object(type(self.Source), 'search', side_effect=SerializationFailure):
                with self.assertRaises(SerializationFailure):
                    call._match_call_records()
            with patch.object(type(self.Call), '_auto_create_lead', side_effect=SerializationFailure):
                with self.assertRaises(SerializationFailure):
                    self.Call.register_call(channel, {})

    def test_incoming_assigns_source_and_lead(self):
        source = self.Source.create({
            'name': 'CampaignA', 'phone': '+380440000099',
        })
        lead = self._create_lead(
            name='Caller with lead', phone='+380671313131')
        channel = self.env['connect.channel'].create({
            'sid': 'journal-only', 'caller': '+380671313131', 'called': source.phone,
            'technical_direction': 'inbound', 'status': 'completed',
        })
        with self.mock_license_check(), patch.object(type(self.Call), 'register_call_post_message') as post:
            self.Call.process_call_event(channel)
        self.assertEqual(channel.call.source, source)
        self.assertEqual(channel.call.lead, lead)
        self.assertIn(lead, [args[0] for args, _ in post.call_args_list])

    def test_license_off_does_not_auto_link(self):
        self._create_lead(name='Has lead', phone='+380671414141')
        call = self._create_call(caller='+380671414141', status='completed')
        with self.mock_license_check(result=False):
            call._match_call_records()
        self.assertFalse(call.lead)

    def test_salesperson_cannot_redirect_another_users_call(self):
        call = self._create_call()
        with self.mock_license_check(), self.assertRaises(AccessError):
            self.Lead.with_user(self.salesperson).with_context(connect_call_id=call.id).create({
                'name': 'Unrelated lead',
            })
