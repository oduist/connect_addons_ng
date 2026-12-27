"""Stateful Twilio SDK transport and multi-user conference scenarios."""

from odoo.addons.connect import compat
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import urlsplit
from uuid import uuid4
from xml.etree import ElementTree

from psycopg2.errors import SerializationFailure

from odoo.addons.connect.system_parameters import set_system_param
from odoo import SUPERUSER_ID, release
from odoo.addons.connect.models.call import Call as CoreCall
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import tagged
from twilio.rest import Client

from .common import TwilioTestCommon, response


def key(prefix):
    return prefix + uuid4().hex


def flag(value):
    return str(value).lower() == 'true'


class VoiceTransport:
    """Respond at the HTTP boundary so actual SDK payload names and paths matter."""

    def __init__(self, account):
        self.account = account
        self.sid = key('CF')
        self.name = None
        self.members = {}
        self.sent = []
        self.reject_status = 400
        self.timeout = self.reject = self.reject_hold = self.reject_release = False
        self.done = False
        self.audio = dict(sid=key('RE'), account_sid=account, conference_sid=self.sid, duration='31',
                          status='in-progress', media_url='https://api.twilio.com/recording')

    def participant(self, sid, label, **extra):
        data = dict(call_sid=sid, conference_sid=self.sid, label=label, account_sid=self.account,
                    muted=False, hold=False, coaching=False, end_conference_on_exit=False, status='connected')
        self.members[sid] = dict(data, **extra)
        return self.members[sid]

    def __call__(self, method, url, **kwargs):
        path = urlsplit(url).path.split(self.account + '/')[-1].removesuffix('.json')
        body = kwargs.get('data') or {}
        self.sent.append((method, path, body))
        if path == 'Calls' and method == 'POST':
            return response({'sid': key('CA'), 'account_sid': self.account}, 201)
        if path.startswith('Calls/'):
            return response({'sid': path.split('/')[1], 'account_sid': self.account,
                             'status': body.get('Status', 'ringing')})
        room = dict(sid=self.sid, account_sid=self.account, friendly_name=self.name,
                    status='completed' if self.done else 'in-progress')
        if path == 'Conferences':
            return response({'conferences': [room]})
        if path == 'Recordings/' + self.audio['sid']:
            return response(self.audio)
        path = path.removeprefix('Conferences/' + self.sid)
        if not path:
            if method == 'POST' and body.get('Status') == 'completed':
                room['status'] = 'completed'
                self.done = True
            return response(room)
        if path == '/Participants':
            if method == 'GET':
                return response({'participants': list(self.members.values())})
            if self.timeout:
                raise TimeoutError('no acknowledgement')
            if self.reject:
                return response({'code': 21211, 'message': 'Invalid destination'}, self.reject_status)
            return response(self.participant(
                key('CA'), body['Label'], muted=flag(body.get('Muted')), status='ringing',
                coaching=flag(body.get('Coaching')), call_sid_to_coach=body.get('CallSidToCoach'),
                end_conference_on_exit=flag(body.get('EndConferenceOnExit'))), 201)
        if path.startswith('/Participants/'):
            sid = path.split('/')[-1]
            if sid not in self.members:
                return response({'code': 20404, 'message': 'Participant gone'}, 404)
            if method == 'DELETE':
                del self.members[sid]
                return response(status=204)
            member = self.members[sid]
            if 'Hold' in body and ((flag(body['Hold']) and self.reject_hold)
                                   or (not flag(body['Hold']) and self.reject_release)):
                return response(member)
            for name in ('Hold', 'Muted', 'Coaching'):
                if name in body:
                    member[name.lower()] = flag(body[name])
            if 'CallSidToCoach' in body:
                member['call_sid_to_coach'] = body['CallSidToCoach']
            return response(member)
        if path == '/Recordings':
            return response({'recordings': [self.audio]})
        if path == '/Recordings/' + self.audio['sid']:
            if method == 'DELETE':
                return response(status=204)
            if method == 'POST':
                self.audio.update(status=body['Status'])
            return response(self.audio)
        raise AssertionError('Unexpected SDK request: %s %s' % (method, path))

    def invitations(self):
        return [data for method, path, data in self.sent if method == 'POST' and path.endswith('/Participants')]


class RoomCursor:
    """Run post-commit work in the test transaction."""

    def __init__(self, cr):
        self.cr = cr

    def __enter__(self):
        return self.cr

    def __exit__(self, *exc):
        return False


