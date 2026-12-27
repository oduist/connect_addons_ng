from datetime import timedelta
from unittest.mock import patch

from odoo import fields
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import tagged

from ..models.queue_agent import SIGNED_DOMAIN
from .common import TelnyxTestCommon


@tagged('post_install', '-at_install')
class TestTelnyxSupervision(TelnyxTestCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.settings = cls.env['connect.settings'].sudo()
        cls.settings.set_param('telnyx_verify_requests', True)
        cls.settings.set_param('telnyx_account_sid', 'account')
        cls.env['connect.telnyx.texml'].with_context(install_mode=True).create({
            'name': 'Supervision test', 'model': 'connect.telnyx.number', 'method': 'route_call',
            'code_type': 'model_method', 'sid': 'app-supervision'})
        cls.agent = cls._create_web_phone_user('supervised-agent')
        cls.boss = cls._create_web_phone_user('supervisor')
        cls.other = cls._create_web_phone_user('other-supervisor')
        cls._grant_group(cls.agent.user, 'connect.group_user')
        cls._grant_group(cls.boss.user, 'connect.group_reporting')
        cls._grant_group(cls.other.user, 'connect.group_reporting')
        cid = cls.env['connect.telnyx.outgoing_callerid'].create({
            'number': '+12025550024', 'friendly_name': 'Test outgoing number'})
        (cls.boss | cls.other).write({'telnyx_outgoing_callerid': cid.id})
        cls.team = cls.env['connect.telnyx.ring_group'].create({
            'name': 'Sales', 'supervisors': [(4, cls.boss.id)],
            'members': [(0, 0, {'employee': cls.agent.id})]})
        cls.queue = cls.env['connect.telnyx.queue'].create({
            'name': 'Support', 'ring_group': cls.team.id, 'retry': 3, 'ring_time': 7})
        cls.call = cls.env['connect.call'].create({
            'caller': '+12025550025', 'called': '+12025550026', 'direction': 'incoming',
            'status': 'in-progress', 'telnyx_logged': True,
            'routing_company_id': cls.env.company.id, 'called_users': [(4, cls.agent.user.id)],
            'telnyx_group_steps': {str(cls.team.id): {
                'index': 0, 'parallel': False, 'order': cls.team.members.ids}}})
        cls.parent = cls.env['connect.channel'].create({
            'sid': 'v3:customer', 'call': cls.call.id, 'technical_direction': 'inbound',
            'telnyx_capture_verified': True,
            'caller': cls.call.caller, 'called': cls.call.called, 'status': 'in-progress'})
        cls.leg = cls.env['connect.channel'].create({
            'sid': 'v3:answer', 'call': cls.call.id, 'technical_direction': 'inbound',
            'parent_channel': cls.parent.id, 'called_user': cls.agent.user.id, 'telnyx_capture_verified': True,
            'called_pbx_user': cls.agent.id, 'caller': cls.call.caller, 'status': 'in-progress',
            'called': cls.agent._telnyx_credential_uri(cls.agent.telnyx_client_username)})
        cls.audit = cls.env['connect.telnyx.supervision']
        cls.supervisor = cls.audit.with_user(cls.boss.user)
        cls.outside = cls.audit.with_user(cls.other.user)
        cls.operator = cls.audit.with_user(cls.agent.user)

    def setUp(self):
        super().setUp()
        self.api = self.startPatcher(patch.object(type(self.settings), '_telnyx_api_request'))
        self.api.return_value = {'account_sid': 'account', 'sid': 'v3:supervisor', 'status': 'queued'}
        self.env['base'].flush()
        if hasattr(self, 'registry_enter_test_mode'):
            self.registry_enter_test_mode()
        else:
            self.registry.enter_test_mode(self.env.cr)
            self.addCleanup(self.registry.leave_test_mode)

    def _ask(self, mode='monitor'):
        board = self.supervisor.supervision_board()
        self.assertTrue(board['configured'])
        self.assertEqual(len(board['employees']), 1)
        key = board['employees'][0]['key']
        result = self.supervisor.request_supervision(key, mode)
        self.assertEqual(result['state'], 'asking')
        self.assertIn(self.boss.user.name, result['supervisor'])
        self.assertNotIn(self.call.caller, str(result))
        self.assertNotIn(self.leg.sid, str(result))
        self.env['base'].flush()
        return self.audit.browse(result['id'])

    def _answer(self, request, accept=True):
        self.env['base'].flush()
        result = self.operator.answer_supervision(request.id, self.leg.sid, request.mode, accept)
        self.env.cache.invalidate()
        return result

    def test_existing_role_plus_matching_assignment_and_active_company(self):
        with self.assertRaises(AccessError):
            self.operator.supervision_board()
        with self.assertRaises(ValidationError):
            self.team.supervisors = self.agent
        self.assertFalse(self.outside.supervision_board()['employees'])
        key = self.supervisor.supervision_board()['employees'][0]['key']
        with self.assertRaises(AccessError):
            self.outside.request_supervision(key, 'barge')
        for mode in ('', 'default', 123, ['listen']):
            with self.assertRaises(UserError):
                self.supervisor.request_supervision(key, mode)
        self.call.telnyx_group_steps = {str(self.team.id): {'finished': True}}
        self.assertFalse(self.supervisor.supervision_board()['employees'])
        self.call.telnyx_group_steps = False
        self.assertFalse(self.supervisor.supervision_board()['employees'])
        self.call.routing_company_id = self.env['res.company'].create({'name': 'Outside'})
        self.assertFalse(self.supervisor.supervision_board()['employees'])
        self.api.assert_not_called()

    def test_live_answer_requires_one_verified_winner_before_and_during_approval(self):
        self.assertFalse(self.call.answered_user)
        self.parent.telnyx_capture_verified = False
        self.assertFalse(self.supervisor.supervision_board()['employees'])
        self.parent.telnyx_capture_verified = True
        self.call.answered_user = self.other.user
        self.assertFalse(self.supervisor.supervision_board()['employees'])
        self.call.write({'answered_user': self.agent.user.id, 'answered_pbx_user': self.other.id})
        self.assertFalse(self.supervisor.supervision_board()['employees'])
        self.call.answered_pbx_user = self.agent
        sibling = self.env['connect.channel'].create({
            'sid': 'v3:sibling', 'call': self.call.id, 'parent_channel': self.parent.id,
            'technical_direction': 'inbound', 'status': 'ringing', 'caller': self.call.caller,
            'called': 'sip:desk@sip.telnyx.com'})
        request = self._ask()
        sibling.status = 'in-progress'
        self.assertFalse(self._answer(request))
        self.assertEqual(request.state, 'canceled')
        self.assertFalse(self.supervisor.supervision_board()['employees'])
        self.api.assert_not_called()

    def test_queue_requires_its_own_supervisor_and_actual_answer(self):
        self.call.write({'telnyx_queue_id': self.queue.id, 'telnyx_queue_state': 'answered',
                         'telnyx_queue_agent': self.agent.id, 'telnyx_queue_step': {
                             'parent': self.parent.id, 'agents': [self.agent.id], 'answer_sid': self.leg.sid}})
        self.assertFalse(self.supervisor.supervision_board()['employees'])
        self.queue.supervisors = self.other
        self.assertEqual(self.outside.supervision_board()['employees'][0]['route'], self.queue.name)
        self.call.telnyx_queue_step = dict(self.call.telnyx_queue_step, answer_sid='v3:another')
        self.assertFalse(self.outside.supervision_board()['employees'])
        self.api.assert_not_called()

    def test_group_answer_after_queue_exit_uses_only_the_new_offer(self):
        extension = self.env['connect.telnyx.exten'].create({
            'number': '8764', 'dst': f'connect.telnyx.ring_group,{self.team.id}'})
        self.queue.write({'supervisors': [(4, self.other.id)], 'timeout_exten': extension.id,
                          'overflow_exten': extension.id})
        request = {'CallSid': self.parent.sid, 'From': self.call.caller, 'CallStatus': 'in-progress'}
        for state in ('overflow', 'timeout'):
            now = fields.Datetime.now()
            self.call.write({'telnyx_queue_id': self.queue.id, 'telnyx_queue_state': 'waiting',
                             'telnyx_queue_start': now, 'telnyx_queue_deadline': now + timedelta(seconds=60),
                             'telnyx_queue_step': {'parent': self.parent.id, 'agents': []},
                             'telnyx_group_steps': False})
            self.assertIn(self.agent.telnyx_client_username,
                          str(self.queue._route_exit(self.call, state, request)))
            self.assertEqual(self.call.telnyx_queue_state, state)
            self.assertFalse(self.outside.supervision_board()['employees'])
            self.assertEqual(self.supervisor.supervision_board()['employees'][0]['route'], self.team.name)
            self.call.telnyx_group_steps = {str(self.team.id): {
                'index': 0, 'parallel': False, 'order': self.team.members.ids}}
            self.assertFalse(self.supervisor.supervision_board()['employees'])
        self.api.assert_not_called()

    def test_pending_supervision_must_stop_before_a_transfer_or_conference(self):
        request = self._ask()
        with self.assertRaisesRegex(UserError, 'Stop supervision'):
            self.leg._reserve_consultation(False, hosted=True)
        with self.assertRaisesRegex(UserError, 'Stop supervision'):
            self.leg.with_user(self.agent.user)._softphone_forward_telnyx({
                'channel_sid': self.leg.sid, 'number': '123'})
        self.supervisor.stop_supervision(request.id)
        self.assertEqual(request.state, 'canceled')
        self.assertTrue(self.leg._reserve_consultation('123'))
        self.api.assert_not_called()

    def test_only_the_employee_can_consent_and_no_generic_audit_writes(self):
        request = self._ask('whisper')
        self.assertEqual(self.operator.supervision_notice(self.leg.sid)['mode'], 'whisper')
        self.assertFalse(self.outside.supervision_notice(self.leg.sid))
        for service, sid, mode in ((self.supervisor, self.leg.sid, 'whisper'), (self.outside, self.leg.sid, 'whisper'),
                                   (self.operator, self.parent.sid, 'whisper'), (self.operator, self.leg.sid, 'barge')):
            with self.assertRaises(AccessError):
                service.answer_supervision(request.id, sid, mode, True)
        with self.assertRaises(AccessError):
            self.outside.stop_supervision(request.id)
        self.assertEqual(self.supervisor.search([('id', '=', request.id)]), request)
        self.assertFalse(self.outside.search([('id', '=', request.id)]))
        with self.assertRaises(AccessError):
            self.operator.search([])
        with self.assertRaises(AccessError):
            request.with_user(self.boss.user).read(['remote_sid'])
        admin = self.env.ref('base.user_admin')
        self.assertEqual(self.audit.with_user(admin).search([('id', '=', request.id)]), request)
        with self.assertRaises(AccessError):
            request.with_user(admin).write({'state': 'active'})
        with self.assertRaises(AccessError):
            request.with_user(admin).unlink()
        self.assertFalse(self._answer(request, False))
        self.assertEqual(request.state, 'declined')
        with self.assertRaises(AccessError):
            self._answer(request)
        self.api.assert_not_called()

    def test_stale_refused_duplicate_and_revoked_requests_never_dial(self):
        key = self.supervisor.supervision_board()['employees'][0]['key']
        request = self._ask()
        with self.assertRaises(UserError):
            self.supervisor.request_supervision(key, 'whisper')
        request.deadline = fields.Datetime.now() - timedelta(seconds=1)
        self.assertFalse(self._answer(request))
        self.assertEqual(request.state, 'expired')
        request = self._ask()
        self.team.supervisors = False
        self.assertFalse(self._answer(request))
        self.assertEqual(request.state, 'canceled')
        self.team.supervisors = self.boss
        request = self._ask()
        self.leg.status = 'completed'
        self.audit._expire_supervision()
        self.assertEqual(request.state, 'canceled')
        self.api.assert_not_called()

    def test_each_mode_uses_only_the_supervisor_browser_and_correct_leg(self):
        for mode in ('monitor', 'whisper', 'barge'):
            self.api.reset_mock()
            request = self._ask(mode)
            self.api.assert_not_called()
            self.api.return_value = {'sid': 'v3:supervisor', 'account_sid': 'account'}
            self.assertEqual(self._answer(request)['state'], 'joining')
            command = self.api.call_args
            self.assertEqual(command.args, ('POST', 'texml/Accounts/account/Calls'))
            data = command.kwargs['payload']
            self.assertEqual(data['SuperviseCallSid'], self.leg.sid)
            self.assertEqual(data['SupervisingRole'], mode)
            self.assertEqual(data['TimeLimit'], 120)
            self.assertEqual(data['From'], '+12025550024')
            self.assertEqual(data['To'].partition('?')[0], self.boss._telnyx_credential_uri(
                self.boss.telnyx_client_username))
            self.assertNotIn('autoAnswer', str(data))
            self.assertNotIn('StatusCallback', data)
            self.assertEqual(command.kwargs['idempotency_key'], request.reference)
            self.api.return_value = {'sid': 'v3:supervisor', 'account_sid': 'account', 'status': 'in-progress'}
            self.assertEqual(self.supervisor.supervisor_line(request.reference)['state'], 'active')
            self.assertFalse(self.outside.supervisor_line(request.reference))
            self.assertTrue(request.connected_at)
            self.api.return_value = {'sid': 'v3:supervisor', 'account_sid': 'account', 'status': 'completed'}
            self.assertFalse(self.operator.stop_supervision(request.id))
            self.assertEqual(request.state, 'ended')
            self.assertEqual(request.stopped_by, self.agent.user)
            self.assertTrue(self.api.call_args.args[1].endswith('/v3%3Asupervisor'))
            self.assertEqual(self.api.call_args.kwargs['payload'], {'Status': 'completed'})
            self.assertTrue(self.api.call_args.kwargs['form'])

    def test_supervisor_instruction_fetch_does_not_create_an_outbound_call(self):
        request = self._ask()
        self._answer(request)
        account, app, caller = request._configuration(self.boss)
        event = {'Direction': 'outbound-api', 'CallStatus': 'in-progress',
                 'AccountSid': account, 'ConnectionId': app, 'From': caller, 'CallSid': request.remote_sid,
                 'To': self.boss._telnyx_credential_uri(self.boss.telnyx_client_username),
                 'SipHeader_X-Connect-Coach': request.reference}
        service = self.audit.with_user(self.env.ref('connect.user_connect_webhook'))
        self.assertFalse(service._supervisor_application(event))
        signed = service.with_context(telnyx_signed_domain=SIGNED_DOMAIN)
        for changes in [{'Direction': 'inbound'}, {'AccountSid': 'elsewhere'}, {'ConnectionId': 'other'},
                        {'From': '+12025550000'}, {'To': self.leg.called}, {'SipHeader_X-Connect-Coach': ''}]:
            self.assertFalse(signed._supervisor_application(dict(event, **changes)))
        self.assertTrue(signed._supervisor_application(dict(event, CallSid=self.parent.sid)))
        self.assertEqual(request.state, 'joining')
        self.assertEqual(request.remote_sid, 'v3:supervisor')
        router = signed.env['connect.telnyx.number']
        self.assertEqual(router._route_call(event), '<Response/>')
        self.assertEqual(request.state, 'active')
        self.assertTrue(request.connected_at)
        self.assertFalse(self.env['connect.channel'].search([('sid', '=', request.remote_sid)]))
        self.api.return_value = {'sid': request.remote_sid, 'account_sid': account, 'status': 'completed'}
        self.supervisor.stop_supervision(request.id)
        self.assertEqual(router._route_call(event), '<Response/>')
        self.assertEqual(request.state, 'ended')

    def test_unconfirmed_start_or_stop_never_retargets_or_redials(self):
        for result in ({'sid': self.leg.sid}, {'sid': self.parent.sid}, {'status': 'queued'},
                       {'data': {'sid': 'v3:unknown'}, 'errors': ['conflict']},
                       {'data': {'sid': 'v3:unknown', 'error': 'conflict'}},
                       {'sid': 'v3:unknown', 'errors': ['conflict']},
                       {'account_sid': 'foreign', 'sid': 'v3:unknown'}, UserError('Timeout')):
            self.api.reset_mock()
            self.api.side_effect = [result]
            request = self._ask()
            self.assertEqual(self._answer(request)['state'], 'unknown')
            self.assertFalse(request.remote_sid)
            self.assertEqual(self.supervisor.stop_supervision(request.id)['state'], 'ending')
            request.deadline = fields.Datetime.now() - timedelta(seconds=1)
            self.audit._expire_supervision()
            self.assertEqual(request.state, 'unverified')
            self.api.assert_called_once()

    def test_deadline_confirms_a_leg_that_already_ended(self):
        request = self._ask()
        self._answer(request)
        request.deadline = fields.Datetime.now() - timedelta(seconds=1)
        ended = {'sid': request.remote_sid, 'account_sid': 'account', 'status': 'completed'}
        self.api.side_effect = lambda method, *args, **kw: ended if method == 'GET' else {'errors': ['ended']}
        self.audit._expire_supervision()
        self.assertEqual(request.state, 'ended')

    def test_conflicting_stop_and_poll_results_do_not_confirm_disconnect(self):
        request = self._ask()
        self._answer(request)
        self.api.reset_mock()
        self.api.return_value = {'sid': request.remote_sid, 'account_sid': 'account', 'status': 'completed',
                                 'errors': [{'code': 'conflict'}]}
        self.assertEqual(self.supervisor.stop_supervision(request.id)['state'], 'ending')
        self.assertEqual(self.api.call_args.args[0], 'POST')
        request.next_check = False
        self.audit._expire_supervision()
        self.assertIn('GET', [call.args[0] for call in self.api.call_args_list])
        self.assertEqual(request.state, 'ending')
        request.deadline = fields.Datetime.now() - timedelta(seconds=1)
        self.audit._expire_supervision()
        self.assertEqual(request.state, 'unverified')

    def test_revocation_disconnects_only_supervisor_and_requires_confirmation(self):
        request = self._ask()
        self._answer(request)
        self.team.supervisors = False
        self.api.return_value = {'sid': 'v3:customer', 'account_sid': 'account', 'status': 'completed'}
        self.audit._expire_supervision()
        self.assertEqual(request.state, 'ending')
        self.assertTrue(self.api.call_args.args[1].endswith('/v3%3Asupervisor'))
        request.next_check = False
        self.api.return_value = {'sid': 'v3:supervisor', 'account_sid': 'account', 'status': 'completed'}
        self.audit._expire_supervision()
        self.assertEqual(request.state, 'ended')
        self.assertEqual(self.api.call_args.args[0], 'GET')
