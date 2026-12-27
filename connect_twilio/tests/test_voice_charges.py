"""Verify independent leg pricing against the real Python SDK with a local transport."""

from collections import Counter
from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

from odoo import fields
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import new_test_user, tagged

from ..models.twilio_api import TwilioTransport
from ..models.voice_charges import ATTEMPTS, BATCH
from .common import TwilioTestCommon, fixture_number, response


def key(prefix='CA'):
    return prefix + uuid4().hex


@tagged('at_install', '-post_install')
class TestVoiceCharges(TwilioTestCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.settings = cls.env['connect.settings'].sudo()
        cls.account = key('AC')
        cls.settings.set_param('account_sid', cls.account)
        cls.settings.set_param('auth_token', 'fixture')
        cls.settings.set_param('fetch_call_prices', True)
        cls.calls = cls.env['connect.call']
        cls.channels = cls.env['connect.channel']
        cls.agent = new_test_user(cls.env, login='tw_charge', groups='base.group_user,connect.group_user')

    def setUp(self):
        super().setUp()
        self.rows = {}
        self.reads = []
        self.api = self.startPatcher(patch.object(TwilioTransport, 'request', side_effect=self._transport))

    def _transport(self, method, url, **kwargs):
        self.assertEqual(method, 'GET')
        sid = url.split('/')[-1].removesuffix('.json')
        self.assertTrue(url.endswith('/Accounts/%s/Calls/%s.json' % (self.account, sid)))
        self.reads.append(sid)
        return response(self.rows[sid])

    def _leg(self, price='-0.00750', currency='USD', parent=None, status='completed', **extra):
        sid = key()
        call = parent.call if parent else self.calls.create({
            'caller': fixture_number(91), 'called': fixture_number(92),
            'status': status, 'caller_user': self.agent.id})
        self.rows[sid] = {'sid': sid, 'account_sid': self.account, 'price': price, 'price_unit': currency,
                          'status': status, 'parent_call_sid': parent.sid if parent else None}
        values = {'sid': sid, 'twilio_account_sid': self.account, 'status': status, 'call': call.id}
        if parent:
            values.update(parent_channel=parent.id, parent_sid=parent.sid)
        values.update(extra)
        return self.channels.create(values)

    def test_terminal_callback_order_and_duplicate(self):
        root, child = key(), key()
        for sid, parent, amount in [(root, None, '-0.00750'), (child, root, '-0.00325')]:
            self.rows[sid] = dict(account_sid=self.account, sid=sid, parent_call_sid=parent,
                                  price=amount, price_unit='EUR', status='completed')

        def event(sid, parent=None):
            self.calls.on_call_status({
                'AccountSid': self.account, 'CallSid': sid, 'ParentCallSid': parent,
                'Caller': fixture_number(91), 'Called': fixture_number(92), 'To': fixture_number(92),
                'Direction': 'outbound-dial' if parent else 'inbound', 'CallStatus': 'completed', 'CallDuration': '30'})

        event(child, root)
        event(root)
        event(child, root)
        call = self.channels.search([('sid', '=', root)]).call
        self.assertEqual(len(call.channels), 2)
        self.assertEqual(call.call_sid, root)
        self.assertFalse(call.is_price_fetched)
        self.api.assert_not_called()
        self.calls.fetch_call_prices_batch()
        self.assertCountEqual(self.reads, [root, child])
        self.assertEqual(call.twilio_price_state, 'priced')
        self.assertEqual(call.twilio_connectivity_cost, '0.01075 EUR')
        self.assertEqual(call.price, 0.011)
        self.assertEqual((call.price_unit, call.price_currency), ('EUR', 'EUR'))
        event(root)
        self.calls.fetch_call_prices_batch()
        self.assertTrue(call.is_price_fetched)
        self.assertEqual(len(self.reads), 2)

    def test_missing_price_and_late_leg(self):
        root = self._leg()
        call = root.call
        self.calls.fetch_call_prices_batch()
        self.assertEqual(call.twilio_connectivity_cost, '0.00750 USD')
        child = self._leg(None, parent=root)
        self.assertFalse(call.is_price_fetched)
        self.assertFalse(call.twilio_connectivity_cost)
        self.calls.fetch_call_prices_batch()
        self.assertEqual(child.twilio_charge_state, 'pending')
        self.assertEqual(child.twilio_charge_due, child.twilio_charge_checked + timedelta(minutes=5))
        self.rows[child.sid]['price'] = '-0.00250'
        self.calls.fetch_call_prices_batch()
        self.assertEqual(self.reads, [root.sid, child.sid])
        child.twilio_charge_due = fields.Datetime.now()
        self.calls.fetch_call_prices_batch()
        self.assertEqual(self.reads, [root.sid, child.sid, child.sid])
        self.assertEqual(call.twilio_connectivity_cost, '0.01000 USD')
        self.assertEqual(call.call_sid, root.sid)

    def test_unconnected_and_zero_are_distinct(self):
        free = self._leg(None, None, status='no-answer')
        zero = self._leg('0.00000', 'JPY')
        waiting = self._leg(None, 'USD')
        self.calls.fetch_call_prices_batch()
        self.assertEqual(free.call.twilio_price_state, 'free')
        self.assertFalse(free.call.price_unit)
        self.assertTrue(free.call.is_price_fetched)
        self.assertEqual(zero.call.twilio_connectivity_cost, '0.00000 JPY')
        self.assertFalse(waiting.call.is_price_fetched)
        self.assertFalse(waiting.call.twilio_connectivity_cost)

    def test_queue_loser_can_still_be_billed(self):
        root = self._leg()
        queue = self.env['connect.twilio.queue'].create({'name': key('Queue')})
        entry = self.env['connect.twilio.queue.entry'].create({'queue_id': queue.id, 'caller_sid': root.sid})
        loser = self._leg('-0.01250', parent=root, status='canceled', twilio_queue_entry_id=entry.id)
        self.rows[loser.sid].update(parent_call_sid=None, status='completed')
        self._leg(None, None, parent=root, status='busy')
        self.calls.fetch_call_prices_batch()
        self.assertEqual(root.call.twilio_connectivity_cost, '0.02000 USD')
        self.assertEqual(loser.status, 'canceled')
        self.assertEqual(loser.twilio_charge_amount, '-0.01250')

    def test_currency_mismatch_no_total(self):
        root = self._leg()
        self._leg('-0.001', 'EUR', root)
        self.calls.fetch_call_prices_batch()
        self.assertEqual(root.call.twilio_price_state, 'mixed')
        self.assertFalse(root.call.twilio_connectivity_cost)
        self.assertFalse(root.call.is_price_fetched)
        self.assertFalse(root.call.price_unit)

    def test_invalid_snapshots_stop_and_explicit_recheck(self):
        legs = self.channels
        for changes in [{'sid': key()}, {'account_sid': key('AC')}, {'parent_call_sid': key()},
                        {'price': 'NaN'}, {'price': '9e6'}, {'price_unit': None}, {'status': 'bad'},
                        {'status': 'in-progress'}, {'price_unit': 'bad unit'}, {'status': 'busy'}]:
            leg = self._leg()
            legs |= leg
            self.rows[leg.sid].update(changes)
        legs.write({'twilio_charge_attempts': ATTEMPTS - 1})
        self.calls.fetch_call_prices_batch()
        self.assertEqual(set(legs.mapped('twilio_charge_state')), {'unavailable'})
        self.assertEqual(set(legs.call.mapped('twilio_price_state')), {'unavailable'})
        self.assertFalse(any(legs.call.mapped('is_price_fetched')))
        self.assertFalse(any(legs.mapped('twilio_charge_due')))
        self.rows[legs[0].sid]['sid'] = legs[0].sid
        legs[0].call.action_twilio_retry_prices()
        self.assertEqual(len(self.reads), len(legs))
        self.calls.fetch_call_prices_batch()
        self.assertEqual(len(self.reads), len(legs) + 1)
        self.assertEqual(legs[0].call.twilio_connectivity_cost, '0.00750 USD')

    def test_disabled_switched_unverified_and_deleted(self):
        foreign = self._leg(twilio_account_sid=key('AC'))
        unsigned = self._leg(twilio_account_sid=False)
        self.settings.set_param('fetch_call_prices', False)
        disabled = self._leg()
        self.calls.fetch_call_prices_batch()
        self.settings.set_param('fetch_call_prices', True)
        for leg in (foreign, unsigned, disabled):
            self.assertFalse(leg.twilio_charge_state)
            self.assertFalse(leg.call.twilio_price_state)
        deleted = self._leg()
        deleted.twilio_log_deleted_at = fields.Datetime.now()
        self.assertEqual(deleted.call.twilio_price_state, 'unavailable')
        self.calls.fetch_call_prices_batch()
        pending = self._leg()
        self.settings.set_param('account_sid', key('AC'))
        self.calls.fetch_call_prices_batch()
        self.assertEqual(pending.twilio_charge_state, 'pending')
        self.api.assert_not_called()

    def test_legacy_prices_and_untrusted_sid(self):
        self.settings.set_param('fetch_call_prices', False)
        legacy, pending, unrelated = self._leg(), self._leg(), self._leg()
        legacy.call.write({'is_price_fetched': True, 'price': 0.19, 'price_unit': 'EUR', 'call_sid': legacy.sid})
        pending.call.call_sid = pending.sid
        unrelated.call.call_sid = key()
        self.settings.set_param('fetch_call_prices', True)
        self.calls.fetch_call_prices_batch()
        self.assertEqual(self.reads, [pending.sid])
        self.assertEqual(unrelated.call.twilio_price_state, 'unavailable')
        self.assertEqual(legacy.call.price, 0.19)
        self.assertFalse(legacy.call.twilio_price_state)
        self.assertEqual(pending.call.twilio_connectivity_cost, '0.00750 USD')

    def test_batch_is_bounded_and_progresses(self):
        legs = [self._leg() for _ in range(BATCH + 2)]
        self.calls.fetch_call_prices_batch()
        self.assertEqual(len(self.reads), BATCH)
        self.calls.fetch_call_prices_batch()
        self.assertEqual(Counter(self.reads), Counter(ch.sid for ch in legs))

    def test_admin_only_details_and_managed_amount(self):
        root = self._leg()
        user_call = root.call.with_user(self.agent)
        with self.assertRaises(AccessError):
            user_call.fetch_call_prices_batch()
        with self.assertRaises(AccessError):
            user_call.action_twilio_retry_prices()
        with self.assertRaises(AccessError):
            user_call.write({'price': 1})
        with self.assertRaises(AccessError):
            user_call.with_context(default_call_sid=root.sid).create({})
        with self.assertRaises(AccessError):
            root.with_user(self.agent).read(['twilio_charge_amount'])
        with self.assertRaises(ValidationError):
            root.sid = key()
        self.calls.fetch_call_prices_batch()
        self.assertEqual(user_call.twilio_connectivity_cost, '0.00750 USD')
        self.assertEqual(len(self.reads), 1)
