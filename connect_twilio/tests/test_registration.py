"""US registration and correction workflows with a local Twilio transport."""

from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

from odoo import fields
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import tagged

from ..models.registration import UNCONFIRMED
from .registration_http import (
    BRAND, BRAND_PATH, BRANDS, CAMPAIGN, CAMPAIGNS, CUSTOMER, EXTERNAL, PHONE, TRUST, VERIFICATIONS, VERIFY,
    VET, VETTINGS, RegistrationHTTP,
)
from .service_http import ACCOUNT, OTHER, PN, SERVICE
from .test_messaging_service import ServiceCommon

POLICIES = dict(privacy='https://business.example.org/privacy', terms='https://business.example.org/terms',
                age=True, opt_in='Your alerts are on. Reply STOP to end.', in_words='START\nREGISTER',
                help='Please call the service desk for help.')
CAMPAIGN_DATA = dict(description='Account verification and security notices requested by the customer.',
                     flow='Customers enter their phone number on the login screen and explicitly request a code.',
                     samples='Your verification code expires in five minutes.\nYour new sign-in code is ready to use.',
                     links=True, phones=True, lending=True, **POLICIES)
TOLL_DATA = dict(business='Synthetic Co', website='https://business.example.org', notify='notify@example.org',
                 categories='MARKETING\nTWO_FACTOR_AUTHENTICATION', summary='Requested account alerts',
                 sample='Your account verification code is ready.', images='https://business.example.org/signup',
                 opt_type='WEB_FORM', volume='1,000', street='100 Example Road', street2='Suite A', city='Seattle',
                 state='WA', postal='98101', country='US', more='Example signup flow', first='Demo', last='User',
                 email='business@example.org', phone='+12025550144', business_id='fixture-id', authority='EIN',
                 jurisdiction='US', type='PRIVATE_PROFIT', business_phone='+12025550145', dba='Fixture',
                 political=True, token='private-vetting-token', **POLICIES)


