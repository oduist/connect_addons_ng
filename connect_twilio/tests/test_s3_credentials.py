from unittest.mock import patch

from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import new_test_user, tagged

from ..models.s3_credentials import NAME, replacement_name
from ..models.twilio_api import TwilioTransport
from .common import TwilioTestCommon, response

ACCOUNT = 'AC' + '1' * 32
OTHER = 'AC' + '2' * 32
OLD = 'CR' + '3' * 32
NEW = 'CR' + '4' * 32
THIRD = 'CR' + '5' * 32
BASE = 'https://accounts.twilio.com/v1/Credentials/AWS'


@tagged('post_install', '-at_install')
class TestS3Credentials(TwilioTestCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.user = new_test_user(cls.env, login='storage_user', groups='base.group_user,connect.group_user')
        cls.manager = new_test_user(cls.env, login='storage_admin', groups='base.group_user,connect.group_admin')
        cls.settings = cls.env['connect.settings'].search([], limit=1)
        cls.settings._bind_aws(False)
        cls.settings.write({'account_sid': ACCOUNT, 'auth_token': 'fixture', 'twilio_region': 'ie1',
                            'twilio_edge': 'dublin', 's3_recordings_enabled': True,
                            'twilio_manage_aws_credentials': True, 'aws_access_key_id': 'KEY',
                            'display_aws_secret_access_key': 'synthetic'})
        cls.settings = cls.settings.with_user(cls.manager)

    def setUp(self):
        super().setUp()
        self.remote = {}
        self.changes = []
        self.failure = None
        self.api = self.startPatcher(patch.object(TwilioTransport, 'request', side_effect=self.http))

    def add(self, sid=OLD, name=NAME):
        self.remote[sid] = {'sid': sid, 'friendly_name': name, 'account_sid': ACCOUNT}

    def http(self, method, url, **kwargs):
        self.assertIn(url, [BASE, BASE + '/' + OLD, BASE + '/' + NEW, BASE + '/' + THIRD])
        self.assertEqual(kwargs['auth'], (ACCOUNT, 'fixture'))
        body = kwargs.get('data') or {}
        sid = url[len(BASE) + 1:]
        error = response({'code': 20003, 'message': 'never expose KEY:synthetic'}, 403)
        if method != 'GET':
            self.changes.append((method, sid))
        if self.failure == (method, sid):
            return error
        if not sid and method == 'GET':
            items = list(self.remote.values())
            more = None
            if len(items) > 1 and not (kwargs.get('params') or {}).get('PageToken'):
                items = items[:1]
                more = BASE + '?Page=1&PageToken=second'
            elif len(items) > 1:
                items = items[1:]
            return response({'credentials': items, 'meta': {'key': 'credentials', 'next_page_url': more}})
        if not sid and method == 'POST':
            self.assertEqual(body['Credentials'], 'KEY:synthetic')
            sid = OLD if body['FriendlyName'] == NAME else NEW
            self.assertNotIn(sid, self.remote)
            self.add(sid, body['FriendlyName'])
            if self.failure == 'lost_create':
                raise TimeoutError('KEY:synthetic')
            return response(self.remote[sid], 201)
        if sid not in self.remote:
            return response({'code': 20404, 'message': 'Missing'}, 404)
        if method == 'GET':
            return response(self.remote[sid])
        if method == 'DELETE':
            del self.remote[sid]
            return response(status=204)
        self.assertEqual(body, {'FriendlyName': NAME})
        self.remote[sid]['friendly_name'] = NAME
        if self.failure == 'lost_rename':
            raise TimeoutError('KEY:synthetic')
        return response(self.remote[sid])

    def prepare(self):
        self.add()
        self.settings.action_create_twilio_aws_credential()
        self.settings.action_recreate_twilio_aws_credential()
        self.assertEqual(self.settings.twilio_aws_credential_sid, OLD)
        self.assertEqual(self.settings.twilio_aws_pending_sid, NEW)
        self.assertEqual(self.changes, [('POST', '')])
        return self.settings.with_context(aws_current=OLD, aws_pending=NEW)

    def test_create_and_verify_sdk(self):
        self.settings.action_create_twilio_aws_credential()
        self.settings.action_create_twilio_aws_credential()
        self.assertEqual(self.settings.twilio_aws_credential_sid, OLD)
        self.assertEqual(self.settings.twilio_aws_credential_account, ACCOUNT)
        self.assertEqual(self.changes, [('POST', '')])

    def test_prepare_does_not_remove_current_and_finish_targets_one_sid(self):
        self.add(THIRD, 'Customer resource')
        current = self.prepare()
        self.assertEqual(self.remote[NEW]['friendly_name'], replacement_name(OLD))
        with self.assertRaises(ValidationError):
            current.action_twilio_finish_aws_rotation()
        current.twilio_aws_confirm_removal = OLD
        with self.assertRaises(ValidationError):
            current.with_context(aws_pending=THIRD).action_twilio_finish_aws_rotation()
        self.assertIn(OLD, self.remote)
        current.action_twilio_finish_aws_rotation()
        self.assertEqual(self.changes, [('POST', ''), ('DELETE', OLD), ('POST', NEW)])
        self.assertEqual(self.remote[NEW]['friendly_name'], NAME)
        self.assertIn(THIRD, self.remote)
        self.assertFalse(current.twilio_aws_pending_sid)
        self.assertFalse(current.twilio_aws_confirm_removal)
        self.assertEqual(current.twilio_aws_credential_sid, NEW)
        with self.assertRaises(ValidationError):
            current.action_twilio_finish_aws_rotation()

    def test_replacement_refusal_preserves_active_sid_and_hides_credentials(self):
        self.add()
        self.settings.action_create_twilio_aws_credential()
        self.failure = ('POST', '')
        with self.assertRaisesRegex(UserError, '20003') as failure:
            self.settings.action_recreate_twilio_aws_credential()
        self.assertNotIn('synthetic', str(failure.exception))
        self.assertEqual(self.settings.twilio_aws_credential_sid, OLD)
        self.assertFalse(self.settings.twilio_aws_pending_sid)
        self.assertEqual(list(self.remote), [OLD])
        self.assertEqual(self.changes, [('POST', '')])

    def test_lost_create_reply_reuses_pending_credential(self):
        self.add()
        self.settings.action_create_twilio_aws_credential()
        self.failure = 'lost_create'
        with self.assertRaisesRegex(UserError, 'TimeoutError') as failure:
            self.settings.action_recreate_twilio_aws_credential()
        self.assertNotIn('synthetic', str(failure.exception))
        self.settings.action_recreate_twilio_aws_credential()
        self.assertEqual(self.settings.twilio_aws_pending_sid, NEW)
        self.assertEqual(self.changes, [('POST', '')])

    def test_incomplete_rename_recovers_without_second_delete(self):
        current = self.prepare()
        current.twilio_aws_confirm_removal = OLD
        self.failure = ('POST', NEW)
        with self.assertRaises(UserError):
            current.action_twilio_finish_aws_rotation()
        self.assertFalse(OLD in self.remote)
        self.assertEqual(self.remote[NEW]['friendly_name'], replacement_name(OLD))
        self.failure = 'lost_rename'
        with self.assertRaises(UserError):
            current.action_twilio_finish_aws_rotation()
        current.action_twilio_finish_aws_rotation()
        self.assertEqual(current.twilio_aws_credential_sid, NEW)
        self.assertEqual(self.changes.count(('DELETE', OLD)), 1)

    def test_duplicate_later_page_and_wrong_account_refused(self):
        self.add()
        self.add(THIRD)
        with self.assertRaisesRegex(ValidationError, 'Several'):
            self.settings.action_create_twilio_aws_credential()
        self.remote.pop(THIRD)
        self.remote[OLD]['account_sid'] = OTHER
        with self.assertRaisesRegex(ValidationError, 'account'):
            self.settings.action_create_twilio_aws_credential()
        self.assertFalse(self.changes)

    def test_changed_candidate_or_unknown_old_cannot_retire(self):
        current = self.prepare()
        current.twilio_aws_confirm_removal = OLD
        self.failure = ('GET', OLD)
        with self.assertRaises(UserError):
            current.action_twilio_finish_aws_rotation()
        self.failure = None
        self.remote[NEW]['account_sid'] = OTHER
        with self.assertRaises(ValidationError):
            current.action_twilio_finish_aws_rotation()
        self.remote[NEW]['account_sid'] = ACCOUNT
        self.add(THIRD, replacement_name(OLD))
        with self.assertRaises(ValidationError):
            current.action_twilio_finish_aws_rotation()
        self.assertEqual(self.changes, [('POST', '')])

    def test_account_switch_requires_explicit_local_reset(self):
        current = self.prepare()
        current.twilio_aws_confirm_removal = OLD
        current.account_sid = OTHER
        self.api.reset_mock()
        with self.assertRaisesRegex(ValidationError, 'another Twilio account'):
            current.action_twilio_finish_aws_rotation()
        current.action_twilio_forget_aws_credential()
        self.api.assert_not_called()
        self.assertFalse(current.twilio_aws_credential_sid)
        self.assertFalse(current.twilio_aws_pending_sid)
        self.assertFalse(current.twilio_aws_credential_account)
        self.assertEqual(set(self.remote), {OLD, NEW})

    def test_no_operator_credentials_or_direct_binding_changes(self):
        user = self.settings.with_user(self.user)
        for key in ('aws_access_key_id', 'aws_secret_access_key', 'display_aws_secret_access_key',
                    'twilio_aws_credential_sid', 'twilio_aws_pending_sid'):
            self.assertFalse(user.get_param(key))
        for method in (user.action_provision_s3_bucket, user.action_create_twilio_aws_credential,
                       user.action_recreate_twilio_aws_credential, user.action_twilio_finish_aws_rotation,
                       user.action_twilio_forget_aws_credential):
            with self.assertRaises(AccessError):
                method()
        with self.assertRaises(AccessError):
            self.settings.with_context(skip_protected_fields=True).write({'twilio_aws_pending_sid': THIRD})
        with self.assertRaises(AccessError):
            self.settings.with_context(default_twilio_aws_credential_sid=THIRD).create({})
        self.settings.twilio_manage_aws_credentials = False
        with self.assertRaises(ValidationError):
            self.settings.action_create_twilio_aws_credential()
        self.api.assert_not_called()

    def test_changed_access_key_needs_a_new_secret(self):
        self.settings.write({'aws_access_key_id': 'NEW', 'display_aws_secret_access_key': '*********'})
        self.assertFalse(self.settings.sudo().aws_secret_access_key)
        with self.assertRaisesRegex(ValidationError, 'secret'):
            self.settings.action_create_twilio_aws_credential()
        self.api.assert_not_called()

    def test_secret_placeholder_and_missing_token(self):
        self.settings.with_context(skip_protected_fields=True).write({'display_aws_secret_access_key': '****'})
        self.assertEqual(self.settings.sudo().aws_secret_access_key, 'synthetic')
        self.settings.display_auth_token = False
        with self.assertRaisesRegex(ValidationError, 'Auth Token'):
            self.settings.action_create_twilio_aws_credential()
        self.api.assert_not_called()