@tagged('at_install', '-post_install')
class TestConferencePostCommit(TwilioTestCommon):
    def _run(self, lock_errors, method):
        account = key('AC')
        root = self.env['connect.channel'].sudo().create({
            'sid': key('CA'), 'status': 'ringing', 'technical_direction': 'inbound',
            'twilio_account_sid': account, 'called': '+12025550129', 'caller': '+12025550128'})
        self.env['connect.call'].sudo().process_call_event(root)
        room = self.env['connect.twilio.conference'].sudo().create({
            'root_id': root.id, 'customer_id': root.id, 'account_sid': account,
            'call_id': root.call.id, 'caller_id': root.called})
        self.env['base'].flush()
        hooks = []
        with patch.object(self.env.cr, 'postcommit', SimpleNamespace(add=hooks.append)), \
                patch.object(type(self.env.registry), 'cursor', lambda registry: RoomCursor(self.env.cr)), \
                patch.object(type(room), '_lock', side_effect=lock_errors):
            room._after_commit(method)
            hooks[0]()

    def test_conflict_before_the_lock_is_retried(self):
        ran = []

        def work(room):
            ran.append(room.id)

        self._run([SerializationFailure(), None], work)
        self.assertEqual(len(ran), 1)

    def test_work_is_never_replayed_after_the_lock(self):
        ran = []

        def work(room):
            ran.append(room.id)
            raise SerializationFailure()

        with self.assertLogs('odoo.addons.connect_twilio.models.conference', 'WARNING'):
            self._run([None, None], work)
        self.assertEqual(len(ran), 1)


