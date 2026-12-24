from copy import deepcopy
from unittest.mock import patch

from odoo import fields
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import new_test_user, tagged

from ..models.number_order import INTERNAL
from ..models.reputation import risk_report, review_report, us_line
from .common import TelnyxTestCommon


@tagged('post_install', '-at_install')
class TestTelnyxReputation(TelnyxTestCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.settings = cls.env['connect.settings'].sudo()
        cls.settings.set_param('telnyx_account_sid', 'reputation-account')
        cls.admin = new_test_user(cls.env, login='tnx_risk_admin', groups='base.group_user,connect.group_admin')
        cls.staff = new_test_user(cls.env, login='tnx_risk_user', groups='base.group_user,connect.group_user')
        cls.phone = '+12025550180'
        cls.caller = cls.env['connect.telnyx.outgoing_callerid'].with_user(cls.admin).create({
            'number': cls.phone, 'friendly_name': 'Outbound service'})
        cls.enterprise = '4945ff81-d9f1-44ed-a20d-ecaf7e743a3a'
        cls.ticket = 'b7c1f1c0-7a9d-4f0a-9d3e-2f6a1c4b8e21'

    def setUp(self):
        super().setUp()
        self.requests = []
        self.line = {'phone_number': self.phone, 'enterprise_id': self.enterprise, 'ownership_status': 'verified',
                     'reputation_data': {'spam_risk': 'high', 'spam_category': 'Survey',
                                         'connection_score': 0, 'engagement_score': 54, 'maturity_score': None,
                                         'last_refreshed_at': '2026-03-26T14:00:00+02:00'}}
        self.ticket_data = {'id': self.ticket, 'status': 'in_progress', 'results': None,
                            'contact_email': 'sensitive@example.org', 'call_purpose': 'do not retain',
                            'updated_at': '2026-04-04T00:00:00Z', 'tier1_completed_at': '2026-04-03T00:00:00Z'}
        self.reply = {'data': [self.line], 'meta': {'total_pages': 1, 'total_results': 1, 'page_number': 1}}
        self.api = self.startPatcher(patch.object(type(self.settings), '_telnyx_api_request', side_effect=self.carrier))

    def carrier(self, method, path, **kwargs):
        self.assertEqual(method, 'GET')
        self.requests.append(path)
        if path == 'whoami':
            return {'data': {'organization_id': 'reputation-account'}}
        if path == 'reputation/numbers':
            self.assertEqual(kwargs['params'], {'filter[phone_number][eq]': self.phone,
                                                'page[number]': 1, 'page[size]': 2})
            return self.reply
        self.assertEqual(path, 'enterprises/%s/reputation/remediation/%s' % (self.enterprise, self.ticket))
        return {'data': self.ticket_data}

    def test_admin_only_read_list_and_result(self):
        self.assertEqual(self.caller.reputation_risk, 'unchecked')
        self.api.assert_not_called()
        self.caller.action_read_reputation()
        self.assertEqual(self.requests, ['whoami', 'reputation/numbers'])
        self.assertEqual(self.caller.reputation_risk, 'high')
        self.assertEqual(self.caller.reputation_category, 'Survey')
        self.assertEqual(str(self.caller.reputation_refreshed), '2026-03-26 12:00:00')
        self.assertIn('Connection 0/100', self.caller.reputation_scores)
        self.assertNotIn('Maturity', self.caller.reputation_scores)
        self.assertFalse(self.caller.is_default)
        self.assertEqual(self.caller.friendly_name, 'Outbound service')
        with self.assertRaises(AccessError):
            self.caller.with_user(self.staff).action_read_reputation()
        with self.assertRaises(AccessError):
            self.caller.with_user(self.staff).read(['reputation_risk'])
        with self.assertRaises(AccessError):
            self.caller.with_context(reputation_service=True).write({'reputation_snapshot': '{}'})
        self.assertEqual(len(self.requests), 2)

    def test_pending_batch_and_confirmed_number_are_distinct(self):
        self.caller.reputation_request = self.ticket
        self.caller.action_read_reputation()
        self.assertEqual(self.caller.reputation_stage, 'In progress')
        self.assertTrue(self.caller.reputation_first)
        self.assertFalse(self.caller.reputation_result)
        self.ticket_data.update(status='completed', results={'remediated': ['+12025550189']})
        self.caller.action_read_reputation()
        self.assertFalse(self.caller.reputation_result)
        self.ticket_data['results']['requires_review'] = [self.phone]
        self.caller.action_read_reputation()
        self.assertEqual(self.caller.reputation_result, 'Further review needed')
        for text in ('+12025550189', 'sensitive@example.org', 'do not retain', self.enterprise):
            self.assertNotIn(text, self.caller.reputation_snapshot)
        self.caller.reputation_request = False
        self.assertFalse(self.caller.reputation_stage or self.caller.reputation_result)

    def test_empty_list_waiting_and_lost_ownership(self):
        self.line['reputation_data'] = None
        self.caller.action_read_reputation()
        self.assertEqual(self.caller.reputation_risk, 'waiting')
        self.line['ownership_status'] = 'flagged'
        self.caller.reputation_request = self.ticket
        self.caller.action_read_reputation()
        self.assertEqual(self.caller.reputation_risk, 'ownership')
        self.reply = {'data': [], 'meta': {'page_number': 1, 'total_results': 0, 'total_pages': 0}}
        self.caller.action_read_reputation()
        self.assertEqual(self.caller.reputation_risk, 'missing')
        self.assertFalse(self.caller.reputation_category or self.caller.reputation_scores)
        self.assertTrue(all(path in ('whoami', 'reputation/numbers') for path in self.requests))

    def test_country_and_account_are_checked_before_query(self):
        self.assertFalse(us_line('+14165550112'))
        for phone in ('+48221234567', '+14165550112'):
            self.caller.number = phone
            self.assertEqual(self.caller.reputation_risk, 'country')
            with self.assertRaises(UserError):
                self.caller.action_read_reputation()
        self.caller.number = self.phone
        self.settings.set_param('telnyx_api_key', 'different-installation')
        with self.assertRaises(UserError):
            self.caller.action_read_reputation()
        self.api.assert_not_called()

    def test_failed_empty_risk_page_preserves_last_report(self):
        self.caller.action_read_reputation()
        saved = self.caller.reputation_snapshot
        self.reply = {'data': [], 'errors': ['failed'],
                      'meta': {'page_number': 1, 'total_results': 0, 'total_pages': 0}}
        with self.assertRaises(UserError):
            self.caller.action_read_reputation()
        self.assertEqual(self.caller.reputation_snapshot, saved)
        self.assertEqual(self.caller.reputation_risk, 'high')

    def test_malformed_or_ambiguous_evidence_is_rejected(self):
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            self.caller.reputation_request = 'not-a-uuid'
        for change in ({'phone_number': '+12025550189'}, {'enterprise_id': 'incorrect'},
                       {'reputation_data': {'spam_risk': 'low', 'sentiment_score': True}}):
            with self.assertRaises(UserError):
                risk_report(dict(self.reply, data=[dict(self.line, **change)]), self.phone)
        with self.assertRaises(UserError):
            risk_report(dict(self.reply, data=[self.line] * 2), self.phone)
        for change in ({'id': self.enterprise}, {'status': 'unexpected'},
                       {'results': {'remediated': [self.phone], 'refused': [self.phone]}}):
            with self.assertRaises(UserError):
                review_report(dict(self.ticket_data, **change), self.ticket, self.phone)
        previous = deepcopy(self.reply)
        self.caller.action_read_reputation()
        self.assertEqual(previous, self.reply)
        self.caller.number = '+12025550188'
        self.assertEqual(self.caller.reputation_risk, 'unchecked')
        self.assertFalse(self.caller.reputation_snapshot)

    def test_repurchase_uses_current_assignment_only(self):
        numbers = self.env['connect.telnyx.number']
        numbers.with_context(telnyx_order_internal=INTERNAL).create({
            'phone_number': self.phone, 'sid': 'released-id', 'active': False,
            'released_at': fields.Datetime.now(), 'inbound_paused': True})
        with self.assertRaises(UserError):
            self.caller.action_read_reputation()
        numbers.create({'phone_number': self.phone, 'sid': 'new-id',
                        'routing_company_id': self.env.company.id})
        other = self.env['res.company'].create({'name': 'Different number owner'})
        with self.assertRaises(UserError):
            self.caller.sudo().with_company(other).action_read_reputation()
        self.api.assert_not_called()
        self.caller.action_read_reputation()
        self.assertEqual(self.caller.reputation_risk, 'high')
        self.assertEqual(self.requests, ['whoami', 'reputation/numbers'])

    def test_company_specific_access(self):
        self.caller.action_read_reputation()
        other = self.env['res.company'].create({'name': 'Different caller ID scope'})
        other_line = self.caller.sudo().with_company(other)
        self.assertEqual(other_line.reputation_risk, 'unchecked')
        self.assertFalse(other_line.reputation_snapshot)
        self.env['connect.telnyx.number'].with_context(skip_telnyx_sync=True).create({
            'phone_number': self.phone, 'routing_company_id': other.id})
        with self.assertRaises(UserError):
            self.caller.action_read_reputation()
        self.assertEqual(len(self.requests), 2)