@tagged('at_install', '-post_install')
class TestMessagingRegistration(ServiceCommon):
    http = RegistrationHTTP

    def setUp(self):
        super().setUp()
        self.link()
        self.panel = self.settings.with_user(self.manager)
        self.panel.twilio_manage_registration = True
        self.number = self.env['connect.twilio.number'].create({
            'phone_number': PHONE, 'sid': PN, 'twilio_account_sid': ACCOUNT})

    def review(self, operation, **values):
        values.update(operation=operation)
        values.setdefault('cost', 'Review 42')
        self.panel.write({'twilio_reg_' + k: v for k, v in values.items()})
        self.panel.action_twilio_read_registration()
        return self.panel.with_context(twilio_review_revision=self.panel.twilio_registration_revision)

    def send(self, operation, **values):
        plan = self.review(operation, **values)
        self.assertTrue(plan.twilio_registration_revision)
        before = len(self.api.changes)
        plan.action_twilio_submit_registration()
        self.assertFalse(plan.twilio_registration_revision)
        self.assertFalse(plan.twilio_registration_pending)
        self.assertFalse(plan.twilio_reg_token)
        self.assertEqual(len(self.api.changes), before + 1)
        return self.api.changes[-1]

    def test_inventory_status_use_cases_and_rejection_reasons(self):
        self.panel.twilio_manage_registration = False
        for op, value, args in (
            ('brands', BRAND, {}), ('brand', 'APPROVED', {'brand': BRAND}),
            ('vettings', VET, {'brand': BRAND, 'vetter': 'campaign-verify'}),
            ('vetting', 'SUCCESS', {'brand': BRAND, 'vetting': VET}),
            ('purposes', 'notifications', {}), ('uses', '2FA', {'brand': BRAND, 'service': self.service.id}),
            ('campaigns', CAMPAIGN, {'service': self.service.id}),
            ('campaign', '30886 Check the opt-in flow', {'service': self.service.id, 'campaign': CAMPAIGN}),
            ('verifications', VERIFY, dict(number=self.number.id, reference='internal-42', trust=TRUST,
                                           filter='TWILIO_REJECTED')),
            ('verification', '30499 Missing proof of opt-in', {'verification': VERIFY}),
        ):
            plan = self.review(op, **args)
            self.assertIn(value, plan.twilio_registration_preview, op)
            self.assertNotIn('private', plan.twilio_registration_preview)
            self.assertFalse(plan.twilio_registration_revision)
        self.assertFalse(self.api.changes)
        query = next(params for _, path, _, params in self.api.calls if path == VERIFICATIONS)
        self.assertEqual(query['TollfreePhoneNumberSid'], PN)
        self.assertEqual(query['ExternalReferenceId'], 'internal-42')
        self.assertEqual(query['TrustProductSid'], TRUST)
        self.assertEqual(str(query['IncludeSubAccounts']).lower(), 'false')

    def test_catalog_pagination_and_unpaged_vetting_contract(self):
        self.api.paginate = True
        for op, identifier, options in [('brands', BRAND, {}),
                                        ('campaigns', CAMPAIGN, {'service': self.service.id}),
                                        ('verifications', VERIFY, {'filter': 'TWILIO_REJECTED'})]:
            plan = self.review(op, **options)
            self.assertIn(identifier, plan.twilio_registration_preview)
            query = self.api.calls[-1][3]
            self.assertEqual(str(query['Page']), '1')
            self.assertEqual(query['PageToken'], 'next')
        self.assertEqual(query['Status'], 'TWILIO_REJECTED')
        with self.assertRaisesRegex(UserError, 'Incomplete vetting'):
            self.review('vettings', brand=BRAND, vetter='aegis')
        self.assertEqual(self.api.calls[-1][3], {'VettingProvider': 'aegis'})

    def test_brand_without_vettings_says_so(self):
        self.api.populated = False
        plan = self.review('vettings', brand=BRAND)
        self.assertIn('No vettings returned.', plan.twilio_registration_preview)

    def test_review_expiry_change_and_access(self):
        operator = self.panel.with_user(self.operator)
        for action in (operator.action_twilio_read_registration, operator.action_twilio_submit_registration,
                       operator.action_twilio_reset_registration, operator.action_twilio_reconcile_registration):
            with self.assertRaises(AccessError):
                action()
        self.assertFalse(operator.get_param('twilio_reg_token'))
        with self.assertRaises(AccessError):
            self.panel.write({'twilio_registration_pending': False})
        with self.assertRaises(ValidationError):
            self.review('otp', brand=BRAND, cost=False)
        plan = self.review('otp', brand=BRAND)
        with self.assertRaises(UserError):
            self.panel.action_twilio_submit_registration()
        with self.assertRaises(UserError):
            plan.with_user(self.env.user).action_twilio_submit_registration()
        with patch.object(fields.Datetime, 'now', return_value=fields.Datetime.now() + timedelta(minutes=16)):
            with self.assertRaisesRegex(UserError, 'expire'):
                plan.action_twilio_submit_registration()
        self.api.brand['status'] = 'IN_REVIEW'
        with self.assertRaisesRegex(UserError, 'changed'):
            plan.action_twilio_submit_registration()
        self.panel.twilio_manage_registration = False
        with self.assertRaises(UserError):
            plan.action_twilio_submit_registration()
        with self.assertRaisesRegex(UserError, 'Enable US'):
            self.review('otp', brand=BRAND).action_twilio_submit_registration()
        self.assertFalse(self.api.changes)

    def test_brand_profiles_duplicate_guard_and_mock(self):
        values = dict(customer=CUSTOMER, profile=TRUST, brand_type='SOLE_PROPRIETOR', mock=True, skip_vetting=True)
        with self.assertRaisesRegex(UserError, 'already registered'):
            self.review('new_brand', **values)
        self.api.populated = False
        method, path, body = self.send('new_brand', **values)
        self.assertEqual((method, path), ('POST', BRANDS))
        self.assertEqual(body['CustomerProfileBundleSid'], CUSTOMER)
        self.assertEqual(body['A2PProfileBundleSid'], TRUST)
        self.assertEqual(str(body['Mock']).lower(), 'true')
        self.assertIn(BRAND, self.panel.twilio_registration_receipt)
        self.assertFalse(self.panel.twilio_reg_customer)

    def test_retry_otp_and_vetting_are_separate(self):
        with self.assertRaisesRegex(UserError, 'failed brand'):
            self.review('retry_brand', brand=BRAND)
        self.assertEqual(self.send('otp', brand=BRAND)[1], BRAND_PATH + '/SmsOtp')
        self.api.brand.update(status='FAILED', failure_reason='Business details need review.')
        self.assertEqual(self.send('retry_brand', brand=BRAND)[1], BRAND_PATH)
        self.api.brand.update(status='APPROVED', brand_type='STANDARD')
        with self.assertRaisesRegex(UserError, 'sole proprietor'):
            self.review('otp', brand=BRAND)
        for status in ('PENDING', 'IN_PROGRESS'):
            self.api.vetting['vetting_status'] = status
            with self.assertRaisesRegex(UserError, 'vetting is pending'):
                self.review('new_vetting', brand=BRAND, vetter='campaign-verify', token='private-token')
        self.api.populated = False
        method, path, body = self.send('new_vetting', brand=BRAND, vetter='campaign-verify', token='private-token')
        self.assertEqual((method, path), ('POST', VETTINGS))
        self.assertEqual(body['VettingId'], 'private-token')
        self.assertNotIn('private', self.panel.twilio_registration_receipt)

    def test_campaign_create_correction_and_removal(self):
        create = dict(brand=BRAND, service=self.service.id, use='2FA', subscriber=True,
                      opt_out='The account alerts are off.', out_words='STOP\nEND', help_words='HELP', **CAMPAIGN_DATA)
        with self.assertRaisesRegex(UserError, 'existing campaign'):
            self.review('new_campaign', **create)
        self.api.populated = False
        with self.assertRaisesRegex(ValidationError, 'eligible'):
            self.review('new_campaign', **dict(create, use='OTHER'))
        with self.assertRaisesRegex(ValidationError, '20 characters'):
            self.review('new_campaign', **dict(create, samples='bad\nshort'))
        _, path, data = self.send('new_campaign', **create)
        self.assertEqual(path, CAMPAIGNS)
        self.assertEqual(len(data['MessageSamples']), 2)
        self.assertEqual(data['OptOutKeywords'], ['STOP', 'END'])
        self.assertEqual(data['BrandRegistrationSid'], BRAND)
        self.assertIn('IN_PROGRESS', self.panel.twilio_registration_receipt)
        edit = dict(campaign=CAMPAIGN, service=self.service.id)
        _, path, data = self.send('edit_campaign', **edit, **CAMPAIGN_DATA)
        self.assertEqual(path, CAMPAIGNS + '/' + CAMPAIGN)
        self.assertNotIn('BrandRegistrationSid', data)
        self.assertNotIn('OptInKeywords', data)
        self.assertEqual(self.send('drop_campaign', **edit)[:2], ('DELETE', path))

    def test_external_campaign_and_scope(self):
        self.api.populated = False
        _, path, data = self.send('external', service=self.service.id, external='CDEMO12', migrate=True)
        self.assertEqual(path, EXTERNAL)
        self.assertEqual(data['CampaignId'], 'CDEMO12')
        self.assertEqual(data['MessagingServiceSid'], SERVICE)
        self.api.campaign['messaging_service_sid'] = 'MG' + uuid4().hex
        with self.assertRaisesRegex(UserError, 'associated'):
            self.review('drop_campaign', service=self.service.id, campaign=CAMPAIGN)
        self.api.brand['account_sid'] = OTHER
        with self.assertRaisesRegex(UserError, 'different account'):
            self.review('brand', brand=BRAND)
        self.assertEqual(len(self.api.changes), 1)

    def test_tollfree_body_correction_window_and_delete(self):
        values = dict(number=self.number.id, reference='internal-42', customer=CUSTOMER, **TOLL_DATA)
        with self.assertRaisesRegex(UserError, 'has an application'):
            self.review('new_verification', **values)
        self.api.populated = False
        _, path, body = self.send('new_verification', **values)
        self.assertEqual(path, VERIFICATIONS)
        self.assertEqual(body['UseCaseCategories'], ['MARKETING', 'TWO_FACTOR_AUTHENTICATION'])
        self.assertEqual(body['TollfreePhoneNumberSid'], PN)
        self.assertEqual(body['CustomerProfileSid'], CUSTOMER)
        self.assertEqual(body['VettingProvider'], 'CAMPAIGN_VERIFY')
        self.assertFalse(self.panel.twilio_reg_business_id)
        self.assertNotIn('private', self.panel.twilio_registration_receipt)
        correction = dict(verification=VERIFY, reason='Added evidence', **TOLL_DATA)
        self.api.verification['edit_allowed'] = False
        with self.assertRaisesRegex(UserError, 'cannot be edited'):
            self.review('edit_verification', **correction)
        self.api.verification.update(edit_allowed=True, edit_expiration='2020-01-01T00:00:00Z')
        with self.assertRaisesRegex(UserError, 'expired'):
            self.review('edit_verification', **correction)
        self.api.verification['edit_expiration'] = '2099-01-01T00:00:00Z'
        _, path, body = self.send('edit_verification', **correction)
        self.assertEqual(path, VERIFICATIONS + '/' + VERIFY)
        self.assertNotIn('TollfreePhoneNumberSid', body)
        self.assertEqual(body['EditReason'], 'Added evidence')
        self.assertEqual(self.send('drop_verification', verification=VERIFY)[:2], ('DELETE', path))

    def test_ambiguous_result_requires_reconciliation_even_after_reset(self):
        for attr in ('wrong', 'uncertain'):
            self.panel.twilio_manage_registration = True
            plan = self.review('otp', brand=BRAND)
            setattr(self.api, attr, True)
            plan.action_twilio_submit_registration()
            self.assertTrue(self.panel.twilio_registration_pending)
            self.assertIn(UNCONFIRMED, self.panel.twilio_registration_receipt)
            self.assertNotIn('secret', self.panel.twilio_registration_receipt)
            self.panel.action_twilio_reset_registration()
            with self.assertRaisesRegex(UserError, 'unconfirmed'):
                self.review('otp', brand=BRAND)
            self.review('brands')
            self.panel.action_twilio_reconcile_registration()
            self.assertFalse(self.panel.twilio_manage_registration)
            setattr(self.api, attr, False)
        self.assertEqual(len(self.api.changes), 2)

    def test_rejected_submission_keeps_the_draft(self):
        plan = self.review('otp', brand=BRAND)
        self.api.reject = (400, 20001)
        with self.assertRaisesRegex(UserError, r'rejected the submission \(20001\)') as error:
            plan.action_twilio_submit_registration()
        self.assertNotIn('private', str(error.exception))
        self.assertFalse(self.panel.twilio_registration_pending)
        self.assertEqual((self.panel.twilio_reg_brand, self.panel.twilio_reg_cost), (BRAND, 'Review 42'))
        self.api.reject = (409, 20409)
        plan.action_twilio_submit_registration()
        self.assertTrue(self.panel.twilio_registration_pending)

    def test_clear_sensitive_data_and_block_wrong_region(self):
        self.panel.write({'twilio_reg_token': 'private-token', 'twilio_reg_notify': 'private@example.org'})
        self.panel.account_sid = OTHER
        self.assertFalse(self.panel.twilio_reg_token)
        self.assertFalse(self.panel.twilio_reg_notify)
        self.assertFalse(self.panel.twilio_manage_registration)
        with patch('odoo.addons.connect_twilio.models.twilio_api.region', return_value='ie1'):
            with self.assertRaisesRegex(ValidationError, 'US1'):
                self.review('brands')
        self.assertFalse(self.api.changes)
