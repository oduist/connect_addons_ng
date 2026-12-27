from odoo.addons.connect import compat
import csv
from datetime import timedelta
from io import StringIO
import json
from unittest.mock import patch
from uuid import uuid4

from odoo import fields
from odoo.addons.connect.compat import binary_content
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import HttpCase, new_test_user, tagged

from .audio_common import AudioCommon
from .insights_http import InsightsHTTP
from ..models.twilio_api import TwilioTransport

REPORT = 'connect.twilio.insights.report'


def submit(job):
    job.action_review()
    job.with_context(twilio_review_revision=job.review_revision).action_submit()
    return job


@tagged('at_install', '-post_install')
class TestInsightsReports(AudioCommon):
    def setUp(self):
        super().setUp()
        self.service = InsightsHTTP(self.account, self.leg_sid)
        self.http.side_effect = self.service
        self.reports = self.env[REPORT]
        self.settings.twilio_insights_reports = True

    def _job(self, kind='account', **values):
        return self.reports.create(dict({'name': 'December QA', 'kind': kind, 'approval': 'Approved 241'}, **values))

    def test_operator_and_webhook_have_no_access_or_action(self):
        draft = self._job()
        for user in (self.owner, self.env.ref('connect.user_connect_webhook')):
            for operation in ('read', 'write', 'create', 'unlink'):
                self.assertFalse(compat.has_access(self.reports.with_user(user), operation))
            with self.assertRaises(AccessError):
                draft.with_user(user).action_review()
            with self.assertRaises(AccessError):
                draft.with_user(user).action_refresh()
        with self.assertRaises(AccessError):
            draft.write({'report_id': 'voiceinsights_report_' + 'a' * 26})
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            self.reports.with_context(default_payload='secret').create({'name': 'Forged'})
        self.http.assert_not_called()

    def test_review_binding_disabled_switch_and_expiry(self):
        rec = self._job('inbound')
        rec.action_review()
        old = rec.with_context(twilio_review_revision=rec.review_revision)
        rec.size = 50
        with self.assertRaises(UserError):
            old.action_submit()
        self.settings.twilio_insights_reports = False
        rec.action_review()
        with self.assertRaises(AccessError):
            rec.with_context(twilio_review_revision=rec.review_revision).action_submit()
        self.settings.twilio_insights_reports = True
        with patch.object(fields.Datetime, 'now', return_value=fields.Datetime.now() + timedelta(minutes=17)):
            with self.assertRaises(UserError):
                rec.with_context(twilio_review_revision=rec.review_revision).action_submit()
        self.http.assert_not_called()

    def test_account_report_pending_then_ready_and_cleanup(self):
        job = submit(self._job(filter_text='call_direction=inbound\ncall_type=carrier,sip\ncaller_country_code=US'))
        self.assertEqual(job.state, 'created')
        remote = next(iter(self.service.jobs.values()))
        self.assertEqual(remote['request_meta']['filters'][1]['values'], ['carrier', 'sip'])
        remote['status'] = 'running'
        job.action_refresh()
        self.assertEqual(job.state, 'running')
        self.assertFalse(job.json_file)
        remote['status'] = 'completed'
        job.action_refresh()
        self.assertEqual(job.state, 'ready')
        data = json.loads(binary_content(job.json_file))
        self.assertEqual(data['data']['total_calls'], 324)
        self.assertNotIn('secret', job.payload)
        self.assertFalse(job.csv_file)
        with self.assertRaises(UserError):
            job.kind = 'inbound'
        self.assertFalse(self.env['ir.attachment'].search([('res_model', '=', REPORT), ('res_id', '=', job.id)]))
        with patch.object(fields.Datetime, 'now', return_value=job.expires + timedelta(minutes=1)):
            compat.invalidate_recordset(job, ['json_file'])
            self.assertFalse(job.json_file)
            self.reports._cron_expire_insights()
            self.assertEqual(job.state, 'expired')
            self.assertFalse(job.payload)

    def test_unusual_carrier_name_does_not_block_the_report(self):
        self.service.metrics['KYT'] = {'outbound_carrier_calling': {'blocked_calls_by_carrier': [
            {'country_code': 'US', 'carriers': [{'carrier': 'verizon', 'total_calls': 7},
                                                {'carrier': 'AT&T <a@example.org>', 'total_calls': 3}]}]}}
        job = submit(self._job())
        job.action_refresh()
        self.assertEqual(job.state, 'ready')
        carriers = json.loads(job.payload)['data']['KYT']['outbound_carrier_calling'][
            'blocked_calls_by_carrier'][0]['carriers']
        self.assertEqual([row['carrier'] for row in carriers], ['verizon', 'Other'])
        self.assertEqual(carriers[1]['total_calls'], 3)

    def test_phone_report_empty_then_all_pages_both_directions(self):
        self.service.second_page = True
        for direction in ('inbound', 'outbound'):
            job = submit(self._job(direction, size=6000))
            self.service.empty = True
            job.action_refresh()
            self.assertEqual(job.state, 'empty')
            self.assertFalse(job.json_file)
            self.service.empty = False
            job.action_refresh()
            self.assertEqual(job.state, 'ready')
            self.assertEqual(job.calls, '54')
            self.assertEqual(self.service.requests[-1][3]['PageToken'], 'second')
            data = json.loads(binary_content(job.json_file))
            self.assertEqual(data['type'], direction)
            self.assertEqual([v['total_calls'] for v in data['data']], [42, 12])
            rows = list(csv.reader(StringIO(binary_content(job.csv_file).decode())))
            self.assertEqual(rows[1][0], "'+12025550131")
            self.assertEqual(len(rows), 3)
        self.assertEqual(sum(m == 'POST' for m, *_ in self.service.requests), 2)

    def test_unrelated_or_duplicate_phone_page_is_never_exported(self):
        job = submit(self._job('outbound'))
        self.service.second_page = True
        self.service.meta_url = 'https://insights.twilio.com/v2/Voice/Reports/PhoneNumbers/Inbound/' + job.report_id
        with self.assertRaises(UserError):
            job.action_refresh()
        self.service.meta_url = None
        self.service.extra_phone = self.service.phone
        with self.assertRaises(UserError):
            job.action_refresh()
        self.service.extra_phone = dict(self.service.phone, handle='=1+1')
        with self.assertRaises(UserError):
            job.action_refresh()
        self.assertFalse(job.payload)
        self.assertEqual(job.state, 'created')

    def test_filters_size_and_submission_guard(self):
        for kind, vals in [('account', {'filter_text': 'call_direction=unknown'}),
                           ('account', {'filter_text': 'url=https://example.org'}),
                           ('account', {'filter_text': 'silent=true\nsilent=false'}),
                           ('account', {'start': fields.Datetime.now() + timedelta(days=1)}),
                           ('inbound', {'size': 6001}), ('outbound', {'size': 0})]:
            with self.assertRaises(ValidationError):
                self._job(kind, **vals).action_review()
        self.http.assert_not_called()
        self.service.timeout = True
        job = submit(self._job('inbound'))
        self.assertEqual(job.state, 'uncertain')
        with self.assertRaises(UserError):
            job.action_review()
        with self.assertRaises(UserError):
            job.action_refresh()
        self.assertEqual(self.http.call_count, 1)

    def test_rejected_report_stays_a_draft(self):
        self.service.reject = 400
        job = self._job('inbound')
        with self.assertRaisesRegex(UserError, 'rejected the report .20001.'):
            submit(job)
        self.assertEqual(job.state, 'draft')
        self.service.reject = None
        job.size = 50
        self.assertEqual(submit(job).state, 'created')

    def test_report_id_account_and_filter_must_match(self):
        job = submit(self._job())
        result = next(iter(self.service.jobs.values()))
        for key, value in [('report_id', 'voiceinsights_report_' + 'q' * 26),
                           ('account_sid', 'AC' + uuid4().hex),
                           ('request_meta', dict(result['request_meta'], filters=[{'key': 'silent', 'values': ['true']}]))]:
            with patch.dict(result, {key: value}):
                with self.assertRaises(UserError):
                    job.action_refresh()
            self.assertFalse(job.payload)
        result['status'] = 'completed'
        job.action_refresh()
        self.assertTrue(job.json_file)
        self.settings.account_sid = 'AC' + uuid4().hex
        compat.invalidate_recordset(job)
        self.assertEqual(job.read(['name', 'json_file'])[0]['name'], job.name)
        self.assertFalse(job.json_file)
        with self.assertRaises(ValidationError):
            job.action_refresh()


