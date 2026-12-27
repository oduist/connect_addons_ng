from odoo.addons.connect import compat
from datetime import timedelta
from unittest.mock import patch

from odoo import fields
from odoo.exceptions import AccessError, UserError
from odoo.tests import new_test_user, tagged

from ..models.number_order import ORDER
from .common import TelnyxTestCommon


@tagged('post_install', '-at_install')
class TestNumberComments(TelnyxTestCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.settings = cls.env['connect.settings'].sudo()
        cls.settings.set_param('telnyx_account_sid', 'org-comments')
        cls.settings.set_param('telnyx_allow_orders', True)
        cls.admin = new_test_user(cls.env, login='case_admin', groups='base.group_user,connect.group_admin')
        cls.staff = new_test_user(cls.env, login='case_staff', groups='base.group_user,connect.group_user')
        cls.order = cls.env[ORDER].with_user(cls.admin)._new_order('special', 'US', 'local', 1, {
            'customer_account': 'org-comments', 'carrier_id': 'advanced-44'})
        cls.order._change(state='submitted')
        cls.order = cls.env[ORDER].with_user(cls.admin).browse(cls.order.id)

    def setUp(self):
        super().setUp()
        self.msg = {'id': 'comment-1', 'comment_record_id': 'advanced-44',
                    'comment_record_type': 'advanced_number_order', 'body': '<b>Carrier update</b>',
                    'commenter_type': 'admin', 'commenter': 'sender@example.test',
                    'created_at': '2026-01-03T08:18:00+02:00'}
        self.rows = [self.msg]
        self.meta = {}
        self.posts = []
        self.failure = False
        self.request = self.startPatcher(patch.object(
            type(self.settings), '_telnyx_api_request', side_effect=self.carrier))

    def carrier(self, method, path, payload=None, params=None, **kw):
        if path == 'whoami':
            self.assertEqual(method, 'GET')
            return {'data': {'organization_id': 'org-comments'}}
        self.assertEqual(path, 'comments')
        if method == 'GET':
            self.assertEqual(params, {'filter[comment_record_type]': 'advanced_number_order',
                                      'filter[comment_record_id]': 'advanced-44'})
            return {'data': self.rows, 'meta': self.meta}
        self.assertEqual(method, 'POST')
        self.assertEqual(payload, {'body': 'Request a status update', 'comment_record_type': 'advanced_number_order',
                                   'comment_record_id': 'advanced-44'})
        self.posts.append(payload)
        if self.failure:
            raise UserError('Untrusted response with private content')
        return {'data': dict(self.msg, id='reply-1', commenter_type='user', body=payload['body'])}

    def send(self, thread, body='Request a status update'):
        args = thread['signature'], thread['when'], body
        self.env['base'].flush()
        if hasattr(self, 'enter_registry_test_mode'):
            with self.enter_registry_test_mode():
                return self.order.send_carrier_reply(*args)
        self.registry.enter_test_mode(self.env.cr)
        try:
            return self.order.send_carrier_reply(*args)
        finally:
            self.registry.leave_test_mode()
            # Nested test cursors in 18 do not invalidate the outer cache.
            compat.invalidate_recordset(self.order)

    def test_company_admin_only_and_no_unrelated_comments(self):
        foreign = self.env['res.company'].create({'name': 'Different request company'})
        for method in ('action_carrier_comments', 'carrier_comments'):
            with self.assertRaises(AccessError):
                getattr(self.order.with_user(self.staff), method)()
        with self.assertRaises(AccessError):
            self.order.with_user(self.staff).send_carrier_reply('fake', 0, 'Unauthorized')
        self.order.sudo()._change(company_id=foreign.id)
        with self.assertRaises(AccessError):
            self.order.carrier_comments()
        self.request.assert_not_called()

    def test_carrier_thread_keeps_only_the_display_fields(self):
        self.order.case_note = 'Local note'
        self.order.action_add_note()
        self.settings.set_param('telnyx_allow_orders', False)
        data = self.order.carrier_comments()
        self.assertFalse(data['signature'])
        self.assertEqual(data['rows'], [{'id': 'comment-1', 'carrier': True,
                                         'time': '2026-01-03 06:18:00 UTC', 'body': self.msg['body']}])
        self.assertNotIn('Local note', str(data))
        self.assertNotIn('sender@example.test', str(data))
        self.assertNotIn('Carrier update', str(self.order.event_ids.read()))
        self.assertFalse(self.posts)

    def test_wrong_or_incomplete_carrier_response_blocks_replies(self):
        for rows, meta in [
                ([dict(self.msg, comment_record_id='other')], {}),
                ([dict(self.msg, comment_record_type='sub_number_order')], {}),
                ([self.msg], {'page_number': 2}), ([self.msg], {'total_pages': 0}),
                ([self.msg, self.msg], {}), ([None], {}), ([], {'total_pages': 2}), ([], {'total_results': 1})]:
            self.rows, self.meta = rows, meta
            with self.assertRaisesRegex(UserError, 'Mission Control'):
                self.order.carrier_comments()
        self.assertFalse(self.posts)

    def test_new_carrier_message_or_changed_account_stops_a_stale_reply(self):
        thread = self.order.carrier_comments()
        for body in ('', ' ', 'x' * 501, 'unexpected\x00'):
            with self.assertRaises(UserError):
                self.send(thread, body)
        self.rows.append(dict(self.msg, id='late'))
        with self.assertRaises(UserError):
            self.send(thread)
        self.rows.pop()
        self.settings.set_param('telnyx_allow_orders', False)
        with self.assertRaises(UserError):
            self.send(thread)
        self.settings.set_param('telnyx_allow_orders', True)
        self.settings.set_param('telnyx_account_sid', 'moved')
        with self.assertRaises(UserError):
            self.send(thread)
        self.assertFalse(self.posts)
        self.assertFalse(self.order.reply_pending_at)

    def test_delivery_survives_repeated_confirmation_without_logging_body(self):
        thread = self.order.carrier_comments()
        self.assertTrue(self.send(thread))
        with self.assertRaises(UserError):
            self.send(thread)
        self.assertEqual(len(self.posts), 1)
        self.assertFalse(self.order.reply_pending_at)
        self.assertEqual(self.order.event_ids.mapped('kind').count('comment_sent'), 1)
        self.assertNotIn('Request a status update', str(self.order.event_ids.read()))
        self.order._change(state='succeeded')
        self.assertFalse(self.order.carrier_comments()['signature'])

    def test_nested_error_is_not_a_carrier_acknowledgement(self):
        thread = self.order.carrier_comments()

        def ambiguous(method, path, **kwargs):
            result = self.carrier(method, path, **kwargs)
            if method == 'POST':
                result['data']['errors'] = ['denied']
            return result

        self.request.side_effect = ambiguous
        self.assertFalse(self.send(thread))
        self.assertTrue(self.order.reply_pending_at)
        self.assertFalse(self.order.carrier_comments()['signature'])
        self.assertNotIn('comment_sent', self.order.event_ids.mapped('kind'))
        with self.assertRaises(UserError):
            self.send(thread)
        self.assertEqual(len(self.posts), 1)

    def test_timeout_keeps_a_claim_until_manual_review(self):
        thread = self.order.carrier_comments()
        self.failure = True
        self.assertFalse(self.send(thread))
        self.assertTrue(self.order.reply_pending_at)
        pending = self.order.carrier_comments()
        self.assertFalse(pending['signature'] or pending['can_review'])
        with self.assertRaises(UserError):
            self.order.acknowledge_carrier_reply(pending['revision'])
        with self.assertRaises(UserError):
            self.send(thread)
        self.order._change(reply_pending_at=fields.Datetime.now() - timedelta(minutes=2))
        with self.assertRaises(AccessError):
            self.order.with_user(self.staff).acknowledge_carrier_reply(pending['revision'])
        self.assertTrue(self.order.acknowledge_carrier_reply(pending['revision']))
        with self.assertRaises(UserError):
            self.send(thread)
        self.assertTrue(self.order.carrier_comments()['signature'])
        self.assertEqual(len(self.posts), 1)
        self.assertNotIn('private content', str(self.order.event_ids.read()))
