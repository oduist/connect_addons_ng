import csv
from datetime import date
from io import StringIO
from unittest.mock import patch
from urllib.parse import urlsplit
from uuid import uuid4

from odoo.addons.connect.compat import check_access
from odoo.addons.connect.system_parameters import set_system_param
from odoo.addons.connect.compat import binary_content
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import new_test_user, tagged

from .common import TwilioTestCommon, response
from ..models.twilio_api import TwilioTransport
from ..models.usage_report import REPORT
from ..models.usage_records import PERIODS

DAY = '2026-02-01'
STAMP = DAY + ' 12:00:00'


def record(account, category='calls', day=DAY, **values):
    row = dict(account_sid=account, category=category, start_date=day, end_date=day, price='0.0105',
               price_unit='usd', count='2', count_unit='calls', usage='3.67', usage_unit='minutes',
               as_of='2026-02-02T10:00:00+00:00', uri='https://invalid.example.org/hidden')
    return dict(row, **values)


class UsageHTTP:
    def __init__(self, account):
        self.account = account
        self.calls = []
        self.rows = [record(account)]
        self.fail_page = self.foreign_link = False

    def __call__(self, method, url, **kwargs):
        path = urlsplit(url).path
        query = kwargs.get('params') or {}
        self.calls.append((method, path, query))
        if method != 'GET' or not path.startswith('/2010-04-01/Accounts/%s/Usage/Records' % self.account):
            raise AssertionError('Unexpected usage request')
        first = not query.get('PageToken')
        if self.fail_page and not first:
            return response({'code': 20429, 'message': 'sensitive'}, 429)
        following = path + '?Page=1&PageToken=second'
        if self.foreign_link:
            following = 'https://other.invalid/?Page=1'
        return response({'usage_records': self.rows[:1] if first else self.rows[1:],
                         'next_page_uri': following if first and len(self.rows) > 1 else None})