@tagged('-at_install', 'post_install')
class TestInsightsDownload(HttpCase):
    def test_only_admin_can_download_a_reviewed_job(self):
        settings = self.env['connect.settings'].search([], limit=1)
        account = 'AC' + uuid4().hex
        settings.twilio_auto_sync = False
        settings.write({'account_sid': account, 'twilio_region': 'us1', 'auth_token': uuid4().hex})
        settings.twilio_insights_reports = True
        admin = new_test_user(self.env, login='iv-admin', password='local',
                              groups='base.group_user,connect.group_admin')
        employee = new_test_user(self.env, login='iv-member', password='local',
                                 groups='base.group_user,connect.group_user')
        with patch.object(TwilioTransport, 'request', side_effect=InsightsHTTP(account, 'CA' + uuid4().hex)):
            job = submit(self.env[REPORT].create({'name': 'HTTP access', 'kind': 'outbound', 'approval': 'QA'}))
            job.action_refresh()
        path = '/web/content/%s/%s/csv_file/report.csv?download=true' % (REPORT, job.id)
        self.authenticate(employee.login, 'local')
        reply = self.url_open(path)
        self.assertIn(reply.status_code, (403, 404))
        self.assertNotIn(b'12025550131', reply.content)
        self.authenticate(admin.login, 'local')
        self.assertIn(b'12025550131', self.url_open(path).content)
