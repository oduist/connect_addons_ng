"""Content SDK requests with isolated template data and no account changes."""

import json
from datetime import timedelta
from unittest.mock import patch
from urllib.parse import urlsplit
from uuid import uuid4

from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import new_test_user, tagged

from ..models.content_types import CONTENT_TYPES
from ..models.twilio_api import TwilioTransport
from .common import TwilioTestCommon, response
from .test_catalog import ACCOUNT, OTHER, CatalogHTTP

CARD_URL = 'https://shop.example.org/pickup.jpg'
BUTTON = {'type': 'QUICK_REPLY', 'title': 'Confirm', 'id': 'pickup'}
CAROUSEL_ITEM = {'body': 'Choose this', 'media': CARD_URL, 'actions': [BUTTON]}
EXAMPLES = {
    'twilio/text': ({'body': 'Order ready'}, {'body': ' '}),
    'twilio/media': ({'media': [CARD_URL]}, {'media': ['file:///private/data']}),
    'twilio/location': ({'latitude': 0, 'longitude': 1}, {'latitude': 92, 'longitude': 1}),
    'twilio/list-picker': ({'body': 'Order', 'button': 'Choose', 'items': [{'id': '1', 'item': 'Pickup'}]},
                           {'body': 'Order', 'button': 'Choose', 'items': [{'item': 'Pickup'}]}),
    'twilio/call-to-action': ({'body': 'Track', 'actions': [{'type': 'URL', 'title': 'Status', 'url': CARD_URL}]},
                              {'body': 'Track', 'actions': [{'type': 'URL', 'title': 'Status'}]}),
    'twilio/quick-reply': ({'body': 'Ready', 'actions': [BUTTON]},
                           {'body': 'Ready', 'actions': [{'type': 'URL', 'title': 'Wrong'}]}),
    'twilio/card': ({'title': 'Order {{1}}', 'media': [CARD_URL], 'actions': [BUTTON]}, {'title': 'Alone'}),
    'twilio/carousel': ({'body': 'Choose', 'cards': [CAROUSEL_ITEM, CAROUSEL_ITEM]},
                        {'body': 'Choose', 'cards': [dict(CAROUSEL_ITEM, actions=[])]}),
    'twilio/catalog': ({'body': 'Catalog', 'id': 'catalog', 'items': [{'id': 'sku'}]},
                       {'body': 'Catalog', 'items': [{}]}),
    'twilio/pay': ({'body': 'Your order', 'payment_id': 'order', 'country_code': 'BR', 'currency_code': 'BRL',
                    'merchant_name': 'Cafe', 'items': '[{"label":"A","quantity":"1","id":"a","amount":"2.00"}]',
                    'subtotal_amount': '2.00', 'total_amount': '2.00', 'pix': {'type': 'ORDER_DETAILS', 'key': '{{1}}'}},
                   {'body': 'Order', 'payment_id': 'incomplete'}),
    'twilio/flows': ({'body': 'Feedback', 'button_text': 'Start', 'type': 'SURVEY',
                      'pages': [{'id': 'one', 'title': 'Name', 'layout': [{'type': 'SHORT_TEXT', 'label': 'Name'}]}]},
                     {'body': 'Start', 'button_text': 'Begin', 'type': 'SURVEY', 'pages': [{'id': 'one'}]}),
    'twilio/schedule': ({'id': 'visit', 'title': 'Visit', 'time_slots': '{{1}}'}, {'title': 'Visit'}),
    'whatsapp/authentication': ({'actions': [{'type': 'COPY_CODE', 'copy_code_text': 'Copy'}]},
                                {'actions': [{'type': 'COPY_CODE'}]}),
    'whatsapp/card': ({'body': 'Your order', 'footer': 'Thank you', 'actions': [BUTTON]}, {'footer': 'Missing body'}),
    'whatsapp/flows': ({'body': 'Start', 'button_text': 'Answer', 'flow_id': '1234'},
                       {'body': 'Start', 'button_text': 'Begin'}),
}


