from datetime import timedelta
import gzip
import json
from unittest.mock import patch
from urllib.parse import urlsplit
from uuid import uuid4

from odoo.addons.connect.compat import check_access
from odoo import fields
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import HttpCase, new_test_user, tagged

from .common import TwilioTestCommon, fixture_number, response
from ..models import bulk_files, bulk_jobs
from ..models.bulk_export import EXPORT
from ..models.twilio_api import TwilioTransport


DAY = '2026-02-01'
LINK = 'https://test-exports.s3.us-east-1.amazonaws.com/private?X-Amz-Signature=fixture'


def archive(rows):
    return gzip.compress(b''.join(json.dumps(row).encode() + b'\n' for row in rows))


def page(key, items):
    return response({key: items, 'meta': {'key': key, 'page': 0, 'next_page_url': None}})


class ExportHTTP:
    def __init__(self, account, resource='Messages'):
        self.name = resource
        self.row = dict(account_sid=account, sid='SM' + uuid4().hex, status='delivered', body='confidential')
        self.rows = [self.row]
        self.link = LINK
        self.reply_code = 307
        self.job = None
        self.timed_out = self.rejected = False
        self.generated = '2026-02-03T01:10:00Z'
        self.config = dict(resource_type=resource, enabled=False, webhook_url='')
        self.calls = []
        self.changes = []

    def __call__(self, method, url, **kw):
        parsed = urlsplit(url)
        assert parsed.netloc == 'bulkexports.twilio.com' and parsed.path.startswith('/v1/Exports/')
        key = parsed.path.split('/')[3:]
        self.calls.append((method, key))
        data = kw.get('data') or {}
        if method != 'GET':
            self.changes.append((method, key, data))
        if key[0] == 'Jobs':
            if not self.job:
                return response({'code': 20404}, 404)
            assert key[1] == self.job['job_sid']
            if method == 'DELETE':
                self.job = None
                return response(None, 204)
            return response(self.job)
        assert key[0] == self.name
        if len(key) == 1:
            return response({'resource_type': self.name})
        if key[1] == 'Configuration':
            if method == 'POST':
                if self.rejected:
                    return response({'code': 20001, 'message': 'confidential'}, 400)
                assert set(data) == {'Enabled'}
                self.config['enabled'] = str(data['Enabled']).lower() == 'true'
            return response(self.config)
        if key[1] == 'Days':
            if len(key) == 2:
                return page('days', [dict(day=DAY, resource_type=self.name, create_date=self.generated,
                                          size=len(archive(self.rows)), friendly_name='private name')])
            assert key[2] == DAY
            return response({'redirect_to': self.link}, self.reply_code)
        assert key[1] == 'Jobs'
        if method == 'GET':
            return page('jobs', [self.job] if self.job else [])
        assert set(data) == {'FriendlyName', 'StartDay', 'EndDay'}
        if self.rejected:
            return response({'code': 20001, 'message': 'confidential'}, 400)
        self.job = dict(resource_type=self.name, job_sid='JS' + uuid4().hex, friendly_name=data['FriendlyName'],
                        start_day=data['StartDay'], end_day=data['EndDay'], job_queue_position='1',
                        details=[{'status': 'Submitted', 'count': 1, 'days': [DAY]}])
        if self.timed_out:
            raise TimeoutError('confidential')
        return response(self.job, 201)


