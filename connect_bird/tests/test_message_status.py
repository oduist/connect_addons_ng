# -*- coding: utf-8 -*-
from unittest.mock import patch

from odoo.tests import tagged
from odoo.tools import mute_logger

from .common import BirdTestCommon, BirdApiMock, patch_bird_request


@tagged('at_install', '-post_install')
class TestBirdMessageStatus(BirdTestCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.number = cls._make_number('+15550001', 'sms')

    def _make_message(self, bird_id='m1', status='sent'):
        return self.env['connect.message'].sudo().create({
            'bird_message_id': bird_id,
            'bird_number': self.number.id,
            'from_number': self.number.number,
            'to_number': '+31612345678',
            'body': 'out',
            'status': status,
        })

    def test_status_from_event_name(self):
        message = self._make_message('m-status')
        self.env['connect.message']._update_bird_status(
            {'sms_id': 'm-status', 'to': '+31612345678',
             'from': '+15550001'},
            'sms.delivered')
        self.assertEqual(message.status, 'delivered')

    def test_failed_event_sets_error(self):
        message = self._make_message('m-fail')
        self.env['connect.message']._update_bird_status({
            'sms_id': 'm-fail',
            'to': '+31612345678',
            'from': '+15550001',
            'error': {'code': 'blocked_by_carrier',
                      'description': 'Carrier rejected'},
        }, 'sms.undelivered')
        self.assertEqual(message.status, 'failed')
        self.assertTrue(message.has_error)
        self.assertEqual(message.error_code, 'blocked_by_carrier')
        self.assertEqual(message.error_message, 'Carrier rejected')

    def test_rejected_with_last_error(self):
        # Message objects carry the failure as last_error (live shape:
        # insufficient_balance on the probe workspace).
        message = self._make_message('m-rej')
        self.env['connect.message']._update_bird_status({
            'sms_id': 'm-rej',
            'to': '+31612345678',
            'from': '+15550001',
            'last_error': {'code': 'insufficient_balance',
                           'description': 'insufficient wallet balance',
                           'carrier_error_code': None},
        }, 'sms.rejected')
        self.assertEqual(message.status, 'failed')
        self.assertTrue(message.has_error)
        self.assertEqual(message.error_code, 'insufficient_balance')
        self.assertEqual(message.error_message,
                         'insufficient wallet balance')

    def test_poll_status_updates_from_message_object(self):
        # No sms.* webhook subscriptions exist on the platform yet: the
        # cron polls GET /v1/sms/messages/{id} (live rejected shape).
        message = self._make_message('sms_poll1')
        wa_message = self._make_message('wam_poll2')
        mock = BirdApiMock({
            ('GET', '/sms/messages/sms_poll1'): {
                'id': 'sms_poll1',
                'status': 'rejected',
                'last_error': {'code': 'insufficient_balance',
                               'description': 'insufficient wallet balance'},
            },
            ('GET', '/whatsapp/messages/wam_poll2'): {
                'id': 'wam_poll2',
                'status': 'delivered',
                'last_error': None,
            },
        })
        with patch_bird_request(mock):
            self.env['connect.message']._cron_poll_bird_status()
        self.assertEqual(message.status, 'failed')
        self.assertTrue(message.has_error)
        self.assertEqual(message.error_code, 'insufficient_balance')
        self.assertEqual(wa_message.status, 'delivered')
        self.assertFalse(wa_message.has_error)
        # Terminal statuses are not polled again.
        with patch_bird_request(mock):
            self.env['connect.message']._cron_poll_bird_status()
        self.assertEqual(len(mock.calls), 2)

    def test_unknown_message_upserted(self):
        # A message sent outside Odoo (or a webhook racing our send
        # commit) creates an outgoing ledger row.
        self.env['connect.message']._update_bird_status({
            'whatsapp_id': 'm-external',
            'from': '+15550001',
            'to': '+31687654321',
        }, 'whatsapp.sent')
        message = self.env['connect.message'].search(
            [('bird_message_id', '=', 'm-external')])
        self.assertEqual(len(message), 1)
        self.assertEqual(message.to_number, '+31687654321')
        self.assertEqual(message.from_number, '+15550001')
        self.assertEqual(message.message_type, 'WhatsApp')
        self.assertEqual(message.status, 'sent')
        self.assertEqual(message.bird_number, self.number)

    def test_receipt_before_registration(self):
        ledger = self.env['connect.message']
        ledger._update_bird_status({
            'sms_id': 'sms_early', 'from': self.number.number,
            'to': '+31612345678',
        }, 'sms.delivered')
        sent = ledger._register_bird_outgoing_message(
            {'id': 'sms_early', 'status': 'accepted'}, self.number, 'sms',
            '+31612345678', 'hello')
        self.assertEqual(sent.status, 'delivered')
        self.assertEqual(sent.sender_user, self.env.user)
        self.assertFalse(sent.bird_status_only)
        self.assertEqual(ledger.search_count([('bird_message_id', '=', 'sms_early')]), 1)

    def test_poll_reconciles_concurrent_receipt(self):
        ledger = self.env['connect.message']
        ledger._update_bird_status({
            'sms_id': 'sms_race', 'from': self.number.number,
            'to': '+31612345678', 'error': {'code': 'blocked'},
        }, 'sms.failed')
        sent = self._make_message('sms_race')
        sent.sender_user = self.env.user
        with patch_bird_request(BirdApiMock()):
            ledger._cron_poll_bird_status()
        self.assertEqual(ledger.search([('bird_message_id', '=', 'sms_race')]), sent)
        self.assertEqual(sent.status, 'failed')
        self.assertEqual(sent.error_code, 'blocked')

    def test_poll_rotates_pending_messages(self):
        self._make_message('sms_pending1')
        self._make_message('sms_pending2')
        mock = BirdApiMock(default={'status': 'sent'})
        with patch_bird_request(mock):
            for _i in range(2):
                self.env['connect.message']._cron_poll_bird_status(limit=1)
        self.assertEqual({c['path'] for c in mock.calls}, {
            '/sms/messages/sms_pending1', '/sms/messages/sms_pending2'})

    def test_status_never_moves_back(self):
        ledger = self.env['connect.message']
        message = self._make_message('sms_order')
        for event, status in (
                ('sms.failed', 'failed'), ('sms.sent', 'failed'),
                ('sms.delivered', 'delivered'), ('sms.failed', 'delivered'),
                ('sms.read', 'read'), ('sms.delivered', 'read')):
            ledger._update_bird_status({'sms_id': 'sms_order'}, event)
            self.assertEqual(message.status, status)
        self.assertFalse(message.has_error)
        self.assertFalse(message.error_message)

    def test_poll_database_error_keeps_other_results(self):
        first = self._make_message('sms_conflict')
        second = self._make_message('sms_updated')
        Message = type(self.env['connect.message'])
        original = Message._apply_bird_message_object

        def apply(records, message, res):
            if message == first:
                records.env.cr.execute('SELECT 1 / 0')
            return original(records, message, res)

        with patch_bird_request(BirdApiMock(default={'status': 'delivered'})), \
                patch.object(Message, '_apply_bird_message_object', autospec=True,
                             side_effect=apply), \
                mute_logger('odoo.sql_db'), \
                self.assertLogs('odoo.addons.connect_bird.models.message', 'ERROR'):
            self.env['connect.message']._cron_poll_bird_status()
        self.assertEqual(first.status, 'sent')
        self.assertEqual(second.status, 'delivered')

    def _patch_commit(self, **kwargs):
        return patch('odoo.addons.connect_bird.models.message.odoo_config',
                     {'test_enable': False}), patch.object(
                         self.env.cr, 'commit', **kwargs)

    def test_poll_commits_after_each_message(self):
        self._make_message('sms_commit1')
        self._make_message('sms_commit2')
        mock = BirdApiMock(default={'status': 'sent'})
        config, commit = self._patch_commit()
        with patch_bird_request(mock), config, commit as committed:
            self.env['connect.message']._cron_poll_bird_status()
        self.assertGreaterEqual(len(mock.calls), 2)
        self.assertEqual(committed.call_count, len(mock.calls))

    def test_poll_skips_message_finished_meanwhile(self):
        messages = self._make_message('wam_first') | self._make_message('wam_second')

        def webhook():
            if any(messages.mapped('bird_last_poll')):
                messages.filtered(lambda rec: not rec.bird_last_poll).status = 'read'

        mock = BirdApiMock(default={'status': 'sent'})
        config, commit = self._patch_commit(side_effect=webhook)
        with patch_bird_request(mock), config, commit:
            self.env['connect.message']._cron_poll_bird_status()
        polled = [call['path'] for call in mock.calls if '/wam_' in call['path']]
        self.assertEqual(len(polled), 1)
        self.assertEqual(sorted(messages.mapped('status')), ['read', 'sent'])

    def test_send_rejected_at_once_shows_the_error(self):
        message = self.env['connect.message']._register_bird_outgoing_message(
            {'id': 'sms_refused', 'status': 'rejected',
             'last_error': {'code': 'insufficient_balance', 'description': 'No balance'}},
            self.number, 'sms', '+31612345678', 'hello')
        self.assertEqual(message.status, 'failed')
        self.assertTrue(message.has_error)
        self.assertEqual(message.error_code, 'insufficient_balance')
        self.assertEqual(message.error_message, 'No balance')

    def test_read_receipt_of_received_message_is_ignored(self):
        ledger = self.env['connect.message']
        data = {
            'whatsapp_id': 'wam_inbound', 'direction': 'inbound',
            'from': {'phone_number': '+31687654321'},
            'to': {'phone_number': self.number.number},
        }
        ledger._update_bird_status(data, 'whatsapp.read')
        self.assertFalse(ledger.search([('bird_message_id', '=', 'wam_inbound')]))
        ledger._receive_bird(dict(data, text={'body': 'Hello'}), 'whatsapp.received')
        message = ledger.search([('bird_message_id', '=', 'wam_inbound')])
        self.assertEqual(message.body, 'Hello')
        self.assertEqual(message.direction, 'incoming')

    def test_poll_failure_without_details(self):
        message = self._make_message('sms_bare')
        with patch_bird_request(BirdApiMock(default={'status': 'expired'})):
            self.env['connect.message']._cron_poll_bird_status()
        self.assertEqual(message.status, 'failed')
        self.assertTrue(message.has_error)
        self.assertEqual(message.error_message, 'expired')

    def test_receipt_does_not_move_sent_message_back(self):
        ledger = self.env['connect.message']
        ledger._update_bird_status(
            {'sms_id': 'sms_merge', 'from': self.number.number,
             'to': '+31612345678'}, 'sms.queued')
        sent = self._make_message('sms_merge')
        sent.sender_user = self.env.user
        ledger._merge_bird_receipts(50)
        self.assertEqual(ledger.search([('bird_message_id', '=', 'sms_merge')]), sent)
        self.assertEqual(sent.status, 'sent')

    def test_other_events_are_not_receipts(self):
        ledger = self.env['connect.message']
        message = self._make_message('wam_reacted', status='delivered')
        ledger._update_bird_status({'whatsapp_id': 'wam_reacted'}, 'whatsapp.reacted')
        self.assertEqual(message.status, 'delivered')
        ledger._update_bird_status({'id': 'sup_1'}, 'whatsapp.suppression.created')
        self.assertFalse(ledger.search([('bird_message_id', '=', 'sup_1')]))

    def test_whatsapp_receipt_published_shape(self):
        ledger = self.env['connect.message']
        ledger._update_bird_status({
            'whatsapp_id': 'wam_receipt', 'direction': 'outbound',
            'from': {'phone_number': self.number.number},
            'to': {'phone_number': '+31687654321'},
            'tags': None, 'metadata': None,
            'error': {'code': 'service_window_expired', 'description': 'Too late'},
        }, 'whatsapp.failed')
        message = ledger.search([('bird_message_id', '=', 'wam_receipt')])
        self.assertEqual(message.from_number, self.number.number)
        self.assertEqual(message.to_number, '+31687654321')
        self.assertEqual(message.error_code, 'service_window_expired')