class ContentHTTP(CatalogHTTP):

    def __init__(self):
        super().__init__()
        self.sid = 'HX' + uuid4().hex
        self.content.update(sid=self.sid, approval_requests={}, language='en_US')
        self.approval = {}
        self.rows = None
        self.reject = False
        self.reported_bid = None

    def __call__(self, method, url, **kwargs):
        path = urlsplit(url).path
        data = kwargs.get('data') or {}
        self.calls.append((method, path, data, kwargs.get('params') or {}))
        if self.reject:
            return response({'code': 20429, 'message': 'untrusted private body'}, 429)
        if path in ('/v2/Content', '/v2/ContentAndApprovals', '/v1/LegacyContent',
                    '/v1/ContentAndApprovals', '/v1/Content') and method == 'GET':
            rows = [dict(row, legacy_template_name='old_order', legacy_body='old private body')
                    for row in self.rows or [self.content]]
            return response({'contents': rows, 'meta': {'key': 'contents', 'next_page_url': None}})
        if path == '/v1/Content' and method == 'POST':
            self.content.update(data)
            return response(self.content, 201)
        if path == '/v1/Content/' + self.sid:
            if method == 'PUT':
                self.content.update(data)
            return response(self.content)
        if path == '/v1/Content/' + self.sid + '/ApprovalRequests':
            return response({'account_sid': ACCOUNT, 'sid': self.sid, 'whatsapp': self.approval})
        if path == '/v1/Content/' + self.sid + '/ApprovalRequests/whatsapp' and method == 'PATCH':
            self.approval.update(data)
            return response(dict(self.approval, bid_amount=self.reported_bid or data['bid_amount']))
        raise AssertionError((method, path))


