from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

from odoo import fields
from odoo.exceptions import AccessError, UserError
from odoo.tests import new_test_user, tagged

from ..models.charges import CONTROL, PARTICIPANT, SIP, WEBRTC, summarize
from .common import TelnyxTestCommon


@tagged('post_install', '-at_install')
class TestTelnyxCharges(TelnyxTestCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.settings = cls.env['connect.settings'].sudo()
        cls.settings.set_param('telnyx_fetch_call_prices', True)
        cls.admin = new_test_user(cls.env, login='cost_manager', groups='base.group_user,connect.group_admin')
        cls.employee = new_test_user(cls.env, login='cost_agent', groups='base.group_user,connect.group_user')
        cls.call = cls.env['connect.call'].create({'direction': 'incoming', 'status': 'completed',
            'answered_user': cls.employee.id, 'telnyx_logged': True, 'telnyx_call_sid': 'v3:root'})
        cls.root = cls.env['connect.channel'].create({'call': cls.call.id, 'sid': 'v3:root',
            'status': 'completed', 'duration': 30, 'called_user': cls.employee.id})
        cls.child = cls.env['connect.channel'].create({'call': cls.call.id, 'sid': 'v3:dial',
            'parent_channel': cls.root.id, 'status': 'no-answer', 'duration': 0})

    def setUp(self):
        super().setUp()
        self.requests = []
        self.rows = []
        self.make_fee('root', '0.0040', '1E-3')
        self.make_fee('dial', '0', '0')
        mock = patch.object(type(self.settings), '_telnyx_api_request', side_effect=self.carrier)
        mock.start()
        self.addCleanup(mock.stop)

    def make_fee(self, key, transport, voice):
        base = {'id': 'detail-' + key, 'currency': 'USD', 'fs_channel_id': 'fs-' + key,
                'telnyx_session_id': 'session-' + key, 'billed_sec': 30, 'call_sec': 26}
        self.rows += [
            dict(base, record_type=SIP, cost=transport, is_callcontrol=True,
                 call_control_id='v3:' + key, is_webrtc=False, caller_name='never-store'),
            dict(base, record_type=CONTROL, cost=voice, telnyx_leg_id='leg-' + key)]

    def carrier(self, method, path, params=None, **kw):
        self.assertEqual((method, path), ('GET', 'detail_records'))
        self.requests.append(params)
        filters = {k[7:-1]: value for k, value in params.items() if k.startswith('filter[')}
        self.assertEqual(len(filters), 2)
        rows = [r for r in self.rows if all(r.get(k) == v for k, v in filters.items())]
        return {'data': rows, 'meta': {'total_pages': int(bool(rows)), 'total_results': len(rows)}}

    def refresh(self):
        self.call.with_user(self.admin).action_refresh_voice_charges()

    def browser(self, sip, fee):
        sip['is_webrtc'] = True
        self.rows.append({**{k: sip[k] for k in ('id', 'fs_channel_id', 'telnyx_session_id', 'currency')},
                          'record_type': WEBRTC, 'cost': fee})
        return self.rows[-1]

    def invitation(self, transferred=True):
        self.call.routing_company_id = self.env.company
        binding = patch.object(type(self.call), '_keypad_account', return_value='bound')
        binding.start()
        self.addCleanup(binding.stop)
        ref = {'root': self.root.sid, 'peer': 'v3:invite', 'company': self.env.company.id, 'account': 'bound'}
        self.call._store_voice_state(telnyx_keypad_state='ended' if transferred else 'declined',
                                     telnyx_keypad_charge_ref=dict(ref, conference=transferred))
        self.make_fee('invite', '0', '0.0006')
        self.rows[-2].update(direction='outbound', billed_sec=18)
        browser = dict(self.rows[-2], id='browser', fs_channel_id='browser-channel', cost='0.0006',
                       direction='inbound', call_control_id=None, is_callcontrol=False)
        self.rows.append(browser)
        self.browser(browser, '0.0006')
        if transferred:
            self.rows.extend({'record_type': PARTICIPANT, 'uuid': 'party-' + k, 'conference_id': 'conf-19',
                              'call_leg_id': 'leg-' + k, 'cost': '0.002', 'currency': 'USD',
                              'call_session_id': 'session-' + k, 'is_telnyx_billable': True}
                             for k in ('invite', 'moved'))
        return browser

    def test_same_id_media_is_billable_and_requires_exact_session(self):
        media = self.browser(self.rows[0], '0.001')
        self.refresh()
        self.assertEqual(self.call.telnyx_charge_summary, '0.006 USD')
        self.assertEqual(self.root.telnyx_fee_browser, '0.001 USD')
        self.assertEqual(self.root.telnyx_fee_control, '0.001 USD')
        self.assertEqual(len(self.root.telnyx_fee_items), 3)
        media['telnyx_session_id'] = 'another'
        self.refresh()
        self.assertEqual(self.call.telnyx_charge_state, 'partial')
        self.assertFalse(self.call.telnyx_is_price_fetched)
        media['telnyx_session_id'] = 'session-root'
        media['id'] = 'another'
        self.refresh()
        self.assertEqual(self.call.telnyx_charge_state, 'partial')

    def test_invitation_costs_keep_duration_and_include_both_conference_parties(self):
        self.invitation()
        self.browser(self.rows[0], '0.001')
        for _ in range(2):
            self.refresh()
            self.assertEqual(self.call.telnyx_charge_state, 'complete')
            self.assertEqual(self.call.telnyx_charge_summary, '0.0118 USD')
            self.assertEqual(self.root.telnyx_fee_billed, '30')
            self.assertEqual(self.root.telnyx_fee_transport, '0.0046 USD')
            self.assertEqual(self.root.telnyx_fee_control, '0.0016 USD')
            self.assertEqual(self.root.telnyx_fee_browser, '0.0016 USD')
            self.assertEqual(self.root.telnyx_fee_conference, '0.004 USD')
            self.assertNotIn('v3:invite', str(self.root.telnyx_fee_items))
        self.rows.pop(-2)
        self.refresh()
        self.assertEqual(self.call.telnyx_charge_state, 'partial')
        self.assertFalse(self.call.telnyx_is_price_fetched)

    def test_declined_invitation_rejects_extra_transport_or_changed_binding(self):
        browser = self.invitation(transferred=False)
        self.refresh()
        self.assertEqual(self.call.telnyx_charge_summary, '0.0068 USD')
        self.assertFalse(self.root.telnyx_fee_conference)
        self.rows.append(dict(browser, id='conflicting'))
        self.refresh()
        self.assertEqual(self.call.telnyx_charge_state, 'partial')
        self.rows.pop()
        for ref in (False, dict(self.call.telnyx_keypad_charge_ref, account='changed'),
                    dict(self.call.telnyx_keypad_charge_ref, company=-1)):
            self.call._store_voice_state(telnyx_keypad_charge_ref=ref)
            self.requests.clear()
            self.refresh()
            self.assertEqual(self.call.telnyx_charge_state, 'partial')
            self.assertFalse(any('v3:invite' in r.values() for r in self.requests))

    def test_ringing_without_answer_requires_explicit_carrier_evidence_on_both_rows(self):
        self.invitation(transferred=False)
        del self.rows[-2:]
        peer, control = self.rows[-2:]
        for item in (peer, control):
            item.update(attempted=1, connected=0, completed=0, call_sec=0, billed_sec=0, cost='0')
        # A keypad digit proves the private call was answered.
        self.refresh()
        self.assertEqual(self.call.telnyx_charge_state, 'partial')
        for state in ('unanswered', 'canceled', 'busy', 'unavailable'):
            self.call._store_voice_state(telnyx_keypad_state=state)
            self.refresh()
            self.assertEqual(self.call.telnyx_charge_state, 'complete')
            self.assertEqual(self.call.telnyx_charge_summary, '0.005 USD')
            self.assertEqual(len(self.root.telnyx_fee_items), 4)
        for item, field, value in ((peer, 'billed_sec', 6), (control, 'cost', None),
                                   (peer, 'connected', 1), (control, 'attempted', False)):
            original = item[field]
            item[field] = value
            self.refresh()
            self.assertEqual(self.call.telnyx_charge_state, 'partial')
            item[field] = original

    def test_preflight_failure_and_unconfirmed_post_are_different(self):
        self.call._store_voice_state(telnyx_keypad_state='unavailable',
                                     telnyx_keypad_charge_ref={'started': False})
        self.refresh()
        self.assertEqual(self.call.telnyx_charge_state, 'complete')
        self.call._store_voice_state(telnyx_keypad_charge_ref={'root': self.root.sid})
        self.refresh()
        self.assertEqual(self.call.telnyx_charge_state, 'partial')

    def test_exact_costs_and_zero(self):
        self.refresh()
        self.assertEqual(self.call.telnyx_charge_state, 'complete')
        self.assertAlmostEqual(self.call.telnyx_price, 0.005)
        self.assertTrue(self.call.telnyx_is_price_fetched)
        self.assertEqual(self.child.telnyx_fee_transport, '0 USD')
        self.assertEqual(self.root.telnyx_fee_billed, '30')
        self.assertNotIn('never-store', str(self.root.telnyx_fee_items))
        self.assertEqual(len(self.requests), 4)
        self.refresh()
        self.assertEqual(len(self.root.telnyx_fee_items), 2)
        self.assertEqual(summarize(self.call.channels), (True, {'USD': Decimal('0.005')}))

    def test_missing_and_late_detail(self):
        last = self.rows.pop()
        self.refresh()
        self.assertEqual(self.call.telnyx_charge_state, 'partial')
        self.assertTrue(self.child.telnyx_fee_next)
        self.assertFalse(self.call.telnyx_is_price_fetched)
        last['cost'] = '0.00012345'
        self.rows.append(last)
        self.child.telnyx_fee_next = fields.Datetime.now() - timedelta(minutes=1)
        self.call.telnyx_fetch_call_prices_batch()
        self.assertTrue(self.child.telnyx_fee_complete)
        self.assertFalse(self.child.telnyx_fee_next)
        self.assertAlmostEqual(self.call.telnyx_price, 0.00512345, places=10)
        self.assertEqual(self.call.telnyx_call_sid, 'v3:root')

    def test_failed_refresh_keeps_verified_and_legacy_prices(self):
        self.refresh()
        with patch.object(type(self.settings), '_telnyx_api_request', side_effect=UserError('rate limit')):
            self.refresh()
        self.assertEqual(self.call.telnyx_charge_state, 'complete')
        self.assertAlmostEqual(self.call.telnyx_price, 0.005)
        (self.root | self.child).write({'telnyx_fee_items': False, 'telnyx_fee_complete': False})
        self.call.write({'telnyx_is_price_fetched': True, 'telnyx_price': 0.02, 'telnyx_price_unit': 'USD'})
        rows, self.rows = self.rows, []
        self.refresh()
        self.assertEqual(self.call.telnyx_charge_state, 'legacy')
        self.assertAlmostEqual(self.call.telnyx_price, 0.02)
        self.rows = rows
        self.refresh()
        self.assertEqual(self.call.telnyx_charge_state, 'complete')
        self.assertAlmostEqual(self.call.telnyx_price, 0.005)

    def test_currencies_are_not_combined(self):
        self.rows[0]['currency'] = 'PLN'
        self.refresh()
        self.assertEqual(self.call.telnyx_charge_state, 'separate')
        self.assertIn('0.004 PLN', self.call.telnyx_charge_summary)
        self.assertIn('0.001 USD', self.call.telnyx_charge_summary)
        self.assertFalse(self.call.telnyx_price_unit)
        self.assertFalse(self.call.telnyx_is_price_fetched)

    def test_ambiguous_missing_unknown_and_backoff(self):
        self.rows += [dict(self.rows[0])]
        self.rows[2]['currency'] = None
        self.refresh()
        self.assertFalse(self.call.telnyx_charge_summary)
        self.assertEqual(self.call.telnyx_charge_state, 'pending')
        self.assertFalse(self.call.telnyx_is_price_fetched)
        with patch.object(type(self.settings), '_telnyx_api_request', side_effect=UserError('rate limit')) as read:
            self.refresh()
            read.assert_called_once()
        self.assertTrue(self.root.telnyx_fee_next)

    def test_company_and_employee_cost_access(self):
        self.refresh()
        basic = self.call.with_user(self.employee)
        self.assertTrue(basic.read(['duration']))
        for key in ('telnyx_price', 'telnyx_price_unit', 'telnyx_charge_summary', 'telnyx_charge_lines',
                    'telnyx_conference_breakdown', 'telnyx_keypad_charge_ref'):
            with self.assertRaises(AccessError):
                basic.read([key])
        with self.assertRaises(AccessError):
            self.root.with_user(self.employee).read(['telnyx_fee_items'])
        with self.assertRaises(AccessError):
            self.root.with_user(self.employee).read(['telnyx_fee_browser'])
        with self.assertRaises(AccessError):
            basic.action_refresh_voice_charges()
        with self.assertRaises(AccessError):
            basic.telnyx_fetch_call_prices_batch()
        self.call.routing_company_id = self.env['res.company'].create({'name': 'Costs elsewhere'})
        with self.assertRaises(AccessError):
            self.refresh()

    def test_consultation_and_two_participant_conference(self):
        consult = self.env['connect.call'].create({'direction': 'internal', 'status': 'completed',
            'routing_company_id': self.call.company_id.id, 'telnyx_consult_source': self.call.id, 'telnyx_logged': True})
        peer = self.env['connect.channel'].create({'call': consult.id, 'sid': 'v3:peer', 'status': 'completed'})
        self.child.write({'telnyx_consult_peer': peer.id, 'telnyx_conference_sid': 'conf-sid',
                          'telnyx_forward_status': 'answered'})
        self.make_fee('peer', '0.0', '0.0006')
        self.rows += [{'record_type': PARTICIPANT, 'uuid': 'party-' + k, 'conference_id': 'conf-19',
                       'call_leg_id': 'leg-' + k, 'cost': '0.002', 'currency': 'USD', 'is_telnyx_billable': True}
                      for k in ('peer', 'moved')]
        self.refresh()
        self.assertEqual(len(self.call.telnyx_charge_lines), 3)
        self.assertAlmostEqual(self.call.telnyx_price, 0.0096)
        self.assertEqual(peer.telnyx_fee_conference, '0.004 USD')
        self.assertTrue(consult.telnyx_is_price_fetched)
        # The first deployment only kept the forward pointer and join stage.
        self.call.telnyx_consultation_id = consult
        consult.telnyx_consult_source = False
        self.child.write({'telnyx_conference_sid': False, 'telnyx_consult_stage': 'ended'})
        self.refresh()
        self.assertEqual(len(self.call.telnyx_charge_lines), 3)
        self.assertEqual(self.call.telnyx_charge_summary, '0.0096 USD')
        self.rows.pop()
        self.refresh()
        self.assertEqual(self.call.telnyx_charge_state, 'partial')
        self.assertFalse(self.call.telnyx_is_price_fetched)

    def hosted(self, count=2):
        consultation = self.env['connect.call'].create({
            'direction': 'internal', 'status': 'completed', 'routing_company_id': self.call.company_id.id,
            'telnyx_consult_source': self.call.id, 'telnyx_logged': True})
        host = self.env['connect.channel'].create({
            'call': consultation.id, 'sid': 'v3:host', 'status': 'completed'})
        guests = [{'sid': 'v3:guest-%s' % i, 'suffix': '7912', 'key': 'private-%s' % i} for i in range(count)]
        self.child.write({'telnyx_hosted': True, 'telnyx_consult_parent': host.id,
                          'telnyx_consult_peer': host.id, 'telnyx_conference_sid': 'room-sid',
                          'telnyx_forward_status': 'answered', 'telnyx_consult_stage': 'ended',
                          'telnyx_guests': guests})
        self.make_fee('host', '0', '0.0006')
        for i in range(count):
            self.make_fee('guest-%s' % i, '0.003', '0.0005')
        # A returning caller can have two entirely new identifiers.
        for key in ['moved', 'host'] + ['guest-%s' % i for i in reversed(range(count))]:
            self.rows.append({'record_type': PARTICIPANT, 'conference_id': 'cdr-room',
                              'uuid': 'party-' + key, 'call_leg_id': 'leg-' + key,
                              'call_session_id': 'session-' + key, 'call_sec': 15, 'billed_sec': 60,
                              'cost': '0.002', 'currency': 'USD', 'is_telnyx_billable': True,
                              'originating_number': 'never-store'})
        return host

    def test_hosted_room_charges_and_seconds_per_seat_without_extra_calls(self):
        host = self.hosted()
        self.rows[-1]['id'] = self.rows[-1].pop('uuid')
        self.refresh()
        self.assertEqual(len(self.call.telnyx_charge_lines), 3)
        self.assertEqual(self.call.telnyx_charge_state, 'complete')
        self.assertEqual(self.call.telnyx_charge_summary, '0.0206 USD')
        self.assertEqual(host.telnyx_fee_conference, '0.008 USD')
        self.assertEqual(host.telnyx_fee_transport, '0 USD')
        self.assertEqual(host.telnyx_fee_control, '0.0006 USD')
        self.assertEqual(host.telnyx_fee_billed, '30')
        table = self.call.with_user(self.admin).telnyx_conference_breakdown
        self.assertEqual(table.count('Guest '), 2)
        self.assertEqual(table.count('scope="row"'), 4)
        self.assertEqual(table.count('position-sticky'), 5)
        self.assertEqual(table.count('>15<'), 4)
        self.assertEqual(table.count('>60<'), 4)
        for text in ('never-store', 'private-', '7912', 'v3:guest-', 'session-'):
            self.assertNotIn(text, str(host.telnyx_fee_items) + table)
        self.refresh()
        self.assertEqual(self.call.telnyx_charge_summary, '0.0206 USD')
        self.assertEqual(len(host.telnyx_fee_items), 10)

    def _check_conflicting_host_response(self, *, change=None, **errors):
        host = self.hosted()

        def conflicting(method, path, params=None, **kw):
            result = self.carrier(method, path, params, **kw)
            if params.get('filter[call_leg_id]') == 'leg-host':
                result['data'] = [dict(row, **(change or {})) for row in result['data']]
                result.update(errors)
            return result

        with patch.object(type(self.settings), '_telnyx_api_request', side_effect=conflicting):
            self.refresh()
        self.assertFalse(self.call.telnyx_is_price_fetched)
        self.assertEqual(self.call.telnyx_charge_state, 'partial')
        self.assertFalse(host.telnyx_fee_complete)
        self.assertTrue(host.telnyx_fee_next)
        self.refresh()
        self.assertEqual(self.call.telnyx_charge_state, 'complete')
        self.assertEqual(self.call.telnyx_charge_summary, '0.0206 USD')

    def test_hosted_cost_waits_for_leg_and_conference_amounts_to_agree(self):
        self._check_conflicting_host_response(change={'cost': '0.009'})

    def test_hosted_cost_waits_for_agreeing_durations(self):
        self._check_conflicting_host_response(change={'call_sec': 80, 'billed_sec': 120})

    def test_hosted_cost_checks_the_leg_query_session_before_finalizing(self):
        self._check_conflicting_host_response(change={'call_session_id': 'another-session'})

    def test_hosted_cost_stays_partial_on_detail_errors(self):
        self._check_conflicting_host_response(errors=['incomplete'])

    def test_hosted_incomplete_guest_does_not_relabel_the_caller(self):
        host = self.hosted()
        late = self.rows.pop()
        self.refresh()
        self.assertEqual(self.call.telnyx_charge_state, 'partial')
        self.assertFalse(self.call.telnyx_is_price_fetched)
        self.assertTrue(host.telnyx_fee_next)
        self.assertEqual(host.telnyx_fee_conference, '0.002 USD')
        self.assertNotIn('party-moved', str(host.telnyx_fee_items))
        self.rows.append(late)
        self.refresh()
        self.assertTrue(host.telnyx_fee_complete)
        self.assertTrue(self.call.telnyx_is_price_fetched)
        self.rows.append(dict(late, uuid='extra', call_leg_id='extra', cost='1000'))
        self.refresh()
        self.assertEqual(self.call.telnyx_charge_state, 'partial')
        self.assertNotIn('1000', self.call.telnyx_charge_summary)
        self.assertFalse(self.call.telnyx_is_price_fetched)

    def test_hosted_rejects_unconfirmed_duplicate_and_conflicting_links(self):
        host = self.hosted()
        first, second = self.child.telnyx_guests
        for sid in (None, 'v3:host', first['sid'], 'v3:root', 'unknown'):
            self.child.telnyx_guests = [first, dict(second, sid=sid)]
            self.refresh()
            self.assertFalse(host.telnyx_fee_complete)
            self.assertFalse(self.call.telnyx_is_price_fetched)
        self.child.telnyx_guests = [first, second]
        self.rows[-1]['call_session_id'] = 'other'
        self.refresh()
        self.assertFalse(host.telnyx_fee_complete)
        self.rows[-1]['call_session_id'] = 'session-guest-0'
        self.rows[-1]['uuid'] = self.rows[-2]['uuid']
        self.refresh()
        self.assertFalse(host.telnyx_fee_complete)

    def test_hosted_room_four_guests_exempt_and_separate_currencies(self):
        host = self.hosted(count=4)
        self.rows[-1].update(is_telnyx_billable=False, cost=None, currency=None)
        self.rows[-2]['currency'] = 'EUR'
        self.refresh()
        self.assertTrue(host.telnyx_fee_complete)
        self.assertEqual(self.call.telnyx_charge_state, 'separate')
        self.assertFalse(self.call.telnyx_is_price_fetched)
        self.assertEqual(self.call.telnyx_charge_summary, '0.002 EUR + 0.0276 USD')
        self.assertIn('Exempt', self.call.telnyx_conference_breakdown)
        self.assertIn('Guest 4', self.call.telnyx_conference_breakdown)

    def test_child_arrives_first_and_stale_events_do_not_reopen(self):
        parent = {'CallSid': 'v3:parent-late', 'CallStatus': 'ringing', 'Direction': 'inbound',
                  'From': '+12025550012', 'To': '+12025550014'}
        data = dict(parent, CallSid='v3:child-first', ParentCallSid=parent['CallSid'],
                    CallStatus='completed', CallDuration='6', Direction='outbound-dial')
        calls = self.env['connect.call']
        with patch.object(type(calls), 'register_call'):
            self.assertFalse(calls._on_telnyx_call_status(data))
            root_id = calls._on_telnyx_call_status(parent)
            calls._on_telnyx_call_status(dict(parent, CallStatus='completed', CallDuration='7'))
            calls._on_telnyx_call_status(dict(data, CallStatus='ringing', CallDuration='0'))
            calls._on_telnyx_call_status(data)
        root = calls.browse(root_id)
        self.assertEqual(root.telnyx_call_sid, parent['CallSid'])
        self.assertEqual(len(root.channels), 2)
        child = root.channels.filtered('parent_channel')
        self.assertEqual((child.status, child.duration), ('completed', 6))
        self.assertEqual(root.duration, 7)
        self.assertTrue(child.telnyx_fee_next)
        self.assertEqual([r['status'] for r in child.telnyx_events], ['completed', 'ringing'])
        self.assertEqual(root.status, 'completed')
