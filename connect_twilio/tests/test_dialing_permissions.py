import json
from unittest.mock import patch
from urllib.parse import urlsplit
from uuid import uuid4

from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import new_test_user, tagged

from .common import TwilioTestCommon, response
from ..models.twilio_api import TwilioTransport


class PermissionsHTTP:
    def __init__(self):
        self.rows = {k: dict(iso_code=k, country_codes=[v], name=k, continent='EUROPE',
                             low_risk_numbers_enabled=True, high_risk_special_numbers_enabled=False,
                             high_risk_tollfraud_numbers_enabled=False) for k, v in [('GB', '+44'), ('IE', '+353')]}
        self.inherit = False
        self.special = [{'prefix': '+4487'}]
        self.posts = []
        self.timeout = False
        self.ignore = False
        self.reject = None

    def _page(self, url, rows, params):
        first = not params.get('PageToken')
        return response({'content': [] if first else rows,
                         'meta': {'key': 'content', 'next_page_url': url + '?Page=1&PageToken=more' if first else None}})

    def __call__(self, method, url, **kwargs):
        path = urlsplit(url).path
        data = kwargs.get('data') or {}
        params = kwargs.get('params') or {}
        if method == 'POST':
            self.posts.append((path, data))
        if path == '/v1/Settings':
            if method == 'POST' and not self.ignore:
                self.inherit = data['DialingPermissionsInheritance'] == 'true'
            return response({'dialing_permissions_inheritance': self.inherit}, 202 if method == 'POST' else 200)
        if path == '/v1/DialingPermissions/BulkCountryUpdates':
            changes = json.loads(data['UpdateRequest'])
            if self.reject:
                return response({'code': 20001, 'message': 'secret'}, self.reject)
            if not self.ignore:
                for row in changes:
                    self.rows[row['iso_code']].update(row)
            if self.timeout:
                raise TimeoutError('secret')
            return response({'update_count': len(changes), 'update_request': 'accepted'}, 201)
        if path == '/v1/DialingPermissions/Countries':
            rows = [v for k, v in self.rows.items() if params.get('IsoCode', k) == k]
            return self._page(url, rows, params)
        if path.endswith('/HighRiskSpecialPrefixes'):
            return self._page(url, self.special, params)
        if path.startswith('/v1/DialingPermissions/Countries/'):
            row = self.rows.get(path.split('/')[-1])
            return response(row) if row else response({'code': 20404}, 404)
        raise AssertionError(path)