@tagged('at_install', '-post_install')
class TestContent(TwilioTestCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.settings = cls.env['connect.settings'].search([], limit=1)
        cls.settings.write({'account_sid': ACCOUNT, 'auth_token': 'local_auth', 'twilio_region': 'us1',
                            'twilio_allow_content_updates': False, 'twilio_allow_max_pricing': False,
                            'twilio_catalog_scope': 'content'})
        cls.templates = cls.env['connect.message_content_template']
        cls.operator = new_test_user(cls.env, login='contentoperator', groups='base.group_user,connect.group_user')

    def setUp(self):
        super().setUp()
        self.api = ContentHTTP()
        self.startPatcher(patch.object(TwilioTransport, 'request', side_effect=self.api))

    def draft(self, kind='twilio/text', value=None, **options):
        details = dict(EXAMPLES[kind][0] if value is None else value)
        body, actions = details.pop('body', False), details.pop('actions', None)
        return self.templates.create(dict({
            'friendly_name': 'Pickup', 'language': self.env.ref('base.lang_en').id,
            'content_type': kind, 'body': body, 'actions': json.dumps(actions) if actions is not None else False,
            'twilio_details': json.dumps(details)}, **options))

    def apply(self, template):
        return template.with_context(twilio_review_revision=template.twilio_content_revision).action_twilio_apply_content()

    def test_all_representations_have_positive_and_negative_publication_cases(self):
        self.assertEqual(set(EXAMPLES), dict(CONTENT_TYPES).keys())
        for kind, (valid, invalid) in EXAMPLES.items():
            with self.subTest(kind=kind):
                positive = self.draft(kind)
                self.api.sid = self.api.content['sid'] = 'HX' + uuid4().hex
                positive.create_in_twilio()
                self.assertEqual(self.api.changes[-1][2]['types'], {kind: valid})
                count = len(self.api.calls)
                with self.assertRaises(ValidationError), self.env.cr.savepoint():
                    self.draft(kind, invalid).create_in_twilio()
                self.assertEqual(len(self.api.calls), count)

    def test_exclusive_consent_and_no_duplicate_or_ambiguous_types(self):
        for extra in ('{"twilio/text": {"body":"again"}}', '[]',
                      '{"twilio/card":1, "twilio/card":2}', '{"twilio/card":{"actions":2}}',
                      '{"twilio/call-to-action":{"actions":[{"type":"REQUEST_CONTACT_INFO"}]}}',
                      '{"whatsapp/authentication":{"actions":[]}}'):
            with self.subTest(extra=extra), self.assertRaises(ValidationError), self.env.cr.savepoint():
                self.draft(twilio_alternatives=extra).create_in_twilio()
        for options in ({'twilio_details': '{"body":"again"}'}, {'twilio_language_tag': 'fr'},
                        {'variables': '{"1":12}'}, {'twilio_details': '{"body": NaN}'},
                        {'twilio_alternatives': '{"twilio/media":{"media":[]}}'}):
            with self.assertRaises(ValidationError), self.env.cr.savepoint():
                self.draft(**options).create_in_twilio()
        self.assertFalse(self.api.calls)

    def test_language_lookup_matches_the_whole_subtag(self):
        languages = self.env['res.lang'].with_context(active_test=False)
        languages.search([('code', '=like', 'ka%')]).active = False
        kabyle = languages.search([('code', '=', 'kab_DZ')])
        self.assertTrue(kabyle)
        kabyle.active = True
        self.assertFalse(self.templates._find_lang_by_code('ka'))
        self.assertEqual(self.templates._find_lang_by_code('kab'), kabyle)
        self.assertEqual(self.templates._find_lang_by_code('en-US').code, 'en_US')

    def test_language_with_a_script_modifier_can_be_imported_and_published(self):
        languages = self.env['res.lang'].with_context(active_test=False)
        serbian = languages.search([('code', '=', 'sr@latin')])
        self.assertTrue(serbian)
        languages.search([('code', '=like', 'sr%')]).active = False
        serbian.active = True
        self.assertEqual(self.templates._find_lang_by_code('sr'), serbian)
        self.assertEqual(self.draft(language=serbian.id)._content_payload()['language'], 'sr')

    def test_media_accepts_the_same_named_variables_as_the_composers(self):
        payload = self.draft('twilio/media', {'body': 'Label', 'media': ['{{label-url}}']})._content_payload()
        self.assertEqual(payload['types']['twilio/media']['media'], ['{{label-url}}'])

    def test_corrected_category_of_a_rejected_template_starts_a_new_draft(self):
        values = dict(category='UTILITY', sid=self.api.sid, twilio_account_sid=ACCOUNT)
        rejected = self.draft(status='rejected', **values)
        rejected.category = 'UTILITY'
        self.assertEqual((rejected.sid, rejected.status), (self.api.sid, 'rejected'))
        rejected.category = 'MARKETING'
        self.assertEqual((rejected.sid, rejected.status, rejected.category), (False, 'unsubmitted', 'MARKETING'))
        self.assertFalse(rejected.twilio_previous_sid)
        unsubmitted = self.draft(status='unsubmitted', **values)
        unsubmitted.category = 'MARKETING'
        self.assertEqual(unsubmitted.sid, self.api.sid)
        self.assertFalse(self.api.calls)

    def test_refresh_before_submission_keeps_the_chosen_category(self):
        template = self.draft(category='MARKETING', sid=self.api.sid, twilio_account_sid=ACCOUNT)
        template.action_fetch_approval_status()
        self.assertEqual((template.status, template.category), ('unsubmitted', 'MARKETING'))
        self.settings.action_twilio_review_catalog()
        self.settings.with_context(
            twilio_review_revision=self.settings.twilio_catalog_revision).action_twilio_import_catalog()
        self.assertEqual(template.category, 'MARKETING')
        self.api.approval.update(status='approved', category='UTILITY')
        template.action_fetch_approval_status()
        self.assertEqual((template.status, template.category), ('approved', 'UTILITY'))

    def test_import_retains_language_card_buttons_and_fallback_unchanged(self):
        expected = {'twilio/text': {'body': 'Pickup {{1}}'}, 'twilio/card': EXAMPLES['twilio/card'][0]}
        self.api.content['types'] = expected
        self.settings.action_twilio_review_catalog()
        self.settings.with_context(
            twilio_review_revision=self.settings.twilio_catalog_revision).action_twilio_import_catalog()
        template = self.templates.search([('sid', '=', self.api.sid)])
        self.assertEqual(template.content_type, 'twilio/card')
        self.assertEqual(template.twilio_language_tag, 'en_US')
        self.assertEqual(template._content_payload()['types'], expected)
        self.assertEqual(template.with_user(self.operator)._preview_body(), 'Order {{1}}')
        with self.assertRaises(AccessError):
            template.with_user(self.operator).read(['twilio_details'])
        self.assertFalse(self.api.changes)

    def import_catalog(self):
        self.settings.action_twilio_review_catalog()
        self.settings.with_context(
            twilio_review_revision=self.settings.twilio_catalog_revision).action_twilio_import_catalog()

    def test_import_reads_listed_approvals_and_former_categories(self):
        # The published ContentAndApprovals examples are flat and use the categories of their time.
        approval = {'name': 'pickup', 'content_type': 'twilio/text', 'rejection_reason': '',
                    'status': 'approved', 'category': 'TRANSACTIONAL', 'allow_category_change': False}
        self.api.content['approval_requests'] = approval
        self.import_catalog()
        template = self.templates.search([('sid', '=', self.api.sid)])
        self.assertEqual((template.status, template.category), ('approved', 'UTILITY'))
        self.api.content['approval_requests'] = {'whatsapp': dict(approval, status='paused', category='ALERT')}
        self.import_catalog()
        self.assertEqual((template.status, template.category), ('paused', 'UTILITY'))
        self.settings.twilio_content_source = 'approvals'
        self.settings.action_twilio_find_content()
        self.assertIn('paused', self.settings.twilio_content_matches)

    def test_one_unfamiliar_template_does_not_block_the_import(self):
        good = dict(self.api.content, sid='HX' + uuid4().hex, friendly_name='Familiar')
        cases = [
            ({'approval_requests': {'status': 'in_appeal'}}, 'Unknown approval'),
            ({'types': {'whatsapp/authentication': EXAMPLES['whatsapp/authentication'][0],
                        'twilio/text': {'body': 'Your code is {{1}}'}}}, 'Unsupported'),
        ]
        for values, label in cases:
            with self.subTest(label=label):
                rows = [dict(self.api.content, **values), good]
                with patch.object(self.api, 'rows', rows):
                    self.settings.action_twilio_review_catalog()
                    self.assertIn('%s · Content template · %s' % (label, self.api.sid),
                                  self.settings.twilio_catalog_preview)
                    if not self.templates.search_count([('sid', '=', good['sid'])]):
                        self.import_catalog()
                    self.settings.twilio_content_source = 'approvals'
                    self.settings.action_twilio_find_content()
                self.assertTrue(self.templates.search_count([('sid', '=', good['sid'])]))
                self.assertFalse(self.templates.search_count([('sid', '=', self.api.sid)]))
                self.assertIn(self.api.sid, self.settings.twilio_content_matches)

    def test_search_is_read_only_scoped_and_excludes_bodies(self):
        self.settings.write({'twilio_content_name': 'order', 'twilio_content_language': 'en_US',
                             'twilio_content_type': 'twilio/text'})
        for mode, path in (('search', '/v2/Content'), ('approvals', '/v2/ContentAndApprovals'),
                           ('legacy', '/v1/LegacyContent'), ('v1', '/v1/Content')):
            self.settings.twilio_content_source = mode
            self.settings.action_twilio_find_content()
            self.assertIn(self.api.sid, self.settings.twilio_content_matches)
            self.assertNotIn('private', self.settings.twilio_content_matches)
            self.assertEqual(self.api.calls[-1][:2], ('GET', path))
            filters = self.api.calls[-1][3]
            if mode == 'legacy':
                self.assertIn('old_order', self.settings.twilio_content_matches)
            if path.startswith('/v2'):
                self.assertEqual(filters['ContentName'], 'order')
                self.assertEqual(filters['Language'], ['en_US'])
                self.assertEqual(filters['ContentType'], ['twilio/text'])
            else:
                self.assertNotIn('ContentName', filters)
        self.assertFalse(self.templates.search_count([('sid', '=', self.api.sid)]))
        with self.assertRaises(AccessError):
            self.settings.with_user(self.operator).action_twilio_find_content()
        self.api.content['account_sid'] = OTHER
        with self.assertRaises(UserError):
            self.settings.action_twilio_find_content()
        self.settings.account_sid = OTHER
        self.assertFalse(self.settings.twilio_content_matches)
        self.assertFalse(self.api.changes)

    def test_explicit_replacement_keeps_sid_only_if_unsubmitted_and_unchanged(self):
        draft = self.draft(sid=self.api.sid, twilio_account_sid=ACCOUNT)
        draft.body = 'New text'
        self.assertFalse(draft.sid)
        self.assertEqual(draft.twilio_previous_sid, self.api.sid)
        with self.assertRaises(UserError):
            draft.action_twilio_review_content()
        self.settings.twilio_allow_content_updates = True
        with self.assertRaises(AccessError):
            draft.with_user(self.operator).action_twilio_review_content()
        draft.action_twilio_review_content()
        with self.assertRaises(UserError):
            draft.action_twilio_apply_content()
        self.api.content['types'] = {'twilio/text': {'body': 'Changed elsewhere'}}
        with self.assertRaises(UserError):
            self.apply(draft)
        self.api.approval.update(status='received', category='UTILITY')
        with self.assertRaises(ValidationError):
            draft.action_twilio_review_content()
        self.api.approval = {}
        draft.action_twilio_review_content()
        self.assertFalse(self.api.changes)
        self.apply(draft)
        self.assertEqual(draft.sid, self.api.sid)
        self.assertFalse(draft.twilio_previous_sid or draft.twilio_content_revision)
        self.assertEqual(self.api.changes[0][:2], ('PUT', '/v1/Content/' + self.api.sid))
        self.assertEqual(self.api.changes[0][2]['types'], {'twilio/text': {'body': 'New text'}})
        with self.assertRaises(UserError):
            self.apply(draft)

    def test_bid_disabled_by_default_explicitly_checked_and_not_copied(self):
        template = self.draft(status='approved', category='MARKETING', sid=self.api.sid, twilio_account_sid=ACCOUNT)
        self.api.approval.update(category='MARKETING', status='approved', bid_amount=3210)
        template.twilio_bid_amount = 4120
        with self.assertRaises(UserError):
            template.action_twilio_review_content()
        self.settings.twilio_allow_max_pricing = True
        template.action_twilio_review_content()
        self.assertIn('3210 to 4120', template.twilio_content_preview)
        with self.assertRaises(AccessError):
            template.with_user(self.operator).action_twilio_apply_content()
        self.api.approval['category'] = 'UTILITY'
        with self.assertRaises(ValidationError):
            self.apply(template)
        self.api.approval['category'] = 'MARKETING'
        with self.assertRaises(AccessError):
            template.twilio_content_checked -= timedelta(hours=1)
        template.twilio_bid_amount = 4150
        with self.assertRaises(UserError):
            self.apply(template)
        template.action_twilio_review_content()
        self.assertFalse(self.api.changes)
        self.apply(template)
        self.assertEqual(self.api.changes, [('PATCH', '/v1/Content/' + self.api.sid + '/ApprovalRequests/whatsapp',
                                             {'bid_amount': 4150})])
        self.assertFalse(template.twilio_bid_amount)
        clone = template.copy()
        self.assertFalse(clone.twilio_bid_amount or clone.sid or clone.twilio_account_sid or clone.twilio_content_preview)
        self.assertEqual(clone.status, 'unsubmitted')

    def test_replacement_does_not_drop_unknown_variants_after_a_legacy_import(self):
        self.settings.twilio_allow_content_updates = True
        old = self.draft(sid=self.api.sid, twilio_account_sid=ACCOUNT)
        old.body = 'Local edit'
        self.api.content['types']['twilio/card'] = EXAMPLES['twilio/card'][0]
        with self.assertRaisesRegex(ValidationError, 'other representations'):
            old.action_twilio_review_content()
        self.assertFalse(self.api.changes)

    def test_never_replace_rejected_foreign_or_reimported_templates(self):
        self.settings.twilio_allow_content_updates = True
        rejected = self.draft(status='rejected', sid=self.api.sid, twilio_account_sid=ACCOUNT)
        rejected.body = 'New text'
        self.assertFalse(rejected.twilio_previous_sid)
        draft = self.draft(sid=self.api.sid, twilio_account_sid=ACCOUNT)
        draft.body = 'New text'
        with patch.dict(self.api.content, account_sid=OTHER), self.assertRaises(UserError):
            draft.action_twilio_review_content()
        self.draft(sid=self.api.sid, twilio_account_sid=ACCOUNT)
        with self.assertRaises(ValidationError):
            draft.action_twilio_review_content()
        self.assertFalse(self.api.changes)