@tagged('at_install', '-post_install')
class TestUsageReport(TwilioTestCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.settings = cls.env['connect.settings'].search([], limit=1)
        cls.account = 'AC' + uuid4().hex
        cls.settings.write(dict(account_sid=cls.account, auth_token=uuid4().hex, twilio_region='us1'))
        cls.operator = new_test_user(cls.env, login='usage-reader', groups='base.group_user,connect.group_user')

    def setUp(self):
        super().setUp()
        self.api = UsageHTTP(self.account)
        self.startPatcher(patch.object(TwilioTransport, 'request', side_effect=self.api))
        self.rec = self.env[REPORT].create(dict(category='calls', period='daily', start=DAY, end='2026-02-02'))

    def test_operator_webhook_and_direct_results(self):
        for user in (self.operator, self.env.ref('connect.user_connect_webhook')):
            for right in ('read', 'write', 'create', 'unlink'):
                with self.assertRaises(AccessError):
                    check_access(self.env[REPORT].with_user(user), right)
            with self.assertRaises(AccessError):
                self.rec.with_user(user).action_refresh()
        with self.assertRaises(AccessError):
            self.rec.payload = '[]'
        with self.assertRaises(AccessError):
            self.env[REPORT].with_context(default_summary='fake').create({})
        self.assertFalse(self.api.calls)

    def test_all_periods_scope_and_utc_dates(self):
        for period in PERIODS:
            self.rec.period = period
            self.rec.action_refresh()
            method, path, params = self.api.calls[-1]
            self.assertEqual(method, 'GET')
            self.assertEqual(str(params['IncludeSubaccounts']).lower(), 'false')
            self.assertEqual(params['Category'], 'calls')
            if period in ('range', 'daily', 'monthly', 'yearly'):
                self.assertEqual(str(params['StartDate']), DAY)
                self.assertEqual(str(params['EndDate']), '2026-02-02')
            else:
                self.assertNotIn('StartDate', params)
            self.assertIn('0.0105 USD', self.rec.summary)
        self.assertEqual(len(set(path for method, path, args in self.api.calls)), len(PERIODS))
        self.rec.include_subaccounts = True
        self.assertFalse(self.rec.checked or self.rec.payload or self.rec.summary)
        self.rec.action_refresh()
        self.assertEqual(str(self.api.calls[-1][2]['IncludeSubaccounts']).lower(), 'true')
        self.assertIn('selected account only', self.rec.comparison)

    def test_totalprice_is_not_added_to_categories_and_csv_is_restricted(self):
        self.rec.category = 'all'
        self.api.rows += [record(self.account, 'totalprice', price='4.01050', count=None, count_unit=''),
                          record(self.account, 'sms', price='2.00001', count='1', usage='1')]
        self.rec.action_refresh()
        self.assertNotIn('Category', self.api.calls[-1][2])
        self.assertEqual(self.rec.rows, 3)
        self.assertTrue(self.rec.summary.startswith('totalprice · 4.01050 USD'))
        self.assertNotIn('hidden', self.rec.payload)
        self.assertEqual(self.rec.through.date(), date(2026, 2, 2))
        rows = list(csv.DictReader(StringIO(binary_content(self.rec.csv_file).decode('utf-8-sig'))))
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[0]['usage'], '3.67')
        self.assertEqual(rows[-1]['count'], '')
        self.assertNotIn('uri', rows[-1])

    def test_overlapping_missing_or_inconsistent_results(self):
        self.api.rows += [record(self.account)]
        with self.assertRaises(UserError):
            self.rec.action_refresh()
        self.api.rows[1] = record(self.account, day='2026-02-02', price_unit='eur')
        self.rec.action_refresh()
        self.assertIn('No single price', self.rec.summary)
        self.assertNotIn('Twilio less ledger', self.rec.comparison)
        self.api.rows[1].update(price=None, price_unit='usd')
        self.rec.action_refresh()
        self.assertIn('unknown', self.rec.summary)
        self.api.rows = []
        self.rec.action_refresh()
        self.assertIn('no rows', self.rec.summary)
        self.assertFalse(self.rec.csv_file)

    def test_invalid_page_preserves_the_previous_snapshot(self):
        self.rec.action_refresh()
        previous = self.rec.payload
        self.api.rows += [record(self.account, day='2026-02-02')]
        self.api.fail_page = True
        with self.assertRaises(UserError) as err:
            self.rec.action_refresh()
        self.assertNotIn('sensitive', str(err.exception))
        self.assertEqual(self.rec.payload, previous)
        self.api.fail_page, self.api.foreign_link = False, True
        with self.assertRaises(UserError):
            self.rec.action_refresh()
        self.assertEqual(self.rec.payload, previous)

    def test_foreign_malformed_and_spreadsheet_inputs(self):
        for change in (dict(account_sid='AC' + uuid4().hex), dict(category='sms'), dict(usage='NaN'),
                       dict(price_unit='=URL()'), dict(count_unit='+formula'), dict(as_of='bad'),
                       dict(end_date='2026-02-03'), dict(price='Infinity')):
            self.api.rows = [record(self.account, **change)]
            with self.assertRaises(UserError):
                self.rec.action_refresh()
        self.rec.write(dict(category='other', other_category='=formula'))
        with self.assertRaises(ValidationError):
            self.rec.action_refresh()
        self.settings.account_sid = 'AC' + uuid4().hex
        with self.assertRaises(ValidationError):
            self.rec.action_refresh()

    def test_compare_pstn_legs_ignores_browser_and_other_accounts(self):
        for to, amount, account in [('+12025550183', '-0.0100', self.account),
                                    ('client:employee', '-0.003', self.account),
                                    ('+12025550183', '-0.012', 'AC' + uuid4().hex)]:
            self.env['connect.channel'].create(dict(
                sid='CA' + uuid4().hex, twilio_account_sid=account, twilio_started_at=STAMP,
                technical_direction='outbound-api', caller='+12025550100', to=to, status='completed',
                twilio_charge_state='priced', twilio_charge_amount=amount, twilio_charge_unit='USD'))
        self.rec.action_refresh()
        self.assertIn('1 unique SIDs', self.rec.comparison)
        self.assertIn('Twilio less ledger 0.0005 USD', self.rec.comparison)
        self.assertNotIn('+1202', self.rec.comparison)

    def test_compare_messages_counts_each_sid_once_and_flags_gaps(self):
        self.rec.category = 'sms'
        self.api.rows = [record(self.account, 'sms')]
        sid = 'SM' + uuid4().hex
        values = dict(message_sid=sid, account_sid=self.account, message_type='sms', status='sent',
                      from_number='+12025550100', to_number='+12025550101', twilio_sent_at=STAMP,
                      twilio_reported_price='-0.0075 USD')
        messages = self.env['connect.message'].create([values.copy(), values.copy()])
        self.rec.action_refresh()
        self.assertIn('1 duplicates', self.rec.comparison)
        self.assertIn('Twilio less ledger 0.0030 USD', self.rec.comparison)
        messages[1].twilio_reported_price = '-0.005 USD'
        self.rec.action_refresh()
        self.assertIn('conflicting charges', self.rec.comparison)
        messages.write(dict(twilio_reported_price='-0.006 EUR'))
        self.rec.action_refresh()
        self.assertIn('currencies differ', self.rec.comparison)

    def test_decimal_precision_and_gaps(self):
        self.rec.end = '2026-02-03'
        self.api.rows = [record(self.account, day=DAY, price='123456789.123456789'),
                         record(self.account, day='2026-02-03', price='0.000000001')]
        self.rec.action_refresh()
        self.assertIn('123456789.123456790 USD', self.rec.summary)
        self.assertIn('No continuous', self.rec.comparison)

