from odoo.addons.connect.compat import has_access
import base64
from datetime import timedelta
from unittest.mock import patch

from odoo import fields
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import new_test_user, tagged

from ..models.number_order import INTERNAL, ORDER
from ..models.order_requirement import REQUIREMENT, SENSITIVE
from .common import TelnyxTestCommon


@tagged('post_install', '-at_install')
class TestNumberRequirements(TelnyxTestCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.settings = cls.env['connect.settings'].sudo()
        cls.settings.set_param('telnyx_account_sid', 'org-19')
        cls.settings.set_param('telnyx_allow_orders', True)
        cls.admin = new_test_user(cls.env, login='proof_manager', groups='base.group_user,connect.group_admin')
        cls.employee = new_test_user(cls.env, login='proof_agent', groups='base.group_user,connect.group_user')
        cls.orders = cls.env[ORDER].with_user(cls.admin)
        cls.order = cls.orders._new_order('purchase', 'PL', 'local', 1, {
            'line_ids': [(0, 0, {'phone': '+48225000101'})]})
        cls.file = base64.b64encode(b'%PDF-1.6\nTest input\n%%EOF')
        cls.address = {'business_name': 'Test lab', 'street_address': 'Test street', 'locality': 'Lab',
                       'first_name': 'Example', 'last_name': 'User', 'postal_code': '00000'}

    def setUp(self):
        super().setUp()
        self.kinds = ['textual', 'document', 'address', 'action']
        self.group = {}
        self.posts = []
        self.valid = True
        self.link = False
        self.item = {}
        mock = patch.object(type(self.settings), '_telnyx_api_request', side_effect=self.carrier)
        mock.start()
        self.addCleanup(mock.stop)
        self.order.action_load_requirements()
        self.answer, self.proof, self.location, self.identity = self.order.requirement_ids

    def carrier(self, method, path, payload=None, params=None, **kw):
        if method == 'GET':
            if path == 'regulatory_requirements':
                return {'data': [{'country_code': 'PL', 'phone_number_type': 'local', 'action': 'ordering',
                                  'regulatory_requirements': [
                                      {'name': name, 'field_type': name, 'id': name + '-id'} for name in self.kinds]}]}
            if path == 'whoami':
                return {'data': {'organization_id': 'org-19'}}
            if path in ('documents', 'addresses', 'requirement_groups'):
                key = 'filter[customer_reference]' if path == 'requirement_groups' else 'filter[customer_reference][eq]'
                self.assertEqual(list(params), [key])
                self.assertTrue(params[key])
                return {'data': []}
            if path == 'requirement_groups/group-1':
                return self.group
            if path == 'number_order_phone_numbers/line-1':
                return {'data': self.item}
            if path == 'external_requirements/action-id/sub_number_orders/sub-1':
                return {'data': {'regulatory_requirement_id': 'action-id',
                                 'fields_required': [{'name': 'first_name'}, {'name': 'last_name'}],
                                 'requirement_action': {'value': self.link}}}
            self.fail(path)
        self.posts.append((method, path, payload))
        if path == 'addresses/actions/validate':
            return {'data': {'result': 'valid' if self.valid else 'invalid'}}
        if path in ('addresses', 'documents'):
            return {'data': {'id': 'item-' + path}}
        if path in ('requirement_groups', 'requirement_groups/group-1'):
            self.group.update(payload, id='group-1', status='unapproved')
            return self.group
        if path == 'requirement_groups/group-1/submit_for_approval':
            self.group.update(status='pending-approval')
            return self.group
        if path == 'number_order_phone_numbers/line-1/requirement_group':
            return {}
        if path == 'external_requirements/action-id/sub_number_orders/sub-1':
            self.link = 'https://verify.onfido.com/private-test'
            return {'data': {'requirement_action': {'value': self.link}}}
        self.fail(path)

    def complete(self):
        self.proof.write({'document': self.file, 'filename': 'personal-name.pdf'})
        self.location.write(self.address)
        self.answer.answer = 'restricted example'
        self.proof.action_register()
        self.location.action_register()
        self.order.action_send_group()

    def mark_pending(self):
        self.order._change(state='requirements', carrier_id='purchase-1')
        self.order.line_ids.with_context(telnyx_order_internal=INTERNAL).write({
            'suborder_id': 'sub-1', 'carrier_status': 'pending', 'carrier_id': 'line-1'})

    def test_company_and_user_access(self):
        with self.assertRaises(AccessError):
            self.proof.with_user(self.employee).read(['document'])
        with self.assertRaises(AccessError):
            self.proof.with_user(self.employee).action_register()
        with self.assertRaises(AccessError):
            self.proof.write({'item_ref': 'arbitrary'})
        with self.assertRaises(AccessError):
            self.proof.unlink()
        with self.assertRaises(AccessError):
            self.env[REQUIREMENT].create({'order_id': self.order.id})
        company = self.env['res.company'].create({'name': 'Other proof owner'})
        self.order.sudo()._change(company_id=company.id)
        self.assertFalse(has_access(self.proof, 'read'))
        with self.assertRaises(AccessError):
            self.order.action_load_requirements()
        self.assertFalse(self.posts)

    def test_disabled_copy_and_expired_inputs(self):
        self.proof.write({'document': self.file, 'filename': 'secret.pdf'})
        self.assertEqual(self.proof.filename, 'proof.pdf')
        self.assertFalse(self.env['ir.attachment'].sudo().search_count([
            ('res_model', '=', REQUIREMENT), ('res_id', '=', self.proof.id)]))
        self.settings.set_param('telnyx_allow_orders', False)
        with self.assertRaises(UserError):
            self.proof.action_register()
        self.settings.set_param('telnyx_allow_orders', True)
        self.env['ir.config_parameter'].sudo().set_param('connect.api_url', 'https://clone.example.test')
        with self.assertRaises(UserError):
            self.proof.action_register()
        self.proof._update(expires_at=fields.Datetime.now() - timedelta(seconds=2))
        self.answer.answer = 'unexpired'
        self.proof._expire_inputs()
        self.assertFalse(self.proof.document)
        self.assertEqual(self.answer.answer, 'unexpired')
        self.order.action_erase_inputs()
        self.assertFalse(self.answer.answer)
        self.assertFalse(self.posts)

    def test_registration_error_keeps_original_document_and_address(self):
        self.proof.write({'document': self.file})
        self.location.write(self.address)
        for item, path in ((self.proof, 'documents'), (self.location, 'addresses')):
            replies = [{'data': {'organization_id': 'org-19'}}, {'data': []}]
            if item.kind == 'address':
                replies.append({'data': {'result': 'valid'}})
            replies.append({'data': {'id': 'item', 'customer_reference': item.reference, 'errors': ['denied']}})
            with patch.object(type(self.settings), '_telnyx_api_request', side_effect=replies) as provider:
                with self.assertRaises(UserError):
                    item.action_register()
                self.assertEqual(provider.call_args.args, ('POST', path))
            self.assertFalse(item.item_ref)
        self.assertEqual(self.proof.document, self.file)
        self.assertEqual(self.location.street_address, self.address['street_address'])
        self.assertNotIn('proof', self.order.event_ids.mapped('kind'))

    def test_invalid_inputs_and_bad_address(self):
        for file in (b'malformed!', base64.b64encode(b'<html>'), self.file * 400000):
            with self.assertRaises(ValidationError):
                self.proof.write({'document': file})
        self.location.write(self.address)
        self.valid = False
        with self.assertRaises(UserError):
            self.location.action_register()
        self.assertEqual([row[1] for row in self.posts], ['addresses/actions/validate'])
        self.assertFalse(self.location.item_ref)
        self.assertTrue(self.location.street_address)

    def test_rejection_correction_and_reapply(self):
        self.complete()
        self.assertEqual(self.posts[0][2]['filename'], 'proof.pdf')
        self.assertFalse(any(row[key] for row in self.order.requirement_ids for key in SENSITIVE))
        self.assertEqual(self.order.group_ref, 'group-1')
        self.assertEqual(self.order._submission()[1]['phone_numbers'][0]['requirement_group_id'], 'group-1')
        self.assertEqual(len(self.group['regulatory_requirements']), 3)
        self.order.action_preapprove_group()
        self.group['status'] = 'declined'
        self.group['regulatory_requirements'][0]['status'] = 'declined'
        self.order.action_review_group()
        self.assertEqual(self.answer.review, 'declined')
        with self.assertRaises(UserError):
            self.order._check_requirements(self.settings)
        self.answer.answer = 'corrected response'
        self.order.action_send_group()
        self.assertEqual(self.posts[-1][:2], ('PATCH', 'requirement_groups/group-1'))
        self.assertEqual(self.group['regulatory_requirements'][0]['field_value'], 'corrected response')
        self.assertEqual(self.group['regulatory_requirements'][1]['field_value'], 'item-documents')
        self.group['status'] = 'approved'
        self.mark_pending()
        self.order.action_link_group()
        self.assertEqual(self.posts[-1][2], {'requirement_group_id': 'group-1'})
        self.assertIn('correction', self.order.event_ids.mapped('kind'))
        self.assertNotIn('restricted example', str(self.order.event_ids.read()))

    def test_stale_group_acknowledgement_preserves_corrected_answer(self):
        self.complete()
        self.answer.answer = 'corrected response'
        with patch.object(type(self.settings), '_telnyx_api_request', side_effect=[
                {'data': {'organization_id': 'org-19'}}, self.group, self.group]):
            self.order.action_send_group()
        self.assertTrue(self.answer.dirty)
        self.assertEqual(self.answer.answer, 'corrected response')
        with self.assertRaises(UserError):
            self.order._check_requirements(self.settings)
        self.order.action_send_group()
        self.assertFalse(self.answer.dirty or self.answer.answer)

    def test_group_accepts_equivalent_utc_timestamp(self):
        self.complete()
        self.answer._update(kind='datetime')
        self.answer.date_value = fields.Datetime.to_datetime('2026-03-20 14:00:00')
        self.group['regulatory_requirements'][0]['field_value'] = '2026-03-20T14:00:00+00:00'
        with patch.object(type(self.settings), '_telnyx_api_request', side_effect=[
                {'data': {'organization_id': 'org-19'}}, self.group, self.group]):
            self.order.action_send_group()
        self.assertFalse(self.answer.dirty or self.answer.date_value)

    def test_generated_orders_attach_documents_only_to_pending_numbers(self):
        self.complete()
        self.group['status'] = 'approved'
        self.mark_pending()
        self.order._change(mode='special', quantity=2, carrier_status='ordered', child_refs=['child-1', 'child-2'],
                           line_ids=[(0, 0, {'phone': '+48225000102', 'carrier_status': 'success',
                                            'carrier_id': 'line-2', 'linked_order_id': 'child-2'})])
        self.posts.clear()
        self.order.action_link_group()
        self.assertEqual(self.posts, [('POST', 'number_order_phone_numbers/line-1/requirement_group',
                                       {'requirement_group_id': 'group-1'})])

    def test_external_verification_resolves_the_verified_number_item(self):
        self.mark_pending()
        self.order._change(mode='special', carrier_status='ordered', child_refs=['child-1'])
        self.order.line_ids.with_context(telnyx_order_internal=INTERNAL).write({
            'linked_order_id': 'child-1', 'suborder_id': False})
        expected = {'id': 'line-1', 'order_request_id': 'child-1', 'sub_number_order_id': 'sub-1',
                    'status': 'pending', 'country_code': 'PL', 'phone_number_type': 'local',
                    'phone_number': self.order.line_ids.phone}
        self.identity.write({'first_name': 'Example', 'last_name': 'User'})
        for field in ('id', 'order_request_id', 'phone_number', 'country_code', 'phone_number_type', 'status'):
            self.item = dict(expected, **{field: 'another'})
            with self.assertRaises(UserError):
                self.identity.action_verification()
        self.assertFalse(self.posts)
        self.item = expected
        result = self.identity.action_verification()
        self.assertEqual(result['url'], self.link)
        self.assertEqual(len(self.posts), 1)
        self.assertEqual(self.posts[0][1], 'external_requirements/action-id/sub_number_orders/sub-1')

    def test_external_verification_is_ephemeral(self):
        self.mark_pending()
        self.identity.write({'first_name': 'Example', 'last_name': 'User'})
        result = self.identity.action_verification()
        self.assertEqual(result['url'], self.link)
        self.assertEqual(self.posts[-1][2], {'requirement': {'first_name': 'Example', 'last_name': 'User'}})
        self.assertFalse(self.identity.first_name)
        self.assertEqual(self.identity.action_verification()['url'], self.link)
        self.assertEqual(len(self.posts), 1)
        self.assertNotIn(self.link, str(self.identity.read()))
        self.link = 'https://verify.onfido.com.example.test/private'
        with self.assertRaises(UserError):
            self.identity.action_verification()

    def test_incomplete_requirements_do_not_erase_local_inputs(self):
        self.answer.answer = 'draft'
        for response in ({'data': [], 'errors': ['unavailable']},
                         {'data': [], 'meta': {'page_number': 2}},
                         {'data': [], 'meta': {'total_results': False}},
                         {'data': [], 'meta': {'total_pages': 2}},
                         {'data': [], 'meta': {'total_results': 1}},
                         {'data': [None]}):
            with patch.object(type(self.settings), '_telnyx_api_request', return_value=response):
                with self.assertRaises(UserError):
                    self.order.action_load_requirements()
            self.assertEqual(self.answer.answer, 'draft')
            self.assertFalse(self.answer.obsolete)

    def test_link_checks_all_pending_ids_before_first_post(self):
        self.complete()
        self.mark_pending()
        self.order._change(quantity=2, line_ids=[(0, 0, {
            'phone': '+48225000102', 'carrier_status': 'pending'})])
        self.posts.clear()
        with self.assertRaises(UserError):
            self.order.action_link_group()
        self.assertFalse(self.posts)

    def test_changed_requirements_and_locked_order(self):
        self.answer.answer = 'draft'
        self.kinds.remove('textual')
        with self.assertRaises(UserError):
            self.order._check_requirements(self.settings)
        self.order.action_load_requirements()
        self.assertTrue(self.answer.obsolete)
        self.assertFalse(self.answer.answer)
        self.order._change(state='confirmed')
        with self.assertRaises(UserError):
            self.proof.write({'document': self.file})
        with self.assertRaises(UserError):
            self.order.action_send_group()
        self.assertFalse(self.posts)

    def test_document_lookup_recovers_only_a_complete_exact_match(self):
        self.proof.write({'document': self.file})
        previous = {'customer_reference': self.proof.reference, 'id': 'existing-doc'}
        for response in [
                {'data': [], 'meta': {'page_number': 2}},
                {'data': [previous], 'meta': {'total_pages': 0}},
                {'data': [], 'meta': {'total_pages': 2}},
                {'data': [], 'meta': {'total_results': 1}},
                {'data': [None]}, {'data': [dict(previous, customer_reference='foreign')]},
                {'data': [dict(previous, error='denied')]}, {'data': [previous, previous]}]:
            with patch.object(type(self.settings), '_telnyx_api_request', side_effect=[
                    {'data': {'organization_id': 'org-19'}}, response]) as carrier:
                with self.assertRaises(UserError):
                    self.proof.action_register()
                self.assertEqual(carrier.call_count, 2)
                self.assertTrue(self.proof.document)
        with patch.object(type(self.settings), '_telnyx_api_request', side_effect=[
                {'data': {'organization_id': 'org-19'}}, {'data': [previous]}]) as carrier:
            self.proof.action_register()
            self.assertEqual(carrier.call_args.args, ('GET', 'documents'))
            self.assertEqual(carrier.call_args.kwargs['params'],
                             {'filter[customer_reference][eq]': previous['customer_reference']})
            self.assertEqual(self.proof.item_ref, previous['id'])
            self.assertFalse(self.proof.document)

    def test_carrier_diagnostics_are_redacted(self):
        self.proof.write({'document': self.file})
        with patch.object(type(self.settings), '_telnyx_api_request', side_effect=[
                {'data': {'organization_id': 'org-19'}}, {'data': []}, ValidationError('private payload')]):
            with self.assertRaises(UserError) as error:
                self.proof.action_register()
        self.assertNotIn('private payload', str(error.exception))
        self.assertFalse(self.proof.item_ref)
