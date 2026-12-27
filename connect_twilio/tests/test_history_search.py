"""History previews exercise the real 2010 API serializers without importing rows."""

import json
from unittest.mock import patch
from uuid import uuid4

from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import new_test_user, tagged

from ..models.twilio_api import TwilioTransport
from .common import TwilioTestCommon, response

CALLER = '+12025550129'
DESTINATION = '+12025550173'
# The Call and Message 2010 resources return RFC 2822 timestamps in UTC.
DATE = 'Wed, 09 Dec 2026 15:11:12 +0000'


def key(prefix):
    return prefix + uuid4().hex


@tagged('at_install', '-post_install')
class TestHistorySearch(TwilioTestCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.settings = cls.env['connect.settings'].sudo().search([], limit=1)
        cls.account = key('AC')
        cls.settings.set_param('account_sid', cls.account)
        cls.settings.set_param('auth_token', 'fixture')
        cls.agent = new_test_user(cls.env, login='tw_history', groups='base.group_user,connect.group_user')

    def setUp(self):
        super().setUp()
        self.api = self.startPatcher(patch.object(TwilioTransport, 'request'))
        common = {'account_sid': self.account, 'from': CALLER, 'to': DESTINATION, 'direction': 'inbound'}
        self.call = dict(common, sid=key('CA'), status='completed', start_time=DATE, parent_call_sid=key('CA'))
        self.message = dict(common, sid=key('SM'), status='received', date_sent=DATE, body='private')

    def assert_query(self, path, params):
        method, url = self.api.call_args.args
        self.assertEqual(method, 'GET')
        self.assertTrue(url.endswith('/Accounts/%s/%s.json' % (self.account, path)))
        self.assertEqual(self.api.call_args.kwargs['params'], dict(params, PageSize=50))

    def test_call_preview_one_page(self):
        self.api.return_value = response({'calls': [self.call], 'next_page_uri': '/more'})
        self.settings.write({
            'twilio_call_search_from': CALLER, 'twilio_call_search_to': DESTINATION,
            'twilio_call_search_parent': self.call['parent_call_sid'], 'twilio_call_search_status': 'completed',
            'twilio_call_start_since': '2026-12-01', 'twilio_call_start_until': '2026-12-09',
            'twilio_call_end_since': '2026-12-08', 'twilio_call_end_until': '2026-12-10',
        })
        self.settings.action_twilio_search_calls()
        self.api.assert_called_once()
        self.assert_query('Calls', {
            'From': CALLER, 'To': DESTINATION, 'ParentCallSid': self.call['parent_call_sid'], 'Status': 'completed',
            'StartTime>': '2026-12-01', 'StartTime<': '2026-12-09T23:59:59Z', 'EndTime>': '2026-12-08', 'EndTime<': '2026-12-10T23:59:59Z',
        })
        result = self.settings.twilio_call_search_result
        self.assertTrue(json.loads(result)['more'])
        for expected in [self.call['sid'], self.call['parent_call_sid'], '2026-12-09 15:11:12']:
            self.assertIn(expected, result)
        for hidden in [CALLER, DESTINATION, '/more']:
            self.assertNotIn(hidden, result)
        self.assertFalse(self.env['connect.channel'].search([('sid', '=', self.call['sid'])]))

    def test_message_range(self):
        self.api.return_value = response({'messages': [self.message]})
        self.settings.write({
            'twilio_search_to': DESTINATION, 'twilio_search_from': CALLER,
            'twilio_search_since': '2026-12-01', 'twilio_search_until': '2026-12-09',
        })
        self.settings.action_twilio_search_messages()
        self.assert_query('Messages', {
            'From': CALLER, 'To': DESTINATION, 'DateSent>': '2026-12-01', 'DateSent<': '2026-12-09T23:59:59Z',
        })
        result = self.settings.twilio_search_result
        for expected in [self.message['sid'], '2026-12-09 15:11:12', 'received']:
            self.assertIn(expected, result)
        for hidden in [CALLER, DESTINATION, 'private']:
            self.assertNotIn(hidden, result)
        self.assertFalse(self.env['connect.message'].search([('message_sid', '=', self.message['sid'])]))

    def test_exact_days_and_open_bounds(self):
        day = '2026-12-09'
        self.api.return_value = response({'calls': []})
        self.settings.write({
            'twilio_call_start_since': day, 'twilio_call_start_until': day,
            'twilio_call_end_since': day, 'twilio_call_end_until': day,
        })
        self.settings.action_twilio_search_calls()
        self.assert_query('Calls', {'StartTime': day, 'EndTime': day})
        self.assertEqual(json.loads(self.settings.twilio_call_search_result), {'rows': [], 'more': False})
        self.settings.twilio_call_end_since = False
        self.assertFalse(self.settings.twilio_call_search_result)
        self.settings.action_twilio_search_calls()
        self.assert_query('Calls', {'StartTime': day, 'EndTime<': day + 'T23:59:59Z'})
        self.api.return_value = response({'messages': []})
        self.settings.twilio_search_day = day
        self.settings.action_twilio_search_messages()
        self.assert_query('Messages', {'DateSent': day})
        self.assertEqual(json.loads(self.settings.twilio_search_result), {'rows': [], 'more': False})
        self.settings.write({'twilio_search_day': False, 'twilio_search_since': day})
        self.assertFalse(self.settings.twilio_search_result)
        self.assertTrue(self.settings.twilio_call_search_result)
        self.settings.action_twilio_search_messages()
        self.assert_query('Messages', {'DateSent>': day})

    def test_invalid_queries_make_no_request(self):
        a, b = '2026-12-09', '2026-12-10'
        for vals in [{}, {'twilio_call_search_parent': key('SM')}, {'twilio_call_search_from': '   '},
                     {'twilio_call_start_since': b, 'twilio_call_start_until': a},
                     {'twilio_call_start_since': b, 'twilio_call_end_until': a}]:
            with self.assertRaises(ValidationError):
                self.settings.write(vals)
                self.settings.action_twilio_search_calls()
        for vals in [{}, {'twilio_search_day': a, 'twilio_search_since': b},
                     {'twilio_search_since': b, 'twilio_search_until': a}]:
            with self.assertRaises(ValidationError):
                self.settings.write(vals)
                self.settings.action_twilio_search_messages()
        self.api.assert_not_called()

    def test_discard_inconsistent_page(self):
        self.settings.twilio_call_search_parent = self.call['parent_call_sid']
        for values in [{}, {'account_sid': key('AC'), 'sid': key('CA')}, {'sid': key('SM')},
                       {'parent_call_sid': key('CA'), 'sid': key('CA')}, {'status': 'invalid', 'sid': key('CA')}]:
            self.api.return_value = response({'calls': [self.call, dict(self.call, **values)]})
            with self.assertRaises(UserError):
                self.settings.action_twilio_search_calls()
            self.assertFalse(self.settings.twilio_call_search_result)
        self.settings.twilio_search_from = CALLER
        for values in [{}, {'account_sid': key('AC'), 'sid': key('MM')}, {'sid': key('CA')}]:
            self.api.return_value = response({'messages': [self.message, dict(self.message, **values)]})
            with self.assertRaises(UserError):
                self.settings.action_twilio_search_messages()
            self.assertFalse(self.settings.twilio_search_result)

    def test_failed_search_has_no_sensitive_data(self):
        self.settings.twilio_call_search_from = CALLER
        self.api.return_value = response({'code': 20429, 'message': CALLER}, 429)
        with self.assertRaises(UserError) as error:
            self.settings.action_twilio_search_calls()
        self.assertNotIn(CALLER, str(error.exception))
        self.assertFalse(self.settings.twilio_call_search_result)
        self.api.side_effect = TimeoutError(CALLER)
        self.settings.twilio_search_from = CALLER
        with self.assertRaises(UserError) as error:
            self.settings.action_twilio_search_messages()
        self.assertNotIn(CALLER, str(error.exception))
        self.api.assert_called()
        self.assertEqual(self.api.call_count, 2)

    def test_clear_filters_and_sids_on_switch(self):
        for change in [{'account_sid': key('AC')}, {'twilio_region': 'ie1'}]:
            self.settings.write({
                'twilio_call_search_parent': self.call['parent_call_sid'], 'twilio_search_day': '2026-12-09',
                'twilio_recover_message_sid': self.message['sid'], 'twilio_recover_sid': self.call['sid'],
            })
            self.settings.write({'twilio_call_search_result': 'calls', 'twilio_search_result': 'messages'})
            self.settings.write(change)
            for name in self.settings._twilio_empty_history_filters():
                self.assertFalse(self.settings[name], name)

    def test_reject_stale_recovery_selection(self):
        self.settings.write({'twilio_recover_message_sid': self.message['sid'], 'twilio_recover_sid': self.call['sid']})
        for method, sid in [('action_twilio_recover_call', self.call['sid']),
                            ('action_twilio_recover_message', self.message['sid'])]:
            for selection in [[self.account, 'us1', key(sid[:2])], [key('AC'), 'us1', sid], [self.account, 'ie1', sid]]:
                with self.assertRaisesRegex(UserError, 'SID changed'):
                    getattr(self.settings.with_context(twilio_recovery=selection), method)()
        self.api.assert_not_called()

    def test_only_admin(self):
        settings = self.settings.with_user(self.agent)
        for operation in (settings.action_twilio_search_calls, settings.action_twilio_recover_call,
                          settings.action_twilio_search_messages, settings.action_twilio_recover_message):
            with self.assertRaises(AccessError):
                operation()
        self.api.assert_not_called()