class TriggerHTTP:
    def __init__(self, account):
        self.account = account
        self.sid = 'UT' + uuid4().hex
        self.resource = '/2010-04-01/Accounts/%s/Usage/Triggers' % account
        self.row = {}
        self.posts = []
        self.timeout = False
        self.reject = None

    def __call__(self, method, url, **kwargs):
        path = urlsplit(url).path.removesuffix('.json')
        if path not in (self.resource, self.resource + '/' + self.sid):
            raise AssertionError('Unknown threshold')
        if method == 'GET':
            if path == self.resource:
                return response({'usage_triggers': [self.row] if self.row else []})
            if not self.row:
                return response({'code': 20404, 'message': 'sensitive'}, 404)
            return response(self.row)
        if method == 'DELETE':
            self.row = {}
            return response(None, 204)
        values = kwargs['data']
        self.posts.append(values)
        if self.reject:
            return response({'code': 20001, 'message': 'sensitive'}, self.reject)
        creating = path == self.resource
        if creating:
            self.row = dict(account_sid=self.account, sid=self.sid, trigger_by=values['TriggerBy'],
                            recurring=values['Recurring'], trigger_value=values['TriggerValue'],
                            usage_category=values['UsageCategory'])
        self.row.update(friendly_name=values['FriendlyName'], callback_method=values['CallbackMethod'],
                        callback_url=values['CallbackUrl'])
        if self.timeout:
            raise TimeoutError('sensitive')
        return response(self.row, 201 if creating else 200)


