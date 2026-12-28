from unittest.mock import patch

from psycopg2.errors import SerializationFailure

from odoo.exceptions import AccessError
from odoo.tests import tagged
from odoo.tools import mute_logger

from .common import ConnectCrmTestCommon


@tagged('post_install', '-at_install', 'connect_crm_process_event')
class TestProcessCallEvent(ConnectCrmTestCommon):
    def test_conflicting_call_updates_reach_odoo_retry(self):
        call = self._create_call()
        channel = self.env['connect.channel'].create({
            'sid': 'journal-conflict', 'call': call.id, 'caller': call.caller, 'called': call.called,
            'technical_direction': 'inbound', 'status': 'completed',
        })
        with patch.object(type(self.Source), 'search', side_effect=SerializationFailure):
            with self.assertRaises(SerializationFailure):
                call._match_call_records()
        with patch.object(type(self.Call), '_auto_create_lead', side_effect=SerializationFailure):
            with self.assertRaises(SerializationFailure):
                self.Call.register_call(channel, {})

    def test_failed_match_query_keeps_the_transaction(self):
        call = self._create_call()

        def broken(*args, **kwargs):
            self.env.cr.execute('SELECT 1 FROM connect_crm_missing_table')

        with patch.object(type(self.Lead), 'get_lead_by_number', autospec=True, side_effect=broken) as lookup, \
                mute_logger('odoo.sql_db', 'odoo.addons.connect_crm.models.call'):
            call._match_call_records()
        lookup.assert_called_once()
        self.assertTrue(call.exists())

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
        with patch.object(type(self.Call), 'register_call_post_message') as post:
            self.Call.process_call_event(channel)
        self.assertEqual(channel.call.source, source)
        self.assertEqual(channel.call.lead, lead)
        self.assertIn(lead, [args[0] for args, _ in post.call_args_list])


    def test_salesperson_cannot_redirect_another_users_call(self):
        call = self._create_call()
        with self.assertRaises(AccessError):
            self.Lead.with_user(self.salesperson).with_context(connect_call_id=call.id).create({
                'name': 'Unrelated lead',
            })
