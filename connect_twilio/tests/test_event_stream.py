from odoo.addons.connect.compat import check_access
from datetime import timedelta
import json
from unittest.mock import patch
from urllib.parse import urlsplit
from uuid import uuid4

from odoo.addons.connect.system_parameters import set_system_param
from odoo import fields
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import new_test_user, tagged

from .common import TwilioTestCommon, fixture_number, response
from ..models.stream_payload import EVENT, INBOUND, MESSAGE, SCHEMAS, STREAM, SUMMARY, TEST, TEST_SCHEMA, TYPES, VOICE
from ..models.twilio_api import TwilioTransport


def page(key, rows):
    return response({key: rows, 'meta': {'key': key, 'page': 0, 'next_page_url': None}})


def delivery(account, sid, kind, **data):
    schema, version = TYPES[kind]
    values = {'accountSid': account, 'messageSid': sid} if kind.startswith('com.twilio.messaging.') else {
        'sid': sid, 'request': {'parameters': {'AccountSid': account}}}
    if kind == SUMMARY:
        values = {'account_sid': account, 'call_sid': sid, 'call_state': 'completed'}
    return dict(id='EZ' + uuid4().hex, specversion='1.0', source='Twilio', type=kind,
                time=fields.Datetime.now().isoformat() + 'Z', dataschema=SCHEMAS + schema + '/' + str(version),
                data=dict(values, **data))


class StreamsHTTP:
    def __init__(self, account):
        self.account = account
        self.sink = self.sub = None
        self.events = {}
        self.posts = []
        self.timeout = self.rejected = False
        self.foreign = False
        self.deprecated = False

    def __call__(self, method, url, **kw):
        parsed = urlsplit(url)
        assert parsed.netloc == 'events.twilio.com' and parsed.path.startswith('/v1/')
        parts = parsed.path.split('/')[2:]
        name = parts[0]
        body = kw.get('data') or {}
        params = kw.get('params') or {}
        if method != 'GET':
            self.posts.append((method, parts, body))
            if self.rejected:
                return response({'code': 20001, 'message': 'do not publish this'}, 400)
        if name == 'Types':
            values = [dict(type=kind, schema_id=meta[0], status='deprecated' if self.deprecated else 'available')
                      for kind, meta in TYPES.items()]
            if len(parts) == 1:
                return page('types', [row for row in values if row['schema_id'] == params['SchemaId']])
            return response(next(row for row in values if row['type'] == parts[1]))
        if name == 'Schemas':
            schema = parts[1]
            latest = next(version for identifier, version in TYPES.values() if schema == identifier)
            if len(parts) == 2:
                return response(dict(id=schema, latest_version=latest))
            items = [dict(id=schema, schema_version=v) for v in range(1, latest + 1)]
            return page('schema_versions', items) if len(parts) == 3 else response(items[int(parts[3]) - 1])
        if name == 'Sinks':
            if len(parts) == 1:
                if method == 'GET':
                    return page('sinks', [self.sink] if self.sink else [])
                assert method == 'POST' and not self.sink
                self.sink = dict(sid='DG' + uuid4().hex, sink_type=body['SinkType'], status='active',
                                 description=body['Description'], sink_configuration=json.loads(body['SinkConfiguration']))
                if self.timeout:
                    raise TimeoutError('do not publish this URL')
                return response(self.sink, 201)
            assert parts[1] == self.sink['sid']
            if parts[-1] == 'Test':
                return response({'result': 'submitted'}, 201)
            if parts[-1] == 'Validate':
                assert body['TestId']
                return response({'result': 'valid'}, 201)
            if method == 'DELETE':
                self.sink = None
                return response(None, 204)
            if method == 'POST':
                self.sink['description'] = body['Description']
            return response(self.sink)
        assert name == 'Subscriptions'
        if len(parts) == 1:
            if method == 'GET':
                assert params['SinkSid'] == self.sink['sid']
                return page('subscriptions', [self.sub] if self.sub else [])
            assert method == 'POST' and not self.sub
            self.sub = dict(sid='DF' + uuid4().hex, account_sid=self.account, sink_sid=body['SinkSid'],
                            description=body['Description'])
            self.events = {row['type']: row['schema_version'] for row in map(json.loads, body['Types'])}
            return response(self.sub, 201)
        assert parts[1] == self.sub['sid']
        if len(parts) == 2:
            if method == 'DELETE':
                self.sub = None
                return response(None, 204)
            if method == 'POST':
                self.sub['description'] = body['Description']
            return response(dict(self.sub, account_sid='AC' + uuid4().hex) if self.foreign else self.sub)
        assert parts[2] == 'SubscribedEvents'

        def item(key):
            return dict(subscription_sid=self.sub['sid'], account_sid=self.account,
                        type=key, schema_version=self.events[key])

        if len(parts) == 3 and method == 'GET':
            return page('types', [item(key) for key in self.events])
        key = parts[3] if len(parts) == 4 else body['Type']
        if method == 'DELETE':
            del self.events[key]
            return response(None, 204)
        if method == 'POST':
            self.events[key] = int(body['SchemaVersion'])
        return response(item(key), 201 if len(parts) == 3 else 200)


