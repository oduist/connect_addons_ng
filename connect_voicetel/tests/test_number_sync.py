from types import SimpleNamespace
from unittest.mock import patch

from odoo.tests import tagged

from .common import VoiceTelTestCommon


@tagged('at_install', '-post_install')
class TestNumberSync(VoiceTelTestCommon):

    def setUp(self):
        super().setUp()
        settings = self.env['connect.settings']
        patcher = patch.object(type(settings), 'get_voicetel_client')
        self.client = patcher.start().return_value
        self.addCleanup(patcher.stop)
        settings.set_param('voicetel_auto_sync', True)
        self.numbers = self.env['connect.voicetel.number']
        self.ids_model = self.env['connect.voicetel.outgoing_callerid']
        self.owned = [SimpleNamespace(
            sid='PNsync%d' % i, phone_number='+1555000710%d' % i,
            friendly_name='Line %d' % i) for i in range(2)]
        self.verified = [SimpleNamespace(
            sid='OCsync', phone_number='+15550007200', friendly_name='External')]
        self.client.incoming_phone_numbers.iter.side_effect = lambda: iter(self.owned)
        self.client.outgoing_caller_ids.iter.side_effect = lambda: iter(self.verified)

    def test_sync_sets_post_on_all_number_webhooks(self):
        self.numbers.sync()
        updates = self.client.incoming_phone_numbers.update.call_args_list
        self.assertEqual(len(updates), 2)
        for update in updates:
            for method in ('voice_method', 'voice_fallback_method', 'sms_method',
                           'sms_fallback_method', 'status_callback_method'):
                self.assertEqual(update.kwargs[method], 'POST')

    def test_repeat_sync_preserves_routing(self):
        self.numbers.sync()
        lines = self.numbers.search([('sid', 'in', ['PNsync0', 'PNsync1'])])
        self.assertEqual(len(lines), 2)
        lines[0].write({'destination': 'user', 'is_ignored': True})
        self.numbers.sync()
        self.assertEqual(lines.exists(), lines)
        self.assertEqual(lines[0].destination, 'user')
        self.assertTrue(lines[0].is_ignored)
        self.owned.pop()
        self.numbers.sync()
        self.assertEqual(lines.exists(), lines[0])

    def test_caller_id_cleanup_is_local(self):
        pending = self.ids_model.create({
            'number': '+15550007300', 'friendly_name': 'Pending'})
        self.ids_model.sync()
        ids = self.ids_model.search([('sid', 'in', ['PNsync0', 'PNsync1', 'OCsync'])])
        self.assertEqual(len(ids), 3)
        self.ids_model.sync()
        self.assertEqual(ids.exists(), ids)
        self.owned.pop()
        self.verified.clear()
        self.ids_model.sync()
        self.assertEqual(ids.exists().mapped('sid'), ['PNsync0'])
        self.assertTrue(pending.exists())
        self.client.outgoing_caller_ids.delete.assert_not_called()

    def test_incomplete_page_does_not_update_webhooks(self):
        def interrupted():
            yield self.owned[0]
            raise TimeoutError('Next page unavailable')

        self.client.incoming_phone_numbers.iter.side_effect = interrupted
        with self.assertRaises(TimeoutError):
            self.numbers.sync()
        self.client.incoming_phone_numbers.update.assert_not_called()
        self.assertFalse(self.numbers.search([('sid', '=', 'PNsync0')]))

    def test_owned_number_also_listed_as_verified(self):
        self.verified[0].phone_number = self.owned[0].phone_number
        self.ids_model.sync()
        caller = self.ids_model.search([('number', '=', self.owned[0].phone_number)])
        self.assertEqual(caller.sid, self.owned[0].sid)
        self.ids_model.sync()
        self.assertTrue(caller.exists())
        self.assertEqual(caller.callerid_type, 'number')
        self.assertEqual(caller.sid, self.owned[0].sid)
        self.client.outgoing_caller_ids.delete.assert_not_called()
