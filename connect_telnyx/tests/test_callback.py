from odoo.addons.connect import compat
from datetime import timedelta

from odoo import fields
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import tagged

from .test_ai_assistant import TelnyxAssistantCommon


@tagged('post_install', '-at_install')
class TestTelnyxCallbacks(TelnyxAssistantCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.employee = cls._create_web_phone_user('callback_operator', originate_provider='telnyx')
        cls.peer = cls._create_web_phone_user('callback_peer', originate_provider='telnyx')
        cls.owner = cls.employee.user
        cls.owner.tz = 'America/New_York'
        cls.assistant.callback_employee = cls.employee
        cls.Callback = cls.env['connect.telnyx.callback']
        cls.number = '+12025550183'
        cls.call = cls.env['connect.call'].create({
            'caller': cls.number, 'called': '+12025550182', 'direction': 'incoming',
            'routing_company_id': cls.env.company.id, 'telnyx_ai_assistant': cls.assistant.id,
        })
        cls.env['connect.channel'].create({
            'sid': 'v3:callback1', 'call': cls.call.id, 'caller': cls.number, 'status': 'in-progress'})
        cls.payload = {'title': 'Workshop callback', 'summary': 'Rear brake',
                       'requested_action': 'Call the customer', 'callback_requested': True}

    def request(self, **kw):
        return self.assistant._execute_tool(
            'register_call_request', dict(self.payload, **kw), call_control_id='v3:callback1')

    def test_callback_operator_and_agenda_lifecycle(self):
        day = fields.Date.today() + timedelta(days=4)
        local = '%sT02:00:00+02:00' % day
        result = self.request(callback_at=local, phone='+12025550199', user_id=self.peer.user.id)
        self.assertTrue(result['callback_assigned'])
        row = self.Callback.search([('source_call_id', '=', self.call.id)])
        self.assertEqual(row.phone, self.number)
        self.assertEqual(row.user_id, self.owner)
        self.assertEqual(row.requested_iso, local)
        self.assertEqual(str(row.requested_at), '%s 00:00:00' % day)
        self.assertEqual(row.deadline, day - timedelta(days=1))
        self.assertEqual(row.state, 'open')
        self.assertIn(row, self.Callback.search([('state', '=', 'open')]))
        agent = self.env['connect.user'].with_user(self.owner)
        agenda = agent.telnyx_agenda()['rows']
        self.assertEqual(len(agenda), 1)
        self.assertEqual(agenda[0]['model'], self.Callback._name)
        self.assertEqual(agenda[0]['number'], self.number)
        agent.telnyx_agenda_reschedule(agenda[0]['id'], agenda[0]['revision'], str(day))
        self.assertEqual(row.deadline, day)
        own = row.with_user(self.owner)
        own.write({'deadline': day + timedelta(days=2), 'resolution': 'Confirmed repair.'})
        self.assertEqual(own.activity_ids.date_deadline, day + timedelta(days=2))
        self.assertEqual(own.requested_iso, local)
        own.action_finish()
        self.assertFalse(agent.telnyx_agenda()['rows'])
        self.assertEqual(own.state, 'closed')
        self.assertIn(row, self.Callback.search([('state', '=', 'closed')]))
        self.assertFalse(self.request()['callback_assigned'])
        self.assertEqual(len(self.call.message_ids.filtered(lambda m: 'Workshop callback' in (m.body or ''))), 1)

    def test_quality_checks_call_and_assignment_and_tracks_reassignment(self):
        self.request()
        callback = self.Callback.search([('source_call_id', '=', self.call.id)])
        self.call.sudo().write({'telnyx_quality_at': fields.Datetime.now(), 'telnyx_ai_task': 'success'})
        owner = self.call.with_user(self.owner)
        peer = self.call.with_user(self.peer.user)
        self.assertFalse(compat.has_access(owner, 'read'))
        with self.assertRaises(AccessError):
            owner.action_telnyx_quality_callback()
        self.call.write({'answered_user': self.owner.id, 'called_users': [(4, self.peer.user.id)]})
        self.assertTrue(compat.has_access(peer, 'read'))
        self.assertFalse(peer.telnyx_quality_callback)
        with self.assertRaises(AccessError):
            peer.action_telnyx_quality_callback()
        self.assertNotIn('telnyx_report_callback_ids', owner.fields_get())
        self.assertEqual(owner.telnyx_quality_callback, 'open')
        self.assertEqual(owner.action_telnyx_quality_callback()['res_id'], callback.id)
        callback.write({'user_id': self.peer.user.id})
        self.assertFalse(owner.telnyx_quality_callback)
        with self.assertRaises(AccessError):
            owner.action_telnyx_quality_callback()
        self.assertEqual(peer.telnyx_quality_callback, 'open')
        callback.with_user(self.peer.user).write({'resolution': 'Called back.'})
        callback.with_user(self.peer.user).action_finish()
        self.assertEqual(peer.telnyx_quality_callback, 'closed')
        self.assertEqual(peer.telnyx_ai_task, 'success')

    def test_quality_never_links_by_phone_or_without_a_report(self):
        self.request()
        self.assertFalse(self.call.telnyx_quality_callback)
        with self.assertRaises(AccessError):
            self.call.action_telnyx_quality_callback()
        other = self.env['connect.call'].sudo().create({
            'caller': self.number, 'called': self.call.called, 'direction': 'incoming',
            'routing_company_id': self.env.company.id, 'telnyx_ai_assistant': self.assistant.id,
            'telnyx_quality_at': fields.Datetime.now(),
        })
        self.call.sudo().telnyx_quality_at = fields.Datetime.now()
        self.assertEqual((self.call | other).mapped('telnyx_quality_callback'), ['open', False])
        self.call.routing_company_id = False
        self.assertFalse(self.call.telnyx_quality_callback)
        with self.assertRaises(AccessError):
            self.call.action_telnyx_quality_callback()

    def test_retry_and_independent_operator_permissions(self):
        self.request()
        self.request()
        row = self.Callback.search([('source_call_id', '=', self.call.id)])
        self.assertEqual(len(row), 1)
        self.assertEqual(len(row.activity_ids), 1)
        own = row.with_user(self.owner)
        self.assertTrue(compat.has_access(own, 'read'))
        self.assertNotIn('source_call_id', own.fields_get())
        self.assertFalse(compat.has_access(own, 'create'))
        self.assertFalse(compat.has_access(own, 'unlink'))
        other = row.with_user(self.peer.user)
        self.assertFalse(compat.has_access(other, 'read'))
        self.assertFalse(compat.has_access(other, 'write'))
        with self.assertRaises(AccessError):
            other.action_finish()
        for vals in [{'user_id': self.peer.user.id}, {'phone': '+12025550122'}, {'name': 'Altered'}]:
            with self.assertRaises(AccessError):
                own.write(vals)
        row.write({'user_id': self.peer.user.id})
        self.assertEqual(row.activity_ids.user_id, self.peer.user)
        self.assertFalse(compat.has_access(own, 'read'))

    def test_callback_needs_strict_opt_in(self):
        self.assistant.callback_employee = False
        self.assertFalse(self.request()['ok'])
        self.assertNotIn('callback_requested', str(self.assistant._tool_payload()))
        self.assistant.callback_employee = self.employee
        self.assertIn('callback_requested', str(self.assistant._tool_payload()))
        self.assertIn('odoo_now_utc', self.assistant._partner_values(self.env['res.partner']))
        self.assertTrue(self.request(callback_requested=False)['ok'])
        self.assertFalse(self.Callback.search([('source_call_id', '=', self.call.id)]))
        for kw in [{'callback_requested': 'yes'}, {'callback_at': 'next week'},
                   {'callback_at': '2020-01-01T10:00Z'}, {'callback_at': '2030-01-01T13:00'}]:
            with self.assertRaises(ValidationError):
                self.request(**kw)
        self.call.caller = 'anonymous'
        with self.assertRaises(ValidationError):
            self.request(phone=self.number)
        self.assertFalse(self.Callback.search([('source_call_id', '=', self.call.id)]))

    def test_callback_uses_handoff_and_rejects_wrong_company_or_assistant(self):
        self.call.write({'telnyx_ai_fallback_company': self.env.company.id,
                         'telnyx_ai_fallback_user': self.peer.id})
        self.request()
        self.assertEqual(self.Callback.search([('source_call_id', '=', self.call.id)]).user_id, self.peer.user)
        self.call.telnyx_ai_assistant = False
        self.assertFalse(self.request()['ok'])

    def test_callback_rejects_outside_operator(self):
        self.call.routing_company_id = self.env['res.company'].create({'name': 'Other workshop'})
        with self.assertRaises(ValidationError):
            self.request()
        self.assertFalse(self.Callback.search([('source_call_id', '=', self.call.id)]))

    def test_activity_cannot_delegate_the_request(self):
        self.request()
        own = self.Callback.search([('source_call_id', '=', self.call.id)]).with_user(self.owner)
        with self.assertRaises(ValidationError):
            own.activity_ids.write({'user_id': self.peer.user.id})
        self.assertEqual(own.activity_ids.user_id, self.owner)
        own.activity_ids.action_feedback(feedback='Closed from agenda')
        self.assertEqual(own.state, 'closed')
        self.assertNotIn(own, own.search([('state', '=', 'open')]))