@tagged('at_install', '-post_install')
class TestBulkExport(TwilioTestCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.settings = cls.env['connect.settings'].search([], limit=1)
        cls.account = 'AC' + uuid4().hex
        cls.settings.write(dict(account_sid=cls.account, auth_token=uuid4().hex, twilio_region='us1'))
        cls.operator = new_test_user(cls.env, login='export-reader', groups='base.group_user,connect.group_user')

    def setUp(self):
        super().setUp()
        self.api = ExportHTTP(self.account)
        self.startPatcher(patch.object(TwilioTransport, 'request', side_effect=self.api))
        self.files = self.startPatcher(patch.object(bulk_files, 'voice_download',
                                                     side_effect=lambda url, limit: archive(self.api.rows)))
        self.report = self._new()

    def _new(self, resource='Messages'):
        return self.env[EXPORT].create(dict(resource=resource, start=DAY, end=DAY))

    def _review(self):
        self.report.action_review()
        return self.report.with_context(twilio_review_revision=self.report.review_revision)

    def test_operator_and_webhook_cannot_access_jobs_or_downloads(self):
        for who in (self.operator, self.env.ref('connect.user_connect_webhook')):
            for right in ('read', 'write', 'create', 'unlink'):
                with self.assertRaises(AccessError):
                    check_access(self.env[EXPORT].with_user(who), right)
            for name in ('action_review', 'action_apply', 'action_status', 'action_files',
                         'action_compare', 'action_download'):
                with self.assertRaises(AccessError):
                    getattr(self.report.with_user(who), name)()
        with self.assertRaises(AccessError):
            self.report.write({'job_sid': 'JS' + uuid4().hex})
        other = self.env[EXPORT].with_context(default_job_sid='fake', default_state='complete').create({})
        self.assertFalse(other.job_sid)
        self.assertEqual(other.state, 'draft')
        self.assertEqual((other.start, other.end), (bulk_jobs.last_day(), bulk_jobs.last_day()))
        self.assertFalse(self.api.calls or self.files.called)

    def test_review_date_limits_flags_and_cancel(self):
        checked = self._review()
        with self.assertRaises(UserError):
            checked.action_apply()
        self.settings.twilio_manage_bulk_exports = True
        self.report.end = bulk_jobs.today() - timedelta(days=1)
        with self.assertRaises(ValidationError):
            self.report.action_review()
        self.report.end = fields.Date.to_date(DAY) + timedelta(days=366)
        self.report.start = fields.Date.to_date(DAY) - timedelta(days=730)
        self.report.end = DAY
        with self.assertRaises(ValidationError):
            self.report.action_review()
        self.report.start = DAY
        with self.assertRaises(UserError):
            checked.action_apply()
        self._review().action_apply()
        self.assertEqual(self.report.state, 'active')
        self.assertEqual(self.report.job_sid, self.api.job['job_sid'])
        self.assertEqual(self.api.job['start_day'], self.api.job['end_day'])
        self.assertNotIn(self.report.name, self.api.job['friendly_name'])
        with self.assertRaises(UserError):
            self._new().action_review()
        with self.assertRaises(UserError):
            self.report.start = DAY
        with self.assertRaises(UserError):
            self.report.unlink()
        self.report.operation = 'cancel'
        self._review().action_apply()
        self.assertEqual(self.report.state, 'canceling')
        self.report.action_status()
        self.assertEqual(self.report.state, 'expired')
        self.assertFalse(self.report.reservation)
        self.assertEqual([x[0] for x in self.api.changes], ['POST', 'DELETE'])

    def test_resource_change_or_completion_after_review(self):
        self.settings.twilio_manage_bulk_exports = True
        self._review().action_apply()
        self.report.operation = 'cancel'
        checked = self._review()
        self.api.job['details'][0]['status'] = 'CompletedEmptyRecords'
        with self.assertRaises(UserError):
            checked.action_apply()
        self.api.job['resource_type'] = 'Calls'
        with self.assertRaises(UserError):
            self.report.action_status()
        self.api.job['resource_type'] = 'Messages'
        self.report.action_status()
        self.assertEqual(self.report.state, 'complete')
        self.assertFalse(self.report.reservation)
        self.assertEqual(len(self.api.changes), 1)
        self.report.unlink()

    def test_daily_editions_without_external_notifications(self):
        self.settings.twilio_manage_bulk_exports = True
        self.report.operation = 'enable'
        self.report.action_status()
        self.assertEqual(self.report.daily, 'off')
        checked = self._review()
        self.api.config['webhook_url'] = 'https://other.invalid/private'
        with self.assertRaises(UserError):
            checked.action_apply()
        self.assertFalse(self.api.changes)
        self.api.config['webhook_url'] = ''
        self._review().action_apply()
        self.assertEqual(self.report.daily, 'on')
        self.report.operation = 'disable'
        self._review().action_apply()
        self.assertEqual(self.report.daily, 'off')
        self.assertFalse(self.report.job_sid)

    def test_rejected_job_releases_the_range(self):
        self.api.rejected = True
        self.settings.twilio_manage_bulk_exports = True
        self._review().action_apply()
        self.assertFalse(self.report.uncertain or self.report.reservation or self.report.job_sid)
        self.assertEqual(self.report.state, 'draft')
        self.assertIn('20001', self.report.result)
        self.api.rejected = False
        self._review().action_apply()
        self.assertTrue(self.report.job_sid)

    def test_rejected_daily_change_is_not_uncertain(self):
        self.settings.twilio_manage_bulk_exports = True
        self.report.operation = 'enable'
        self.api.rejected = True
        reviewed = self._review()
        with self.assertRaisesRegex(UserError, r'rejected the change \(20001\)'):
            reviewed.action_apply()
        self.assertFalse(self.report.uncertain)
        self.api.rejected = False
        self._review().action_apply()
        self.assertEqual(self.report.daily, 'on')

    def test_timeout_discovery_preserves_original_reference(self):
        self.api.timed_out = True
        self.settings.twilio_manage_bulk_exports = True
        self._review().action_apply()
        self.assertTrue(self.report.uncertain)
        self.assertNotIn('confidential', self.report.result)
        with self.assertRaises(UserError):
            self.report.action_review()
        saved = self.api.job
        self.api.job = None
        self.report.action_status()
        self.assertTrue(self.report.uncertain)
        with self.assertRaises(UserError):
            self._new().action_review()
        self.api.job = saved
        self.report.action_status()
        self.assertFalse(self.report.uncertain)
        self.assertEqual(self.report.job_sid, saved['job_sid'])
        self.assertEqual(len(self.api.changes), 1)

    def test_job_status_details_must_be_consistent(self):
        rec = self.report
        part = dict(status='Running', days=[DAY], count=1)
        for details in ([part, part], [dict(part, count=2)], [dict(part, days=['2020-01-01'])],
                        [dict(part, status='http://secret.invalid')], [dict(part, count=-1)]):
            with self.assertRaises(UserError):
                bulk_jobs._details(rec, details)
        self.assertEqual(bulk_jobs._details(rec, [dict(part, status='ERROR_DURING_RUN')])[0], 'active')
        self.assertEqual(bulk_jobs._details(rec, [dict(part, status='Failed')])[0], 'failed')

    def test_files_are_independent_gated_and_not_stored(self):
        self.report.action_files()
        self.assertIn(DAY, self.report.available)
        self.assertNotIn('private name', self.report.available)
        with self.assertRaises(AccessError):
            self.report.action_download()
        self.settings.twilio_read_bulk_files = True
        action = self.report.action_download()
        self.assertNotIn('Signature', action['url'])
        args = action['url'].split('/')[-2:]
        payload, name = self.report._download(*args)
        self.assertEqual(name, 'Messages-' + DAY + '.json.gz')
        self.assertIn(b'confidential', gzip.decompress(payload))
        self.assertNotIn('confidential', str(self.report.read()))
        self.assertFalse(self.env['ir.attachment'].search([('res_model', '=', EXPORT),
                                                          ('res_id', '=', self.report.id)]))
        self.api.generated = '2026-02-04T00:00:00Z'
        with self.assertRaises(UserError):
            self.report._download(*args)
        self.assertEqual(self.files.call_count, 1)
        self.report.file_day = '2026-02-02'
        with self.assertRaises(UserError):
            self.report._download(*args)
        self.settings.write(dict(twilio_manage_bulk_exports=True, account_sid='AC' + uuid4().hex))
        self.assertFalse(self.settings.twilio_manage_bulk_exports or self.settings.twilio_read_bulk_files)
        with self.assertRaises(ValidationError):
            self.report.action_status()

    def test_refresh_keeps_an_available_selected_day(self):
        days = {day: {'size': 20, 'created': day} for day in (DAY, '2026-02-02')}
        with patch.object(bulk_files, 'inventory', side_effect=lambda *args: days):
            self.report.file_day = DAY
            self.report.action_files()
            self.assertEqual(str(self.report.file_day), DAY)
            self.report._save({'comparison': 'Earlier file'})
            days = dict(days, **{DAY: {'size': 21, 'created': '2026-02-03'}})
            self.report.action_files()
            self.assertEqual(str(self.report.file_day), DAY)
            self.assertFalse(self.report.comparison)
            days = {'2026-02-02': days['2026-02-02']}
            self.report.action_files()
            self.assertEqual(str(self.report.file_day), '2026-02-02')

    def test_compare_unique_legs_and_messages_without_touching_status(self):
        self.settings.twilio_read_bulk_files = True
        sid = self.api.row['sid']
        msg = self.env['connect.message'].create(dict(
            message_sid=sid, account_sid=self.account, from_number=fixture_number(96),
            to_number=fixture_number(97), sender_user=self.operator.id, status='sent', message_type='sms'))
        other = dict(self.api.row, sid='SM' + uuid4().hex)
        self.api.rows += [self.api.row, other]
        self.report.action_files()
        self.report.action_compare()
        for value in ('2 unique', '1 repeated', 'Different 1', 'Missing 1', sid):
            self.assertIn(value, self.report.comparison)
        self.assertNotIn('confidential', self.report.comparison)
        self.assertEqual(msg.status, 'sent')
        self.assertFalse(msg.twilio_reported_price)
        self.api.name = 'Calls'
        call_sid = 'CA' + uuid4().hex
        self.api.rows = [dict(sid=call_sid, status='busy', account_sid=self.account)]
        self.env['connect.channel'].create(dict(sid=call_sid, status='busy', twilio_account_sid=self.account))
        self.report.resource = 'Calls'
        self.assertFalse(self.report.comparison or self.report.inventory)
        self.report.action_files()
        self.report.action_compare()
        self.assertIn('Match 1', self.report.comparison)

    def test_disallow_untrusted_downloads_and_invalid_archives(self):
        self.settings.twilio_read_bulk_files = True
        self.report.action_files()
        for link in ('https://example.org/export', 'https://bucket.s3.amazonaws.com/unsigned',
                     LINK.replace('https:', 'http:'), LINK.replace('amazonaws.com', 'amazonaws.com.bad.invalid')):
            self.api.link = link
            with self.assertRaises(UserError):
                self.report.action_compare()
        self.api.link = LINK
        self.api.reply_code = 200
        with self.assertRaises(UserError):
            self.report.action_compare()
        self.files.assert_not_called()
        for bad in (b'plain text', archive([dict(self.api.row, account_sid='AC' + uuid4().hex)]),
                    archive([self.api.row])[:-5], gzip.compress(b'not JSON'),
                    archive([dict(self.api.row, sid='CA' + uuid4().hex)])):
            with self.assertRaises(UserError):
                list(bulk_files.records(bad, 'Messages', self.account))
        with patch.object(bulk_files, 'MAX_TEXT', 30), self.assertRaises(UserError):
            list(bulk_files.records(archive([self.api.row]), 'Messages', self.account))
        with patch.object(bulk_files, 'MAX_FILE', 1), self.assertRaises(UserError):
            self.report.action_compare()
        self.assertFalse(self.report.comparison)

    def test_conference_and_participant_resource_identity(self):
        conf, leg = 'CF' + uuid4().hex, 'CA' + uuid4().hex
        for resource, fields_ in [('Conferences', {'sid': conf}),
                                  ('Participants', {'conference_sid': conf, 'call_sid': leg})]:
            data = archive([dict(fields_, account_sid=self.account)])
            self.assertEqual(len(list(bulk_files.records(data, resource, self.account))), 1)
        bad = archive([dict(account_sid=self.account, call_sid=leg)])
        with self.assertRaises(UserError):
            list(bulk_files.records(bad, 'Participants', self.account))


@tagged('post_install', '-at_install')
class TestPrivateBulkFiles(HttpCase):
    def test_download_binds_to_user_selection_and_current_permission(self):
        account = 'AC' + uuid4().hex
        settings = self.env['connect.settings'].search([], limit=1)
        settings.write(dict(twilio_auto_sync=False, account_sid=account, auth_token='fixture', twilio_region='us1'))
        settings.twilio_read_bulk_files = True
        admin = new_test_user(self.env, login='export-admin', password='local',
                              groups='base.group_user,connect.group_admin')
        operator = new_test_user(self.env, login='export-agent', password='local',
                                 groups='base.group_user,connect.group_user')
        api = ExportHTTP(account)
        with patch.object(TwilioTransport, 'request', side_effect=api), \
                patch.object(bulk_files, 'voice_download', return_value=archive(api.rows)) as downloader:
            rec = self.env[EXPORT].with_user(admin).create(dict(resource='Messages'))
            rec.action_files()
            url = rec.action_download()['url']
            self.authenticate(operator.login, 'local')
            self.assertEqual(self.url_open(url).status_code, 404)
            self.authenticate(admin.login, 'local')
            self.assertEqual(self.url_open(url[:-2] + 'zz').status_code, 404)
            downloader.assert_not_called()
            result = self.url_open(url)
            self.assertEqual(result.status_code, 200)
            self.assertIn('attachment', result.headers['Content-Disposition'])
            self.assertIn('no-store', result.headers['Cache-Control'])
            self.assertNotIn('Location', result.headers)
            self.assertIn(b'confidential', gzip.decompress(result.content))
            settings.twilio_read_bulk_files = False
            self.assertEqual(self.url_open(url).status_code, 404)
            downloader.assert_called_once()