@tagged('at_install', '-post_install')
class TestUsageTrigger(TwilioTestCommon):
    def setUp(self):
        super().setUp()
        account = 'AC' + uuid4().hex
        self.settings = self.env['connect.settings'].search([], limit=1)
        self.settings.write(dict(account_sid=account, twilio_region='us1', auth_token=uuid4().hex,
                                 twilio_verify_requests=True, twilio_signature_mode='token'))
        set_system_param(self.env, 'connect.api_url', 'https://calls.example.org/')
        self.settings.invalidate_model(['api_url'])
        self.settings.twilio_manage_usage_triggers = True
        self.api = TriggerHTTP(account)
        self.startPatcher(patch.object(TwilioTransport, 'request', side_effect=self.api))
        self.rec = self.env[REPORT].create(dict(trigger_name='Account budget', trigger_value='20.50'))

    def _review(self):
        self.rec.action_trigger_review()
        return self.rec.with_context(twilio_review_revision=self.rec.threshold_revision)

    def test_create_rename_and_remove(self):
        self._review().action_trigger_apply()
        self.assertEqual(self.rec.trigger_sid, self.api.sid)
        self.assertEqual(self.api.posts[0]['CallbackUrl'], 'https://calls.example.org/twilio/webhook/usage')
        self.assertEqual(self.api.posts[0]['CallbackMethod'], 'POST')
        self.rec.action_trigger_list()
        self.assertIn(self.api.sid, self.rec.trigger_directory)
        with self.assertRaises(UserError):
            self.rec.category = 'sms'
        with self.assertRaises(UserError):
            self.rec.unlink()
        self.rec.trigger_name = 'New budget label'
        self._review().action_trigger_apply()
        self.assertNotIn('TriggerValue', self.api.posts[-1])
        self.assertEqual(self.api.row['friendly_name'], 'New budget label')
        self.rec.trigger_op = 'delete'
        self._review().action_trigger_apply()
        self.assertFalse(self.rec.trigger_sid or self.api.row)
        self.assertEqual(self.rec.trigger_status, 'Removed')

    def test_revalidate_owner_review_and_disabled_verification(self):
        plan = self._review()
        self.settings.twilio_manage_usage_triggers = False
        with self.assertRaises(AccessError):
            plan.action_trigger_apply()
        self.settings.twilio_manage_usage_triggers = True
        self.settings.twilio_verify_requests = False
        with self.assertRaises(ValidationError):
            plan.action_trigger_apply()
        self.assertFalse(self.api.posts)
        self.settings.twilio_verify_requests = True
        self._review().action_trigger_apply()
        self.rec.trigger_op = 'delete'
        approved = self._review()
        self.api.row['callback_url'] = 'https://foreign.example.org/sensitive'
        with self.assertRaises(UserError):
            approved.action_trigger_apply()
        self.assertTrue(self.api.row)

    def test_ambiguous_creation_recovered_by_exact_identity(self):
        self.rec.trigger_name = 'Account budget '
        self.api.timeout = True
        reviewed = self._review()
        reviewed.action_trigger_apply()
        self.assertTrue(self.rec.trigger_uncertain)
        with self.assertRaises(UserError):
            self.rec.action_trigger_review()
        self.rec.trigger_lookup = self.api.sid
        self.api.row['trigger_value'] = '44'
        with self.assertRaises(UserError):
            self.rec.action_trigger_refresh()
        self.api.row['trigger_value'] = '20.5'
        self.rec.action_trigger_refresh()
        self.assertFalse(self.rec.trigger_uncertain)
        self.assertEqual(self.rec.trigger_sid, self.api.sid)
        self.assertEqual(len(self.api.posts), 1)

    def test_rejected_creation_can_be_corrected(self):
        self.api.reject = 400
        self._review().action_trigger_apply()
        self.assertFalse(self.rec.trigger_uncertain or self.rec.trigger_sid or self.rec.threshold_revision)
        self.assertIn('20001', self.rec.trigger_status)
        self.assertNotIn('sensitive', self.rec.trigger_status)
        self.api.reject = None
        self.rec.trigger_value = '30'
        self._review().action_trigger_apply()
        self.assertEqual(self.rec.trigger_sid, self.api.sid)

    def test_unconfirmed_errors_still_require_recovery(self):
        for status in (408, 500):
            self.api.reject = status
            record = self.rec.copy()
            record.action_trigger_review()
            record.with_context(twilio_review_revision=record.threshold_revision).action_trigger_apply()
            self.assertTrue(record.trigger_uncertain)

    def test_rejected_update_still_requires_recovery(self):
        self._review().action_trigger_apply()
        self.api.reject = 400
        self.rec.trigger_name = 'Renamed'
        self._review().action_trigger_apply()
        self.assertTrue(self.rec.trigger_uncertain)
        self.rec.action_trigger_refresh()
        self.assertFalse(self.rec.trigger_uncertain)

    def test_bad_thresholds_never_reach_twilio(self):
        for vals in (dict(trigger_value='-1'), dict(trigger_value='+10'), dict(trigger_value='0'),
                     dict(trigger_value='1', include_subaccounts=True),
                     dict(include_subaccounts=False, category='all'), dict(category='totalprice', trigger_by='usage')):
            self.rec.write(vals)
            with self.assertRaises(UserError):
                self.rec.action_trigger_review()
        self.assertFalse(self.api.posts)