@tagged('at_install', '-post_install')
class TestConference(TwilioTestCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.account = key('AC')
        set_system_param(cls.env, 'connect.api_url', 'https://calls.example.org/')
        cls.settings = cls.env['connect.settings'].sudo()
        cls.settings.invalidate_cache(['api_url'])
        for field, value in {
            'account_sid': cls.account, 'auth_token': 'local_test_token', 'twilio_auto_sync': False,
            'twilio_verify_requests': True, 'twilio_conferences': True, 'twilio_conference_outbound': False,
            'twilio_conference_record': True, 'twilio_conference_supervise': False,
            'twilio_conference_delete_recordings': False, 'twilio_amd': 'off', 'fetch_call_prices': False,
            'twilio_conference_music': 'https://audio.example.org/wait.mp3',
        }.items():
            cls.settings.set_param(field, value)
        cls.rooms = cls.env['connect.twilio.conference'].sudo()
        cls.domain = cls.env['connect.twilio.domain'].with_context(no_twilio_create=True).create({
            'friendly_name': 'Conference test', 'subdomain': 'conferencetest'})
        group_field = 'group_ids' if release.version_info[0] >= 19 else 'groups_id'
        employees = []
        for offset, login in enumerate(('twconfalice', 'twconfbob', 'twconfboss')):
            user = cls._create_connect_user(login, username=login, domain=cls.domain.id,
                client_enabled=offset != 1, sip_enabled=offset == 1, originate_provider='twilio')
            group = 'connect.group_admin' if offset == 2 else 'connect.group_user'
            user.user.write({group_field: [(4, cls.env.ref(group).id)]})
            cls.env['connect.twilio.exten'].create({
                'number': str(8411 + offset), 'model': 'connect.user', 'res_id': user.id})
            employees.append(user)
        cls.alice, cls.bob, cls.boss = employees
        cls.number = cls.env['connect.twilio.number'].create({
            'phone_number': '+12025550129', 'destination': 'user', 'user': cls.alice.id,
            'twilio_conference': True})
        cls.env['connect.twilio.outgoing_callerid'].with_context(skip_validation=True).create({
            'friendly_name': 'Office', 'number': cls.number.phone_number,
            'callerid_type': 'number', 'is_default': True})

    def setUp(self):
        super().setUp()
        self.api = VoiceTransport(self.account)
        self.client = Client(self.account, 'local_test_token')
        self.startPatcher(patch.object(self.client.http_client, 'request', side_effect=self.api))
        self.startPatcher(patch.object(type(self.settings), 'get_client', return_value=self.client))
        self.startPatcher(patch.object(type(self.rooms), '_after_commit',
            lambda room, method, *args: method(room.with_user(SUPERUSER_ID), *args)))
        self.inbound = dict(AccountSid=self.account, CallSid=key('CA'), Caller='+12025550128',
            Called=self.number.phone_number, To=self.number.phone_number, Direction='inbound', CallStatus='ringing')
        self.webhook = self.env.ref('connect.user_connect_webhook')

    def _incoming(self):
        xml = self.number.with_user(self.webhook).route_call(self.inbound)
        self.room = self.rooms.search([('account_sid', '=', self.account)], limit=1)
        self.api.name = self.room.name
        return ElementTree.fromstring(xml).find('Dial/Conference')

    def test_operator_without_a_phone_keeps_the_ordinary_route(self):
        self.alice.write({'client_enabled': False, 'voicemail_enabled': True, 'voicemail_prompt': 'Leave a message.'})
        with self.assertLogs('odoo.addons.connect_twilio.models.number', 'WARNING'):
            xml = self.number.with_user(self.webhook).route_call(self.inbound)
        self.assertIsNotNone(ElementTree.fromstring(str(xml)).find('Record'))
        self.assertFalse(self.rooms.search_count([('account_sid', '=', self.account)]))

    def _event(self, leg, event='participant-join', **extra):
        data = dict(AccountSid=self.account, FriendlyName=self.api.name, ConferenceSid=self.api.sid,
                    CallSid=leg.sid, ParticipantLabel=leg.twilio_label, StatusCallbackEvent=event)
        return self.room._event(dict(data, **extra))

    def _join(self, leg):
        if leg.sid not in self.api.members:
            self.api.participant(leg.sid, leg.twilio_label, end_conference_on_exit=leg == self.room.customer_id)
        self.api.members[leg.sid]['status'] = 'connected'
        self.assertTrue(self._event(leg))

    def _live(self):
        self._incoming()
        self._join(self.room.customer_id)
        self._join(self.room.operator_id)
        self.assertEqual(self.room.state, 'live')
        return self.room.with_user(self.alice.user)

    def test_non_conference_forwards_provider_time_and_error(self):
        calls = self.env['connect.call']
        leg = self.env['connect.channel'].create(dict(
            sid=key('ordinary-'), status='ringing', caller='+12025550144', called='+12025550146'))
        started = datetime(2025, 1, 25, 23, 59, 57)
        error = {'error_code': 'test'}
        with patch.object(CoreCall, 'process_call_event', return_value=42) as handler:
            self.assertEqual(calls.process_call_event(leg, error, started_at=started), 42)
            handler.assert_called_once_with(leg, error, started_at=started)
        # A core predating provider timestamps still accepts the original call.
        options = {'started_at': started} if 'started_at' in calls._fields else {}
        call_id = calls.process_call_event(leg, **options)
        self.assertTrue(call_id)
        self.assertEqual(leg.call.id, call_id)
        if options:
            self.assertEqual(leg.call.started_at, started)

    def test_conference_leg_keeps_original_call_and_time(self):
        self._live()
        call = self.room.call_id
        started = call.started_at if 'started_at' in call._fields else None
        leg = self.room.operator_id
        with patch.object(CoreCall, 'process_call_event') as handler:
            result = self.env['connect.call'].process_call_event(leg, started_at=datetime(2024, 1, 1))
            handler.assert_not_called()
        self.assertEqual(result, call.id)
        self.assertEqual(leg.call, call)
        if 'started_at' in call._fields:
            self.assertEqual(call.started_at, started)

    def test_incoming_and_duplicate_root(self):
        xml = self._incoming()
        self.assertEqual(xml.text, self.room.name)
        self.assertNotIn(self.inbound['Caller'], xml.text)
        self.assertEqual(xml.get('startConferenceOnEnter'), 'false')
        self.assertEqual(xml.get('endConferenceOnExit'), 'true')
        self.assertEqual(xml.get('record'), 'record-from-start')
        self.assertEqual(xml.get('waitUrl'), 'https://audio.example.org/wait.mp3')
        self.assertIn('/event#', xml.get('statusCallback'))
        self.assertIn('/recording#', xml.get('recordingStatusCallback'))
        self.assertEqual(self._incoming().text, xml.text)
        self._join(self.room.customer_id)
        self.assertTrue(self._event(self.room.customer_id))
        self.assertEqual(len(self.api.invitations()), 1)
        self.assertEqual(self.api.invitations()[0]['To'], 'client:' + self.alice.get_client_identity())
        self.assertFalse(compat.has_access(self.room.with_user(self.alice.user), 'read'))
        self._join(self.room.operator_id)
        self.assertFalse(self.room.call_id.twilio_control)
        self.assertEqual(len(self.room.call_id.channels), 2)
        self.assertEqual(self.room.call_id.direction, 'incoming')
        self.assertEqual(self.room.call_id.answered_user, self.alice.user)

    def test_participant_rules_and_caller_scope(self):
        alice = self._live()
        other = self.room.with_user(self.bob.user)
        self.assertTrue(compat.has_access(alice, 'read'))
        self.assertTrue(alice.is_operator)
        self.assertFalse(compat.has_access(other, 'read'))
        self.assertFalse(other.search([('id', '=', self.room.id)]))
        for op in ('write', 'create', 'unlink'):
            self.assertFalse(compat.has_access(alice, op))
            self.assertTrue(compat.has_access(self.room.with_user(self.boss.user), op))
        with self.assertRaises(AccessError):
            alice.read(['account_sid'])
        with self.assertRaises(AccessError):
            other.action_hold()
        with self.assertRaises(AccessError):
            alice.action_listen()
        self.assertEqual(self.room.call_id.with_user(self.alice.user).action_open_twilio_conference()['res_id'],
                         self.room.id)
        self.assertFalse(self._event(self.room.customer_id, AccountSid=key('AC')))
        self.assertFalse(self._event(self.room.customer_id, ConferenceSid=key('CF')))
        self.assertFalse(self._event(self.room.customer_id, CallSid=key('CA')))
        self.assertFalse(self._event(self.room.customer_id, FriendlyName='wrong'))
        self.settings.set_param('account_sid', key('AC'))
        with self.assertRaises(UserError):
            alice.action_hold()

    def test_admin_can_reconcile_and_close_without_participating(self):
        self._live()
        admin = self.room.with_user(self.boss.user)
        admin.action_refresh()
        self.assertTrue(admin.last_check)
        with self.assertRaises(AccessError):
            admin.action_hold()
        admin.action_end()
        self.assertEqual(self.room.state, 'completed')

    def test_route_switch_is_local_with_auto_sync(self):
        self.settings.set_param('twilio_auto_sync', True)
        self.number.twilio_conference = False
        self.number.twilio_conference = True
        self.assertFalse(self.api.sent)

    def test_only_own_mute_and_safe_hold(self):
        alice = self._live()
        alice.action_mute()
        alice.action_mute()
        self.assertTrue(self.api.members[self.room.operator_id.sid]['muted'])
        self.assertFalse(self.api.members[self.room.customer_id.sid]['muted'])
        alice.action_unmute()
        alice.action_hold()
        self.assertEqual(self.room.state, 'held')
        self.assertEqual(self.api.sent[-1][2]['HoldUrl'], 'https://audio.example.org/wait.mp3')
        alice.action_resume()
        self.assertEqual(self.room.state, 'live')
        self.api.members.pop(self.room.operator_id.sid)
        with self.assertRaises(UserError):
            alice.action_hold()

    def test_hold_must_be_confirmed_and_target_internal(self):
        alice = self._live()
        for target in ('8411', '999', '+12025550199', 'sip:example', '8412?transfer=true'):
            with self.assertRaises(ValidationError):
                alice.action_consult(target)
        self.api.reject_hold = True
        with self.assertRaises(UserError), self.env.cr.savepoint():
            alice.action_consult('8412')
        self.assertFalse(self.room.consult_id)
        self.assertEqual(len(self.api.invitations()), 1)

    def test_consult_busy_and_delayed_join(self):
        alice = self._live()
        alice.action_consult('8412')
        leg = self.room.consult_id
        self.assertTrue(self.api.members[self.room.customer_id.sid]['hold'])
        self.assertEqual(self.api.invitations()[-1]['To'], 'sip:' + self.bob.uri)
        with self.assertRaises(UserError):
            alice.action_transfer()
        with self.assertRaises(UserError):
            alice.action_resume()
        self.api.members.pop(leg.sid)
        status = dict(AccountSid=self.account, CallSid=leg.sid, CallStatus='busy', SequenceNumber='1')
        self.assertTrue(self.room._leg_status(leg, status))
        self.assertEqual(self.room.state, 'live')
        self.assertFalse(self.room.consult_id)
        self.assertFalse(self.api.members[self.room.customer_id.sid]['hold'])
        self._event(leg)
        self.room._leg_status(leg, dict(status, CallStatus='ringing', SequenceNumber='0'))
        self.assertFalse(compat.has_access(self.room.with_user(self.bob.user), 'read'))

    def test_unexpected_release_rechecks_hold_or_cancels(self):
        alice = self._live()
        alice.action_consult('8412')
        consultant = self.room.consult_id
        self._join(consultant)
        customer = self.room.customer_id
        self._event(customer, Hold='false')
        self.assertTrue(customer.twilio_hold)
        self.api.members[customer.sid]['hold'] = False
        self._event(customer, 'participant-unhold', Hold='false', SequenceNumber='13')
        self.assertTrue(self.api.members[customer.sid]['hold'])
        self.assertEqual(self.room.state, 'consulting')
        self.assertTrue(self.room.issue)
        self.api.reject_hold = True
        self.api.members[customer.sid]['hold'] = False
        self._event(customer, 'participant-unhold', Hold='false', SequenceNumber='14')
        self.assertNotIn(consultant.sid, self.api.members)
        self.assertFalse(self.room.consult_id)
        self.assertFalse(compat.has_access(self.room.with_user(self.bob.user), 'read'))
        self.assertEqual(self.room.state, 'live')
        self.assertFalse(self.room.issue)

    def test_abandoned_call_stops_the_ringing_operator(self):
        self._incoming()
        self._join(self.room.customer_id)
        agent = self.room.operator_id
        self.assertTrue(self._event(self.room.customer_id, 'conference-end'))
        self.assertEqual(self.room.state, 'completed')
        canceled = [path for method, path, body in self.api.sent
                    if method == 'POST' and body.get('Status') == 'canceled']
        self.assertEqual(canceled, ['Calls/' + agent.sid])

    def test_late_invitation_is_canceled_after_the_room_ended(self):
        self._incoming()
        self.api.timeout = True
        with self.assertLogs('odoo.addons.connect_twilio.models.conference', 'WARNING'):
            self._join(self.room.customer_id)
        agent, late = self.room.operator_id, key('CA')
        self._event(self.room.customer_id, 'conference-end')
        self.assertFalse(agent.sid)
        self.assertTrue(self.room._leg_status(agent, dict(
            CallSid=late, AccountSid=self.account, CallStatus='ringing')))
        self.assertIn(('POST', 'Calls/' + late, {'Status': 'canceled'}), self.api.sent)

    def test_end_unbridged_waiting_caller_on_agent_busy(self):
        self._incoming()
        self._join(self.room.customer_id)
        agent = self.room.operator_id
        self.api.members.pop(agent.sid)
        with patch.object(type(self.room), '_end', side_effect=UserError('16001')):
            self.room._leg_status(agent, dict(CallSid=agent.sid, AccountSid=self.account, CallStatus='busy'))
        canceled = [path for method, path, body in self.api.sent if method == 'POST' and body.get('Status') == 'canceled']
        self.assertEqual(canceled, ['Calls/' + self.room.customer_id.sid])
        self.assertEqual(self.room.state, 'completed')
        self.assertEqual(self.room.call_id.status, 'busy')

    def test_operator_ends_room_before_the_first_bridge(self):
        self.settings.set_param('twilio_conference_outbound', True)
        self.settings.with_user(self.alice.user).originate_call('+12025550128')
        self.room = self.rooms.search([('account_sid', '=', self.account)], limit=1)
        self.api.name = self.room.name
        self._join(self.room.operator_id)
        customer = self.room.customer_id
        self.assertTrue(customer.sid)
        with patch.object(type(self.room), '_end', side_effect=UserError('16001')):
            self.room.with_user(self.alice.user).action_end()
        self.assertEqual(self.room.state, 'completed')
        ended = {path for method, path, body in self.api.sent
                 if method == 'POST' and body.get('Status') in ('canceled', 'completed')}
        self.assertEqual(ended, {'Calls/' + self.room.operator_id.sid, 'Calls/' + customer.sid})

    def test_failed_end_keeps_a_connected_room(self):
        alice = self._live()
        with patch.object(type(self.room), '_end', side_effect=UserError('timeout')), self.assertRaises(UserError):
            alice.action_end()
        self.assertEqual(self.room.state, 'live')

    def test_outbound_sip_auto_answer(self):
        self.settings.set_param('twilio_conference_outbound', True)
        self.bob.twilio_sip_auto_answer = True
        self.settings.with_user(self.bob.user).originate_call('+12025550128')
        self.assertEqual(self.api.sent[0][2]['To'], 'sip:' + self.bob.uri + '?X-AUTOANSWER=TRUE')

    def test_consult_return_without_transfer(self):
        alice = self._live()
        alice.action_consult('8412')
        leg = self.room.consult_id
        self._join(leg)
        bob = self.room.with_user(self.bob.user)
        self.assertTrue(compat.has_access(bob, 'read'))
        self.assertFalse(bob.is_operator)
        with self.assertRaises(AccessError):
            bob.action_resume()
        self.assertEqual(self.room.state, 'consulting')
        alice.action_cancel_consult()
        self.assertEqual(self.room.state, 'live')
        self.assertNotIn(leg.sid, self.api.members)
        self.assertFalse(compat.has_access(bob, 'read'))
        self.assertTrue(compat.has_access(alice, 'read'))

    def test_transfer_one_history_and_final_registration(self):
        alice = self._live()
        first = self.room.operator_id
        alice.action_consult('8412')
        self._join(self.room.consult_id)
        call = self.room.call_id
        self.assertEqual(alice.action_transfer()['res_id'], call.id)
        self.assertNotIn(first.sid, self.api.members)
        self.assertFalse(compat.has_access(alice, 'read'))
        self.assertTrue(self.room.with_user(self.bob.user).is_operator)
        self.assertEqual(self.room.state, 'live')
        self.assertEqual(call.answered_user, self.bob.user)
        self.assertEqual(call.status, 'in-progress')
        self.assertEqual(len(call.channels), 3)
        self.assertEqual(call.channels.mapped('call'), call)
        self.assertFalse(self.room.root_id.twilio_registered)
        self._event(first, 'participant-leave')
        self.assertFalse(self.room.ended_at)
        self.room.with_user(self.bob.user).action_end()
        self.assertTrue(self.api.done)
        self.assertTrue(self.room.root_id.twilio_registered)
        self.assertFalse(compat.has_access(self.room.with_user(self.bob.user), 'read'))
        self.assertEqual(call.status, 'completed')
        with patch.object(type(call), 'register_call') as register:
            self.assertTrue(self._event(first, 'conference-end'))
            register.assert_not_called()

    def test_uncertain_invite_does_not_expose_consultation(self):
        alice = self._live()
        self.api.timeout = True
        alice.action_consult('8412')
        leg = self.room.consult_id
        self.assertTrue(self.room.issue)
        self.assertFalse(leg.sid)
        self.assertTrue(leg.twilio_dispatched)
        self.room._dial_leg(leg.id)
        self.assertEqual(len(self.api.invitations()), 2)
        self.assertTrue(self.api.members[self.room.customer_id.sid]['hold'])
        late = key('CA')
        self.api.participant(late, leg.twilio_label)
        self.assertTrue(self._event(leg, CallSid=late))
        self.assertEqual(leg.sid, late)
        self.assertEqual(self.room.state, 'consulting')
        self.assertFalse(self._event(leg, CallSid=key('CA')))

    def test_request_timeout_is_not_a_rejection(self):
        alice = self._live()
        self.api.reject, self.api.reject_status = True, 408
        alice.action_consult('8412')
        self.assertTrue(self.room.consult_id.twilio_dispatched)
        self.assertFalse(self.room.consult_id.twilio_left_at)
        self.assertIn('unconfirmed', self.room.issue)

    def test_failed_release_and_foreign_member_remain_held(self):
        alice = self._live()
        alice.action_consult('8412')
        self._join(self.room.consult_id)
        self.api.reject_release = True
        alice.action_transfer()
        self.assertTrue(self.room.issue)
        self.assertEqual(self.room.state, 'held')
        self.api.reject_release = False
        bob = self.room.with_user(self.bob.user)
        self.api.participant(key('CA'), 'unknown')
        with self.assertRaises(UserError):
            bob.action_resume()
        self.assertTrue(self.api.members[self.room.customer_id.sid]['hold'])

    def test_rejected_invite_resumes_customer(self):
        alice = self._live()
        self.api.reject = True
        alice.action_consult('8412')
        self.assertFalse(self.room.consult_id)
        self.assertEqual(self.room.state, 'live')
        self.assertFalse(self.api.members[self.room.customer_id.sid]['hold'])

    def test_supervisor_device_and_modes(self):
        alice = self._live()
        boss = self.room.with_user(self.boss.user)
        with self.assertRaises(AccessError):
            boss.action_listen()
        self.settings.set_param('twilio_conference_supervise', True)
        boss.action_listen()
        self.assertEqual(self.api.invitations()[-1]['To'], 'client:' + self.boss.get_client_identity())
        supervisor = self.room.supervisor_id
        self.assertTrue(self.api.members[supervisor.sid]['muted'])
        self._join(supervisor)
        with self.assertRaises(UserError):
            alice.action_consult('8412')
        boss.action_coach()
        state = self.api.members[supervisor.sid]
        self.assertTrue(state['coaching'])
        self.assertEqual(state['call_sid_to_coach'], self.room.operator_id.sid)
        boss.action_barge()
        self.assertFalse(state['coaching'] or state['muted'])
        boss.action_leave_supervision()
        self.assertNotIn(supervisor.sid, self.api.members)
        self.assertFalse(self.room.supervisor_id)

    def _activate_carrier(self):
        from .byoc_http import CarrierHTTP
        from .test_byoc import activate
        carrier = CarrierHTTP(self.account)
        _, _, sid = carrier.seed_trunk()
        self.settings.set_param('twilio_allow_routing', True)
        self.settings.set_param('twilio_manage_byoc', True)
        with patch.object(self.client.http_client, 'request', side_effect=carrier):
            activate(self.env, sid)
        return sid

    def test_byoc_click_to_call_uses_dial_number_only(self):
        sid = self._activate_carrier()
        self.settings.set_param('twilio_conference_outbound', False)
        self.settings.with_user(self.alice.user).originate_call('+12025550128')
        body = self.api.sent[0][2]
        self.assertNotIn('Byoc', body)
        self.assertIn('byoc="%s"' % sid, body['Twiml'])
        self.assertIn('+12025550128</Number>', body['Twiml'])
        self.assertEqual(self.env['connect.channel'].search_count([('twilio_byoc_sid', '=', sid)]), 1)

    def test_byoc_only_routes_the_external_customer_leg(self):
        sid = self._activate_carrier()
        self.settings.set_param('twilio_conference_outbound', True)
        self.settings.with_user(self.alice.user).originate_call('+12025550128')
        self.room = self.rooms.search([('account_sid', '=', self.account)], limit=1)
        self.api.name = self.room.name
        self.assertNotIn('Byoc', self.api.sent[0][2])
        self._join(self.room.operator_id)
        self.assertEqual(self.api.invitations()[0]['Byoc'], sid)
        call = self.room.call_id.with_user(self.alice.user)
        self.assertTrue(call.twilio_byoc_requested)
        with self.assertRaises(AccessError):
            self.room.customer_id.with_user(self.alice.user).read(['twilio_byoc_sid'])

    def test_click_to_call_after_agent_answer(self):
        self.settings.set_param('twilio_conference_outbound', True)
        self.settings.set_param('twilio_amd', 'Enable')
        self.settings.with_user(self.alice.user).originate_call('+12025550128')
        self.room = self.rooms.search([('account_sid', '=', self.account)], limit=1)
        self.api.name = self.room.name
        self.assertFalse(self.api.invitations())
        self.assertEqual(self.room.root_id, self.room.operator_id)
        self.assertIn('<Conference', self.api.sent[0][2]['Twiml'])
        self._join(self.room.operator_id)
        invite = self.api.invitations()[0]
        self.assertEqual(invite['To'], '+12025550128')
        self.assertEqual(invite['MachineDetection'], 'Enable')
        self._join(self.room.customer_id)
        self.assertEqual(self.room.call_id.direction, 'outgoing')
        self.assertEqual(self.room.call_id.called, '+12025550128')
        self.assertEqual(self.room.customer_id.parent_sid, self.room.root_id.sid)
        self.room.with_user(self.alice.user).action_consult('8412')
        self._join(self.room.consult_id)
        self.room.with_user(self.alice.user).action_transfer()
        self.assertEqual(self.room.call_id.status, 'in-progress')
        self.assertEqual(self.room.call_id.called, '+12025550128')

    def test_recover_by_name_and_ignore_stale_controls(self):
        self._live()
        self.room.sid = False
        leg = self.room.customer_id
        self.api.members[leg.sid]['hold'] = True
        self.room.action_refresh()
        self.assertEqual(self.room.sid, self.api.sid)
        self.assertTrue(leg.twilio_hold)
        self._event(leg, 'participant-hold', Hold='true', SequenceNumber='6')
        self._event(leg, 'participant-unhold', Hold='false', SequenceNumber='5')
        self.assertTrue(leg.twilio_hold)
        self._event(leg, 'participant-leave', SequenceNumber='7')
        self.assertEqual(self.room.state, 'completed')
        self._event(leg, 'participant-join', SequenceNumber='2')
        self.assertEqual(self.room.state, 'completed')

    def _recording(self, status, **changes):
        data = dict(AccountSid=self.account, ConferenceSid=self.api.sid, RecordingSid=self.api.audio['sid'],
                    RecordingStatus=status, RecordingUrl='https://untrusted.example.org/file')
        return self.room._recording_event(dict(data, **changes))

    def test_recording_lifecycle_and_retry(self):
        alice = self._live()
        with self.assertRaises(AccessError):
            alice.action_refresh_recording()
        self.room.action_refresh_recording()
        self.assertEqual(self.room.recording_sid, self.api.audio['sid'])
        self.room.action_pause_recording()
        self.assertEqual(self.api.sent[-1][-1]['PauseBehavior'], 'silence')
        self.assertTrue(self._recording('in-progress'))
        self.assertEqual(self.room.recording_status, 'paused')
        self.room.action_resume_recording()
        self.assertEqual(self.room.recording_status, 'in-progress')
        self.assertFalse(self._recording('completed', ConferenceSid=key('CF')))
        self.assertFalse(self._recording('completed', RecordingSid=key('RE')))
        self.api.audio['status'] = 'completed'
        self.assertTrue(self._recording('completed'))
        self.assertTrue(self._recording('completed'))
        records = self.env['connect.recording'].search([('sid', '=', self.api.audio['sid'])])
        self.assertEqual(records, self.room.recording_id)
        self.assertEqual(records.call, self.room.call_id)
        self.assertEqual(records.channel, self.room.customer_id)
        self.assertEqual(records.media_url, self.api.audio['media_url'])
        self.room.action_end()
        with self.assertRaises(AccessError):
            self.room.action_remove_recording()
        self.settings.set_param('twilio_conference_delete_recordings', True)
        self.room.action_remove_recording()
        self.assertEqual(self.room.recording_status, 'deleted')
        self.assertTrue(records.exists())
        self.assertFalse(records.media_url)
        self.assertTrue(self._recording('completed'))
        self.assertFalse(records.media_url)

    def test_recording_before_conference_start_is_retried(self):
        self._live()
        self.room.sid = False
        self.assertFalse(self._recording('in-progress', AccountSid=key('AC')))
        with self.assertRaises(UserError):
            self._recording('in-progress')
        self.assertFalse(self.room.recording_sid)
        self.room.sid = self.api.sid
        self.assertTrue(self._recording('in-progress'))
        self.assertEqual(self.room.recording_status, 'in-progress')

    def test_external_recording_keeps_its_bucket(self):
        self._live()
        self.settings.set_param('aws_s3_bucket_name', 'connect-conf-test')
        self.settings.set_param('s3_recordings_enabled', True)
        self.settings.set_param('twilio_conference_delete_recordings', True)
        url = 'https://connect-conf-test.s3.eu-west-1.amazonaws.com/private/audio.mp3'
        self.api.audio.update(status='completed', media_url=url)
        self._recording('completed')
        self.room.action_end()
        self.room.action_remove_recording()
        self.assertEqual(self.room.recording_id.media_url, url)
        self.assertEqual(self.room.recording_id.status, 'completed')

    def test_no_unsigned_or_unscoped_conference(self):
        bad = dict(self.inbound, AccountSid=key('AC'))
        with self.assertRaises(ValidationError):
            self.rooms._incoming(self.number, bad)
        with self.assertRaises(AccessError):
            self.rooms.with_user(self.alice.user).sudo()._incoming(self.number, self.inbound)
        self.settings.set_param('twilio_verify_requests', False)
        with self.assertRaises(ValidationError):
            self.rooms._outgoing(self.alice, '+12025550128', self.number.phone_number, False, 'client:a')
        self.assertFalse(self.api.sent)

    def test_nonconference_routing_keeps_normal_dial(self):
        self.number.twilio_conference = False
        xml = self.number.render(request=self.inbound)
        self.assertIn('<Dial', xml)
        self.assertNotIn('Conference', xml)
        self.assertFalse(self.api.sent)