@tagged('at_install', '-post_install')
class TestEventStreams(TwilioTestCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.settings = cls.env['connect.settings'].search([], limit=1)
        cls.account = 'AC' + uuid4().hex
        cls.settings.write(dict(account_sid=cls.account, auth_token=uuid4().hex,
                                twilio_region='us1', twilio_verify_requests=True, twilio_signature_mode='token'))
        cls.settings.twilio_manage_event_streams = True
        set_system_param(cls.env, 'connect.api_url', 'https://calls.example.org/')
        cls.settings.invalidate_model(['api_url'])
        cls.operator = new_test_user(cls.env, login='streams-reader', groups='base.group_user,connect.group_user')

    def setUp(self):
        super().setUp()
        self.api = StreamsHTTP(self.account)
        self.startPatcher(patch.object(TwilioTransport, 'request', side_effect=self.api))
        self.rec = self.env[STREAM].create({'enabled': True})
        self.journal = self.env[EVENT]
        self.sid = 'SM' + uuid4().hex
        self.event = delivery(self.account, self.sid, MESSAGE + 'delivered')

    def _accept(self, **vals):
        if vals:
            self.rec.write(vals)
        self.rec.action_review()
        self.assertIn(self.rec._url(), self.rec.review_preview)
        self.rec.with_context(twilio_review_revision=self.rec.review_revision).action_apply()
        self.assertFalse(self.rec.review_revision)
        self.assertFalse(self.rec.uncertain, self.rec.result)

    def _probe(self):
        return dict(id=self.account, specversion='1.0', source='Sink', type=TEST, dataschema=TEST_SCHEMA + '.json',
                    time=fields.Datetime.now().isoformat() + 'Z', data={'test_id': str(uuid4())})

    def _provision(self):
        self._accept()
        self.assertEqual(self.rec.sink_sid, self.api.sink['sid'])
        self._accept()
        self.rec._receive(self._probe())
        test_id = self.rec.test_id
        self._accept()
        self.assertEqual(self.api.posts[-1][2]['TestId'], test_id)
        self._accept(profile='messages')
        self.assertEqual(self.rec.subscription_sid, self.api.sub['sid'])
        self.assertEqual(self.rec.subscribed, self.api.events)
        self.assertIn(INBOUND, self.rec.subscribed)

    def _bind(self):
        self.rec._save(dict(sink_sid='DG' + uuid4().hex, subscription_sid='DF' + uuid4().hex,
                            subscribed={kind: v for kind, (_, v) in TYPES.items()}))

    def _message(self):
        return self.env['connect.message'].create(dict(
            message_sid=self.sid, account_sid=self.account, from_number=fixture_number(96),
            to_number=fixture_number(97), sender_user=self.operator.id, status='sent', message_type='sms'))

    def test_operator_and_webhook_cannot_access_models_or_provision(self):
        for user in (self.operator, self.env.ref('connect.user_connect_webhook')):
            for model in (STREAM, EVENT):
                for right in ('read', 'write', 'create', 'unlink'):
                    with self.assertRaises(AccessError):
                        check_access(self.env[model].with_user(user), right)
            for name in ('action_read', 'action_events', 'action_schemas', 'action_review', 'action_apply'):
                with self.assertRaises(AccessError):
                    getattr(self.rec.with_user(user), name)()
        with self.assertRaises(AccessError):
            self.rec._origin.write({'sink_sid': 'DG' + uuid4().hex})
        other = self.env[STREAM].with_context(default_sink_sid='DG' + uuid4().hex).create({})
        self.assertFalse(other.sink_sid)
        with self.assertRaises(AccessError):
            self.journal.create({})
        self.assertFalse(self.api.posts)

    def test_sink_test_subscription_and_versions(self):
        self._provision()
        self._accept(operation='rename_sink', name='Sales')
        self.assertIn('Sales', self.rec.sink_label)
        self._accept(operation='rename_sub', name='Support')
        self.assertIn('Support', self.rec.subscription_label)
        self._accept(operation='add', selected=VOICE + 'answered', schema_version=1)
        self.rec.action_schemas()
        self.assertIn('v2', self.rec.schema_info)
        self._accept(operation='update', schema_version=2)
        self.assertEqual(self.rec.subscribed[VOICE + 'answered'], 2)
        self.rec.action_read()
        self._accept(operation='remove')
        self.assertNotIn(VOICE + 'answered', self.rec.subscribed)
        self._accept(operation='unsubscribe')
        self.assertFalse(self.rec.subscription_sid)
        self._accept()
        self.assertFalse(self.rec.sink_sid)
        self.assertFalse(self.api.sink)
        self.rec.unlink()

    def test_sink_status_progress_does_not_block_the_next_step(self):
        self._accept()
        self.api.sink['status'] = 'validating'
        self._accept()
        self.rec._receive(self._probe())
        self._accept()
        self.rec.operation = 'subscribe'
        with self.assertRaises(UserError):
            self.rec.action_review()
        self.api.sink['status'] = 'active'
        self._accept()
        self.assertTrue(self.rec.subscription_sid)

    def test_disabled_gate_wrong_version_and_duplicate_confirmation(self):
        self.rec.action_review()
        bound = self.rec.with_context(twilio_review_revision=self.rec.review_revision)
        self.settings.twilio_manage_event_streams = False
        with self.assertRaises(UserError):
            bound.action_apply()
        self.settings.twilio_manage_event_streams = True
        self.rec.name = 'Changed'
        with self.assertRaises(UserError):
            bound.action_apply()
        self.assertFalse(self.api.posts)
        self._accept()
        with self.assertRaises(UserError):
            bound.action_apply()
        self.assertEqual(len(self.api.posts), 1)
        self.rec.operation = 'validate'
        with self.assertRaises(UserError):
            self.rec.action_review()
        self.rec._receive(dict(self._probe(), time='2020-01-01T10:00:00Z'))
        with self.assertRaises(UserError):
            self.rec.action_review()
        self.rec.schema_version = 90
        with self.assertRaises(ValidationError):
            self.rec.action_schemas()
        self.rec.schema_version = 0
        self.api.deprecated = True
        with self.assertRaises(UserError):
            self.rec.action_schemas()

    def test_destination_account_or_membership_drift(self):
        self._provision()
        self.rec.operation = 'unsubscribe'
        self.rec.action_review()
        checked = self.rec.with_context(twilio_review_revision=self.rec.review_revision)
        self.api.events.pop(INBOUND)
        with self.assertRaises(UserError):
            checked.action_apply()
        self.api.foreign = True
        with self.assertRaises(UserError):
            self.rec.action_read()
        self.api.foreign = False
        self.api.sink['sink_configuration']['destination'] = 'https://elsewhere.invalid'
        with self.assertRaises(UserError):
            self.rec.action_read()
        self.assertFalse(any(method == 'DELETE' for method, _, _ in self.api.posts))
        with self.assertRaises(UserError):
            self.rec.unlink()

    def test_rejected_destination_can_be_corrected(self):
        self.api.rejected = True
        self.rec.action_review()
        with self.assertRaisesRegex(UserError, r'rejected the change \(20001\)'):
            self.rec.with_context(twilio_review_revision=self.rec.review_revision).action_apply()
        self.assertFalse(self.rec.uncertain or self.rec.sink_sid)
        self.api.rejected = False
        self._accept()
        self.assertTrue(self.rec.sink_sid)

    def test_timeout_discover_by_marker_do_not_resubmit(self):
        self.api.timeout = True
        self.rec.action_review()
        self.rec.with_context(twilio_review_revision=self.rec.review_revision).action_apply()
        self.assertTrue(self.rec.uncertain)
        self.assertNotIn('URL', self.rec.result)
        with self.assertRaises(UserError):
            self.rec.action_review()
        self.rec.action_read()
        self.assertEqual(self.rec.sink_sid, self.api.sink['sid'])
        self.assertFalse(self.rec.uncertain)
        self.assertEqual(len(self.api.posts), 1)

    def test_repeated_delivery_match_after_commit_and_older_receipt(self):
        self._bind()
        self.rec._receive([self.event, self.event])
        event = self.journal.search([('stream_id', '=', self.rec.id)])
        self.assertEqual(event.outcome, 'missing')
        event.reviewed = True
        msg = self._message()
        self.journal._cron_stream_events()
        self.assertEqual(event.message_id, msg)
        self.assertEqual(event.outcome, 'different')
        self.assertEqual(msg.status, 'sent')
        self.assertIn('Check status', msg.with_user(self.operator).twilio_stream_result)
        msg.status = 'read'
        self.rec._receive(self.event)
        event.action_compare()
        self.assertTrue(event.reviewed)
        self.assertEqual(event.outcome, 'older')
        self.assertEqual(self.journal.search_count([('resource_sid', '=', self.sid)]), 1)
        self.assertEqual(msg.status, 'read')
        with self.assertRaises(AccessError):
            event.with_user(self.operator).action_refresh_record()

    def test_receipt_stream_and_rest_repair_converge_without_duplicating_price(self):
        self._bind()
        msg = self._message()
        self.rec._receive(self.event)
        event = self.journal.search([('stream_id', '=', self.rec.id)])
        self.assertEqual(event.outcome, 'different')
        snapshot = {'account_sid': self.account, 'sid': self.sid, 'to': msg.to_number,
                    'from': msg.from_number, 'direction': 'outbound-api', 'status': 'delivered',
                    'price': '-0.01640', 'price_unit': 'USD', 'num_segments': '2', 'num_media': '0'}
        with patch.object(TwilioTransport, 'request', return_value=response(snapshot)) as get:
            event.action_refresh_record()
            self.assertEqual((msg.status, event.outcome), ('delivered', 'match'))
            self.env['connect.twilio.message.event']._ingest(
                dict(AccountSid=self.account, MessageSid=self.sid, MessageStatus='delivered'), verified=True)
            self.rec._receive(self.event)
            event.action_refresh_record()
            self.assertEqual([call.args[0] for call in get.call_args_list], ['GET', 'GET'])
        self.assertEqual(msg.twilio_reported_price, '-0.01640 USD')
        self.assertEqual(self.env['connect.message'].search([('message_sid', '=', self.sid)]), msg)
        self.assertEqual(self.journal.search([('stream_id', '=', self.rec.id)]), event)
        self.assertNotIn('0.01640', msg.with_user(self.operator).twilio_stream_result)

    def test_terminal_call_and_summary_do_not_create_legs(self):
        self._bind()
        sid = 'CA' + uuid4().hex
        call = self.env['connect.call'].create(dict(caller_user=self.operator.id, status='busy'))
        leg = self.env['connect.channel'].create(dict(sid=sid, call=call.id, status='busy',
                                                       twilio_account_sid=self.account))
        ended = delivery(self.account, sid, VOICE + 'completed', request={'parameters': {}})
        self.rec._receive(ended)
        self.assertIn('ended · Matches', call.with_user(self.operator).twilio_stream_result)
        summary = delivery(self.account, sid, SUMMARY, call_state='busy')
        summary['data'] = json.dumps(summary['data'])
        self.rec._receive(summary)
        self.assertEqual(self.journal.search_count([('outcome', '=', 'match'), ('channel_id', '=', leg.id)]), 2)
        self.assertEqual(leg.status, 'busy')
        self.assertEqual(self.env['connect.channel'].search([('sid', '=', sid)]), leg)
        with self.assertRaises(AccessError):
            self.rec._receive(dict(ended, data={'sid': 'CA' + uuid4().hex}))

    def test_summary_uses_voice_insights_states(self):
        self._bind()
        for state, local in (('noanswer', 'no-answer'), ('fail', 'failed'), ('undialed', 'canceled')):
            sid = 'CA' + uuid4().hex
            call = self.env['connect.call'].create(dict(caller_user=self.operator.id, status=local))
            self.env['connect.channel'].create(dict(sid=sid, call=call.id, status=local,
                                                    twilio_account_sid=self.account))
            self.rec._receive(delivery(self.account, sid, SUMMARY, call_state=state))
            self.assertEqual(self.journal.search([('resource_sid', '=', sid)]).outcome, 'match', state)
        for state in ('unexpected', ['fail'], None):
            with self.assertRaises(ValidationError):
                self.rec._receive(delivery(self.account, 'CA' + uuid4().hex, SUMMARY, call_state=state))

    def test_invalid_batch_has_no_side_effects(self):
        self._bind()
        bad = dict(self.event, data=dict(self.event['data'], accountSid='AC' + uuid4().hex))
        with self.assertRaises(AccessError):
            self.rec._receive([self.event, bad])
        for item in (dict(self.event, dataschema='https://invalid.example.org/1'),
                     dict(self.event, data=dict(self.event['data'], messageStatus='failed')),
                     dict(self.event, time='not a date'), dict(self.event, id='invalid')):
            with self.assertRaises(ValidationError):
                self.rec._receive(item)
        self.rec.enabled = False
        with self.assertRaises(AccessError):
            self.rec._receive(self.event)
        self.assertFalse(self.journal.search([('stream_id', '=', self.rec.id)]))

    def test_gates_reset_on_account_switch(self):
        self._bind()
        self.settings.account_sid = 'AC' + uuid4().hex
        self.assertFalse(self.settings.twilio_manage_event_streams)
        with self.assertRaises(ValidationError):
            self.rec.action_read()
        with self.assertRaises(AccessError):
            self.rec._receive(self.event)

    def test_cleanup_uses_arrival_time(self):
        self._bind()
        self.rec._receive(dict(self.event, time='2020-01-01T10:00:00Z'))
        self.journal._cron_stream_events()
        row = self.journal.search([('resource_sid', '=', self.sid)])
        self.assertTrue(row)
        self.env.cr.execute('UPDATE connect_twilio_stream_event SET received=%s WHERE id=%s',
                            (fields.Datetime.now() - timedelta(days=31), row.id))
        self.journal._cron_stream_events()
        self.assertFalse(row.exists())