@tagged('at_install', '-post_install')
class TestAccountAlerts(TwilioTestCommon):
    def setUp(self):
        super().setUp()
        self.account = 'AC' + uuid4().hex
        self.settings = self.env['connect.settings'].search([], limit=1)
        self.settings.write(dict(account_sid=self.account, auth_token=uuid4().hex, twilio_region='us1'))
        self.settings.twilio_diagnostic_day = DAY
        self.sid = 'NO' + uuid4().hex
        self.row = dict(account_sid=self.account, sid=self.sid, error_code='11200', message_text='sensitive',
                        request_url='https://owner.example.org/twilio/webhook/message_status?token=sensitive',
                        request_variables='sensitive', response_body='sensitive')
        self.http = self.startPatcher(patch.object(TwilioTransport, 'request', side_effect=self._request))

    def _request(self, method, url, **kw):
        self.assertEqual(method, 'GET')
        route, query = urlsplit(url).path, kw.get('params') or {}
        if route.startswith('/v1/Alerts'):
            item = dict(self.row, date_generated='2026-02-01T10:00:00Z', log_level='error', resource_sid='SM' + '1' * 32)
            if route == '/v1/Alerts':
                self.assertEqual(query['StartDate'], DAY + 'T00:00:00Z')
                self.assertEqual(query['EndDate'], DAY + 'T23:59:59Z')
                return response({'alerts': [item]})
            self.assertEqual(route, '/v1/Alerts/' + self.sid)
            return response(item)
        base = '/2010-04-01/Accounts/%s/Notifications' % self.account
        item = dict(self.row, message_date='Sun, 01 Feb 2026 10:00:00 +0000', log='1', call_sid='CA' + '2' * 32)
        if route == base + '.json':
            self.assertEqual(str(query['MessageDate']), DAY)
            return response({'notifications': [item]})
        self.assertEqual(route, base + '/' + self.sid + '.json')
        return response(item)

    def test_monitor_default_and_legacy_opt_in(self):
        for legacy in (False, True):
            self.settings.twilio_diagnostic_legacy = legacy
            for sid in (False, self.sid):
                self.settings.twilio_diagnostic_sid = sid
                self.assertFalse(self.settings.twilio_diagnostic_result)
                self.settings.action_twilio_diagnostics()
                result = self.settings.twilio_diagnostic_result
                self.assertIn('Legacy Notifications' if legacy else 'Monitor Alerts', result)
                self.assertIn('message_status', result)
                self.assertIn(self.sid, result)
                self.assertNotIn('sensitive', result)
                self.assertNotIn('owner.example.org', result)
        self.settings.account_sid = 'AC' + uuid4().hex
        self.assertFalse(self.settings.twilio_diagnostic_legacy or self.settings.twilio_diagnostic_result)

    def test_reject_foreign_details_and_non_admin(self):
        self.row.update(account_sid='AC' + uuid4().hex)
        with self.assertRaises(UserError):
            self.settings.action_twilio_diagnostics()
        with self.assertRaises(AccessError):
            self.settings.twilio_diagnostic_result = 'override'
        user = new_test_user(self.env, login='no-account-alerts', groups='base.group_user,connect.group_user')
        with self.assertRaises(AccessError):
            self.settings.with_user(user).action_twilio_diagnostics()
        self.assertEqual(self.http.call_count, 1)