@tagged('at_install', '-post_install')
class TestDialingPermissions(TwilioTestCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.settings = cls.env['connect.settings'].search([], limit=1)
        cls.settings.write({'account_sid': 'AC' + uuid4().hex, 'auth_token': uuid4().hex})
        cls.owner = new_test_user(cls.env, login='perm-owner', groups='base.group_user,connect.group_user')

    def setUp(self):
        super().setUp()
        self.api = PermissionsHTTP()
        self.http = self.startPatcher(patch.object(TwilioTransport, 'request', side_effect=self.api))

    def _review(self, mode='countries', **options):
        inputs = {'twilio_dp_action': mode, 'twilio_dp_enabled': True, 'twilio_dp_countries': 'gb',
                  'twilio_dp_reference': 'Review 19'}
        self.settings.write(dict(inputs, **{'twilio_dp_' + k: v for k, v in options.items()}))
        self.settings.action_twilio_dialing_review()
        return self.settings.with_context(twilio_review_revision=self.settings.twilio_dp_review_revision)

    def test_operator_and_webhook_cannot_read_or_apply(self):
        for user in (self.owner, self.env.ref('connect.user_connect_webhook')):
            settings = self.settings.with_user(user)
            for op in ('review', 'apply', 'verify'):
                with self.assertRaises(AccessError):
                    getattr(settings, 'action_twilio_dialing_' + op)()
            self.assertFalse(settings.get_param('twilio_dp_review_preview'))
        self.http.assert_not_called()

    def test_directory_filters_are_read_only(self):
        self._review('list', iso='gb', continent='EUROPE', dial_code='+44', match_low='on',
                     match_special='off', match_fraud='off')
        self.assertIn('GB (+44)', self.settings.twilio_dp_review_preview)
        self.assertNotIn('IE (+353)', self.settings.twilio_dp_review_preview)
        self.assertFalse(self.settings.twilio_dp_review_revision)
        params = self.http.call_args.kwargs['params']
        self.assertEqual(params['PageToken'], 'more')
        self.assertEqual(params['LowRiskNumbersEnabled'], 'true')
        self.assertEqual(params['HighRiskTollfraudNumbersEnabled'], 'false')
        self.assertEqual(params['CountryCode'], '+44')
        self.assertFalse(self.api.posts)

    def test_review_one_country_includes_prefixes_and_keeps_other_flags(self):
        self.api.rows['GB']['high_risk_special_numbers_enabled'] = True
        review = self._review(low='off')
        self.assertIn('+4487', self.settings.twilio_dp_review_preview)
        self.assertIn('Proposed for GB', self.settings.twilio_dp_review_preview)
        review.action_twilio_dialing_apply()
        changes = json.loads(self.api.posts[0][1]['UpdateRequest'])
        self.assertEqual(changes, [{'iso_code': 'GB', 'low_risk_numbers_enabled': False,
                                    'high_risk_special_numbers_enabled': True,
                                    'high_risk_tollfraud_numbers_enabled': False}])
        self.assertIn('Verified in Twilio', self.settings.twilio_dp_result)
        self.assertTrue(self.api.rows['IE']['low_risk_numbers_enabled'])
        with self.assertRaises(UserError):
            review.action_twilio_dialing_apply()
        self.assertEqual(len(self.api.posts), 1)

    def test_multiple_countries_and_risk_acknowledgement(self):
        with self.assertRaises(ValidationError):
            self._review(countries='IE,GB', special='on')
        with self.assertRaises(ValidationError):
            self._review(countries='IE,GB', fraud='on')
        self.assertFalse(self.api.posts)
        review = self._review(countries='IE,GB', low='off', special='on', authorized=True)
        review.action_twilio_dialing_apply()
        changes = json.loads(self.api.posts[0][1]['UpdateRequest'])
        self.assertEqual([x['iso_code'] for x in changes], ['GB', 'IE'])
        self.assertTrue(all(x['high_risk_special_numbers_enabled'] for x in changes))
        self.assertFalse(self.settings.twilio_dp_authorized)
        self.assertFalse(self.settings.twilio_dp_pending)

    def test_subaccount_inheritance_is_a_separate_change(self):
        self.api.inherit = True
        with self.assertRaises(ValidationError):
            self._review(low='off')
        with self.assertRaises(ValidationError):
            self._review('inherit', inherit='off')
        review = self._review('inherit', inherit='off', authorized=True)
        review.action_twilio_dialing_apply()
        self.assertFalse(self.api.inherit)
        self.assertEqual(self.api.posts, [('/v1/Settings', {'DialingPermissionsInheritance': 'false'})])
        self.assertIn('Independent permissions', self.settings.twilio_dp_result)

    def test_drift_disabled_writes_or_changed_scope_stop_before_post(self):
        self.settings.write({'twilio_dp_action': 'countries', 'twilio_dp_countries': 'GB',
                             'twilio_dp_low': 'off', 'twilio_dp_reference': 'Change'})
        self.settings.action_twilio_dialing_review()
        with self.assertRaises(AccessError):
            self.settings.with_context(twilio_review_revision=self.settings.twilio_dp_review_revision
                                       ).action_twilio_dialing_apply()
        review = self._review(low='off')
        self.api.rows['GB']['high_risk_special_numbers_enabled'] = True
        with self.assertRaises(UserError):
            review.action_twilio_dialing_apply()
        self.api.rows['GB']['high_risk_special_numbers_enabled'] = False
        self.api.special.append({'prefix': '+449'})
        with self.assertRaises(UserError):
            review.action_twilio_dialing_apply()
        self.settings.account_sid = 'AC' + uuid4().hex
        self.assertFalse(self.settings.twilio_dp_enabled)
        with self.assertRaises(UserError):
            review.action_twilio_dialing_apply()
        self.assertFalse(self.api.posts)

    def test_timeout_and_delayed_result_use_reads_only(self):
        for timeout, ignore in ((True, False), (False, True)):
            self.api.rows['GB']['low_risk_numbers_enabled'] = True
            self.api.timeout, self.api.ignore = timeout, ignore
            review = self._review(low='off')
            review.action_twilio_dialing_apply()
            self.assertTrue(self.settings.twilio_dp_pending)
            self.assertNotIn('secret', self.settings.twilio_dp_result)
            with self.assertRaises(UserError):
                self.settings.action_twilio_dialing_review()
            self.settings.action_twilio_dialing_verify()
            self.assertFalse(self.settings.twilio_dp_pending)
            self.assertIn('Different remote' if ignore else 'Verified in Twilio', self.settings.twilio_dp_result)
        self.assertEqual(len(self.api.posts), 2)

    def test_rejected_change_is_not_pending(self):
        review = self._review(low='off')
        self.api.reject = 400
        with self.assertRaisesRegex(UserError, 'rejected the change .20001.'):
            review.action_twilio_dialing_apply()
        self.assertFalse(self.settings.twilio_dp_pending)
        self.assertEqual(self.settings.twilio_dp_low, 'off')

    def test_reject_unknown_duplicate_or_missing_destinations(self):
        for codes in ('', 'GB GB', 'GB*', 'GB,ZZ'):
            with self.assertRaises(ValidationError):
                self._review(countries=codes, low='off')
        self.api.rows['GB']['iso_code'] = 'IT'
        with self.assertRaises(UserError):
            self._review(low='off')
        self.assertFalse(self.api.posts)
