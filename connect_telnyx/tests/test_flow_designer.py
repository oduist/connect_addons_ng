import base64
import json
from datetime import timedelta
from unittest.mock import patch
from xml.etree import ElementTree

from odoo import fields
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import tagged

from ..models.flow_graph import DEFAULT_GRAPH
from ..models.flow_router import menu_port
from ..models.queue_agent import SIGNED_DOMAIN
from .common import TelnyxTestCommon
from .test_sound import wav_data


def route(*nodes):
    return [{'id': 'start', 'type': 'start', 'exits': {'next': nodes[0]['id']}}, *nodes]


END = {'id': 'end', 'type': 'hangup', 'exits': {}}


@tagged('post_install', '-at_install')
class TestTelnyxDesigner(TelnyxTestCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.settings = cls.env['connect.settings'].sudo()
        cls.settings.set_param('telnyx_verify_requests', True)
        cls.employee = cls._create_web_phone_user('designer_employee')
        cls._grant_group(cls.employee.user, 'connect.group_user')
        cls.webhook = cls.env.ref('connect.user_connect_webhook')
        cls.flow = cls.env['connect.telnyx.callflow'].create({
            'name': 'Business hours', 'gather_input': True, 'prompt_message': 'Welcome',
            'gather_input_type': 'dtmf speech', 'gather_attempts': 5})
        cls.versions = cls.env['connect.telnyx.flow.version']
        cls.group = cls.env['connect.telnyx.ring_group'].create({
            'name': 'Operators', 'members': [(0, 0, {'employee': cls.employee.id})]})
        cls.queue = cls.env['connect.telnyx.queue'].create({
            'name': 'Switchboard', 'ring_group': cls.group.id, 'capacity': 1,
            'paused': [(4, cls.employee.id)]})
        cls.shared = cls.env['connect.telnyx.mailbox'].create({
            'name': 'After hours', 'kind': 'shared', 'member_ids': [(4, cls.employee.user.id)]})
        cls.sound = cls.env['connect.telnyx.sound'].create({
            'name': 'Announcement', 'audio': base64.b64encode(wav_data())})
        cls.calendar = cls.env['resource.calendar'].create({
            'name': 'Night shift', 'tz': 'Europe/Zurich',
            'attendance_ids': [(0, 0, {'name': 'Evening', 'dayofweek': '6', 'day_period': 'afternoon',
                                      'hour_from': 22, 'hour_to': 24})]})
        cls.hours = cls.env['connect.schedule'].create({
            'name': 'Hours', 'calendar_id': cls.calendar.id})

    def signed(self, record):
        return record.with_user(self.webhook).sudo().with_context(telnyx_signed_domain=SIGNED_DOMAIN)

    def publish(self, graph):
        state = self.flow.designer_save(graph, {}, self.flow.designer_revision)
        self.flow.designer_publish(state['revision'])
        return self.flow.published_version_id

    def enter(self, sid='designer-call'):
        call = self.env['connect.call'].create({'caller': '+12025550129', 'status': 'in-progress'})
        self.env['connect.channel'].create({
            'call': call.id, 'status': 'in-progress', 'sid': sid, 'caller': call.caller})
        params = {'CallSid': sid, 'From': call.caller, 'CallStatus': 'in-progress'}
        return call, params, str(self.signed(self.flow).render(params))

    def menu(self, **kw):
        return dict({'id': 'menu', 'type': 'menu', 'prompt': 'For support, press one',
                     'choices': [{'key': '1', 'speech': 'Support'}], 'input': 'dtmf speech',
                     'exits': {'key:1': 'box', 'invalid': 'end', 'silence': 'end'}}, **kw)

    def box(self):
        return {'id': 'box', 'type': 'mailbox', 'ref': self.shared.id, 'exits': {}}

    def test_extension_cannot_enter_another_pinned_graph(self):
        self.publish(route(self.menu(), self.box(), END))
        ext = self.env['connect.telnyx.exten'].create({
            'number': '8340', 'dst': f'connect.telnyx.callflow,{self.flow.id}'})
        self.flow = self.env['connect.telnyx.callflow'].create({'name': 'Another'})
        graph = route({'id': 'ext', 'type': 'extension', 'ref': ext.id, 'exits': {}})
        state = self.flow.designer_save(graph, {}, self.flow.designer_revision)
        with self.assertRaises(ValidationError):
            self.flow.designer_publish(state['revision'])

    def test_form_round_trip_has_identical_texml(self):
        original = str(self.flow.render())
        state = self.flow.designer_state()
        self.assertFalse(state['draft'])
        self.assertEqual(state['graph'], DEFAULT_GRAPH)
        saved = self.flow.designer_save(state['graph'], {'start': [10, 140]}, 0)
        self.assertFalse(self.flow.published_version_id)
        self.assertEqual(original, str(self.flow.render()))
        self.flow.designer_publish(saved['revision'])
        self.assertEqual(original, str(self.flow.render()))
        self.assertEqual(self.flow.designer_state()['layout'], {'start': [10, 140]})
        self.assertEqual(self.flow.gather_attempts, 5)
        self.assertEqual(self.flow.gather_input_type, 'dtmf speech')

    def test_reader_only_gets_published_structure(self):
        reader = self.flow.with_user(self.employee.user)
        with self.assertRaises(AccessError):
            reader.designer_state()
        version = self.publish(route(self.menu(), self.box(), END))
        self.flow.designer_save(DEFAULT_GRAPH, {}, self.flow.designer_revision)
        draft = self.flow._draft_version()
        self.assertEqual(self.versions.with_user(self.employee.user).search(
            [('flow_id', '=', self.flow.id)]).ids, version.ids)
        view = reader.designer_state()
        self.assertFalse(view['editable'])
        self.assertNotIn('prompt', str(view['graph']))
        self.assertNotIn('ref', str(view['graph']))
        self.assertNotIn('revision', view)
        self.assertNotIn('models', view)
        self.assertNotIn('graph', version.with_user(self.employee.user).fields_get())
        for operation in (lambda: reader.designer_state(draft.id),
                          lambda: reader.designer_save(DEFAULT_GRAPH, {}, 0),
                          lambda: reader.designer_publish(0),
                          lambda: reader.designer_discard(0),
                          lambda: reader.designer_validate(DEFAULT_GRAPH, {}),
                          lambda: draft.with_user(self.employee.user).read(['state']),
                          lambda: version.with_user(self.employee.user).read(['graph']),
                          lambda: self.flow.write({'published_version_id': draft.id}),
                          lambda: version.write({'graph': DEFAULT_GRAPH}),
                          lambda: self.versions.create({'flow_id': self.flow.id})):
            with self.assertRaises(AccessError):
                operation()
        with self.assertRaises(UserError):
            version.unlink()
        with self.assertRaises(UserError):
            self.flow.unlink()

    def test_concurrent_save_rollback_and_invalid_draft(self):
        first = self.publish(DEFAULT_GRAPH)
        old_revision = self.flow.designer_revision
        second = self.publish(route(END))
        with self.assertRaises(UserError):
            self.flow.designer_save(DEFAULT_GRAPH, {}, old_revision)
        bad = route(self.menu(), END)
        data = self.flow.designer_save(bad, {}, self.flow.designer_revision)
        with self.assertRaises(ValidationError):
            self.flow.designer_publish(data['revision'])
        self.assertEqual(self.flow.published_version_id, second)
        self.assertEqual(self.flow.designer_state()['graph'], bad)
        restored = self.flow.designer_publish(data['revision'], first.id)
        self.assertEqual(len(restored['versions']), 3)
        self.assertEqual(self.flow.published_version_id.restored_from, first)
        self.assertEqual(self.flow.published_version_id.graph, first.graph)
        self.assertEqual(self.flow._draft_version().graph, bad)
        self.flow.designer_discard(restored['revision'])
        self.assertFalse(self.flow._draft_version())

    def test_reject_invalid_documents_and_cycles(self):
        for graph, layout in [([], {}), (DEFAULT_GRAPH, {'absent': [1, 2]}),
                              (DEFAULT_GRAPH, {'start': [-1, 2]}),
                              (DEFAULT_GRAPH + [DEFAULT_GRAPH[0]], {}),
                              (route(dict(END, type='python')), {}),
                              (route(dict(END, payload='arbitrary')), {}),
                              (route(self.menu(choices='bad')), {})]:
            with self.assertRaises(ValidationError):
                self.flow.designer_save(graph, layout, 0)
        cases = [
            (route(END, self.box()), 'cannot be reached'),
            (route(self.menu(), END), 'Connect'),
            (route(self.menu(attempts=11), self.box(), END), 'attempts'),
            (route(self.menu(choices=[{'key': '1'}, {'key': '1'}]), self.box(), END), 'unique'),
            (route({'id': 'again', 'type': 'sound', 'ref': self.sound.id, 'exits': {'next': 'start'}}), 'loop'),
            (route({'id': 'hours', 'type': 'schedule', 'ref': self.hours.id, 'day_from': 0,
                    'exits': {'open': 'end', 'closed': 'end'}}, END), 'months'),
            (route(dict(self.box(), ref=2147483647)), 'resource'),
            (route({'id': 'one', 'type': 'queue', 'ref': self.queue.id,
                    'exits': {'timeout': 'two', 'overflow': 'end'}},
                   {'id': 'two', 'type': 'queue', 'ref': self.queue.id,
                    'exits': {'timeout': 'end', 'overflow': 'end'}}, END), 'one queue'),
        ]
        for graph, issue in cases:
            self.assertIn(issue, str(self.flow.designer_validate(graph, {})), graph)

    def test_trace_calendar_and_ivr_without_dial_or_recording(self):
        graph = route({'id': 'hours', 'type': 'schedule', 'ref': self.hours.id,
                       'exits': {'open': 'menu', 'closed': 'end'}}, self.menu(), self.box(), END)
        with patch.object(type(self.settings), '_telnyx_api_request', side_effect=AssertionError), \
                patch.object(type(self.shared), '_record', side_effect=AssertionError):
            for at, answer, expected in [
                    ('2026-03-22 20:59:00', '1', ['start', 'hours', 'end']),
                    ('2026-03-22 21:00:00', 'support', ['start', 'hours', 'menu', 'box']),
                    ('2026-03-29 20:00:00', '1', ['start', 'hours', 'menu', 'box']),
                    ('2026-03-29 20:00:00', '2', ['start', 'hours', 'menu', 'end'])]:
                result = self.flow.designer_preview(graph, {}, {'menu': answer}, at)
                self.assertEqual(result['issues'], [])
                self.assertEqual([item['node'] for item in result['path']], expected)

    def test_spoken_choice_uses_same_punctuation_rules_at_publication_and_dispatch(self):
        menu = self.menu(choices=[{'key': '1', 'speech': 'Support!'}])
        graph = route(menu, self.box(), END)
        preview = self.flow.designer_preview(graph, {}, {'menu': 'support'})
        self.assertEqual(preview['path'][-1]['node'], 'box')
        self.publish(graph)
        call, request, _xml = self.enter()
        result = self.signed(call)._flow_step(call.telnyx_flow_cursor['token'],
                                              dict(request, SpeechResult='Support.'))
        self.assertIn('<Record', str(result))
        legacy = self.menu(choices=[{'key': '1', 'speech': 'Support!'}, {'key': '2', 'speech': 'support'}])
        legacy['exits']['key:2'] = 'end'
        self.assertEqual(menu_port(legacy, {'SpeechResult': 'Support.'}), 'key:2')
        self.assertIn('different phrase', str(self.flow.designer_validate(route(legacy, self.box(), END), {})))

    def test_published_schedule_preserves_the_first_closed_gate(self):
        self.publish(route(
            {'id': 'first', 'type': 'schedule', 'ref': self.hours.id,
             'month_from': 4, 'month_to': 9, 'exits': {'open': 'end', 'closed': 'second'}},
            {'id': 'second', 'type': 'schedule', 'ref': self.hours.id, 'exits': {'open': 'menu', 'closed': 'end'}},
            self.menu(), self.box(), END))
        at = fields.Datetime.to_datetime('2026-03-29 20:00:00')
        with patch.object(fields.Datetime, 'now', return_value=at):
            call, _request, xml = self.enter('two-hours')
        self.assertIn('<Gather', xml)
        self.assertEqual(call.telnyx_hours_point, 'node')
        self.assertEqual(call.telnyx_hours_state, 'range')
        self.assertEqual(call.telnyx_hours_at, at)

    def test_foreign_published_version_never_changes_call_owner(self):
        self.publish(route(self.menu(), self.box(), END))
        other = self.env['res.company'].create({'name': 'Inbound office'})
        call = self.env['connect.call'].create({'caller': '+12025550129', 'status': 'in-progress',
                                                'routing_company_id': other.id})
        self.env['connect.channel'].create({
            'call': call.id, 'status': 'in-progress', 'sid': 'office-flow', 'caller': call.caller})
        params = {'CallSid': 'office-flow', 'From': call.caller, 'CallStatus': 'in-progress'}
        self.assertIn('<Hangup', str(self.signed(self.flow).render(params)))
        self.assertFalse(call.telnyx_flow_version)
        self.assertEqual(call.company_id, other)

    def test_live_menu_pinned_and_signed_steps_are_single_use(self):
        old = self.publish(route(self.menu(attempts=2), self.box(), END))
        call, request, first = self.enter()
        token = call.telnyx_flow_cursor['token']
        self.assertIn(token, ElementTree.fromstring(first).find('Gather').get('action'))
        self.publish(route(END))
        self.assertEqual(call.telnyx_flow_version, old)
        signed = self.signed(call)
        for obj, key, values in ((call, token, {}), (signed, token, {'CallSid': 'wrong'}),
                                 (signed, token, {'CallStatus': 'completed'}), (signed, 'wrong', {})):
            self.assertIn('<Hangup', str(obj._flow_step(key, dict(request, **values))))
        retry = str(signed._flow_step(token, request))
        self.assertIn(self.flow.silence_message, retry)
        self.assertIn('<Gather', retry)
        self.assertIn('<Hangup', str(signed._flow_step(token, dict(request, Digits='1'))))
        second = call.telnyx_flow_cursor['token']
        result = str(signed._flow_step(second, dict(request, SpeechResult='Support.')))
        self.assertIn('<Record', result)
        self.assertEqual(call.telnyx_mailbox_id, self.shared)
        self.assertIn('<Hangup', str(signed._flow_step(second, dict(request, Digits='1'))))
        self.assertIn('<Hangup', self.enter('new-call')[2])

    def test_prompt_skip_and_missing_resource(self):
        sound = {'id': 'announcement', 'type': 'sound', 'ref': self.sound.id,
                 'skip': True, 'exits': {'next': 'box'}}
        self.publish(route(sound, self.box()))
        call, params, xml = self.enter()
        self.assertIsNotNone(ElementTree.fromstring(xml).find('Gather/Play'))
        with self.assertRaises(ValidationError):
            self.sound.unlink()
        response = self.signed(call)._flow_step(call.telnyx_flow_cursor['token'], dict(params, Digits='4'))
        self.assertIn('<Record', str(response))
        self.env['connect.settings'].sudo().set_param('telnyx_verify_requests', False)
        self.assertIn('<Hangup', self.enter('unsigned')[2])

    def test_queue_extension_cannot_follow_a_queue(self):
        ext = self.env['connect.telnyx.exten'].create({
            'number': '8350', 'dst': f'connect.telnyx.queue,{self.queue.id}'})
        dst = {'id': 'box', 'type': 'extension', 'ref': ext.id, 'exits': {}}
        self.assertFalse(self.flow.designer_validate(route(dst), {}))
        for port in ('overflow', 'timeout'):
            exits = dict(timeout='end', overflow='end')
            exits[port] = 'menu'
            graph = route({'id': 'wait', 'type': 'queue', 'ref': self.queue.id, 'exits': exits},
                          self.menu(), dst, END)
            self.assertIn('only one queue', str(self.flow.designer_validate(graph, {})))

    def test_group_cannot_forward_queue_exit_to_another_queue(self):
        other = self.env['connect.telnyx.queue'].create({
            'name': 'After sales', 'direct_agents': [(4, self.employee.id)]})
        self.group.fallback_exten = self.env['connect.telnyx.exten'].create({
            'number': '8350', 'dst': f'connect.telnyx.queue,{other.id}'})
        ext = self.env['connect.telnyx.exten'].create({
            'number': '8351', 'dst': f'connect.telnyx.ring_group,{self.group.id}'})
        for kind, resource in [('group', self.group), ('extension', ext)]:
            dst = {'id': 'box', 'type': kind, 'ref': resource.id, 'exits': {}}
            self.assertFalse(self.flow.designer_validate(route(dst), {}))
            for port in ('overflow', 'timeout'):
                exits = dict(timeout='end', overflow='end')
                exits[port] = 'box'
                graph = route({'id': 'wait', 'type': 'queue', 'ref': self.queue.id, 'exits': exits}, dst, END)
                self.assertIn('only one queue', str(self.flow.designer_validate(graph, {})))

    def test_preview_separates_digit_and_spoken_number(self):
        choices = [{'key': '1', 'speech': '2'}, {'key': '2', 'speech': 'help'}]
        for order in (choices, choices[::-1]):
            menu = self.menu(choices=order)
            menu['exits']['key:2'] = 'end'
            for value, target in [('2', 'end'), ('speech:2', 'box')]:
                result = self.flow.designer_preview(route(menu, self.box(), END), {}, {'menu': value})
                self.assertEqual(result['path'][-1]['node'], target)

    def test_mailbox_and_graph_need_live_call_sid(self):
        self.publish(route(self.menu(), self.box(), END))
        for number, dest in [('8351', self.shared), ('8352', self.flow)]:
            self.env['connect.telnyx.exten'].create({'number': number, 'dst': f'{dest._name},{dest.id}'})
            with self.assertRaisesRegex(ValidationError, 'directly'):
                self.settings._originate_telnyx(number, None, None, self.employee.user, {})

    def test_sequential_group_requires_direct_dial_before_origination(self):
        other = self._create_web_phone_user('designer_second')
        self.group.write({'strategy': 'ordered', 'members': [(0, 0, {'employee': other.id})]})
        self.env['connect.telnyx.exten'].create({'number': '8353', 'dst': f'{self.group._name},{self.group.id}'})
        with patch.object(type(self.settings), '_telnyx_api_request') as send:
            with self.assertRaisesRegex(ValidationError, 'directly'):
                self.settings._originate_telnyx('8353', None, None, self.employee.user, {})
            send.assert_not_called()

    def test_queue_exit_replays_the_same_prompt_until_caller_advances(self):
        self.publish(route({'id': 'wait', 'type': 'queue', 'ref': self.queue.id,
                            'exits': {'timeout': 'menu', 'overflow': 'menu'}}, self.menu(), self.box(), END))
        call, params, _ = self.enter()
        other, request, overflow = self.enter('overflow-call')
        self.assertIn('<Redirect', overflow)
        self.assertEqual(str(self.signed(self.flow).render(request)), overflow)
        call.telnyx_queue_deadline = fields.Datetime.now() - timedelta(seconds=1)
        action = self.signed(self.queue).on_call_action
        timeout = str(action(self.queue.id, dict(params, step='0')))
        self.assertIn('<Redirect', timeout)
        cursor = call.telnyx_flow_cursor
        self.assertEqual(str(action(self.queue.id, dict(params, step='0'))), timeout)
        self.assertEqual(call.telnyx_flow_cursor, cursor)
        self.signed(call)._flow_step(cursor['token'], dict(params, Digits='1'))
        self.assertIn('<Hangup', str(action(self.queue.id, dict(params, step='0'))))

    def test_queue_uses_graph_exits_and_keeps_standalone_settings(self):
        graph = route({'id': 'wait', 'type': 'queue', 'ref': self.queue.id,
                       'exits': {'timeout': 'box', 'overflow': 'end'}}, self.box(), END)
        self.publish(graph)
        call, params, first = self.enter()
        self.assertIn('<Redirect', first)
        other, _, response = self.enter('overflow-call')
        self.assertEqual(other.telnyx_queue_state, 'overflow')
        self.assertIn('<Hangup', response)
        call.telnyx_queue_deadline = fields.Datetime.now() - timedelta(seconds=1)
        result = self.signed(self.queue).on_call_action(self.queue.id, dict(params, step='0'))
        self.assertIn('<Record', str(result))
        self.assertEqual(call.telnyx_mailbox_id, self.shared)
        self.assertEqual(call.telnyx_queue_state, 'timeout')
        self.assertFalse(self.queue.timeout_exten)
        self.assertFalse(other.telnyx_mailbox_id)

    def test_external_destination_preserves_recording_policy(self):
        caller_ids = self.env['connect.telnyx.outgoing_callerid']
        caller_ids.search([('is_default', '=', True)]).write({'is_default': False})
        caller_ids.create({'number': '+12025550149', 'friendly_name': 'PBX', 'is_default': True})
        version = self.publish(route({'id': 'dest', 'type': 'number', 'number': '+12025550155', 'exits': {}}))
        parent = self.env['connect.channel'].create({'sid': 'policy-parent', 'caller': '+12025550129'})
        for initial, changed in [('mandatory', 'off'), ('off', 'mandatory')]:
            parent.telnyx_capture_policy = initial
            self.settings.set_param('telnyx_recording_policy', changed)
            xml = version._dial_number('+12025550155', parent)
            self.assertEqual(bool(ElementTree.fromstring(str(xml)).find('Dial').get('record')),
                             initial == 'mandatory')

    def test_number_and_contact_require_caller_id_and_recheck_live_target(self):
        target = '+12025550155'
        caller_ids = self.env['connect.telnyx.outgoing_callerid']
        caller_ids.search([('is_default', '=', True)]).write({'is_default': False})
        graph = route({'id': 'dest', 'type': 'number', 'number': target, 'exits': {}})
        self.assertIn('default caller ID', str(self.flow.designer_validate(graph, {})))
        caller_ids.create({'number': '+12025550149', 'friendly_name': 'PBX', 'is_default': True})
        contact = self.env['res.partner'].create({'name': 'Design Contact', 'phone': target})
        for i, node in enumerate([{'type': 'number', 'number': target},
                                  {'type': 'contact', 'ref': contact.id}]):
            self.publish(route(dict(node, id='dest', exits={})))
            xml = self.enter('external-%d' % i)[2]
            self.assertEqual(ElementTree.fromstring(xml).findtext('Dial/Number'), target)
        self.env['connect.telnyx.number'].with_context(skip_telnyx_sync=True).create({
            'phone_number': target, 'active': False})
        self.assertIn('<Hangup', self.enter('archived-did')[2])
        contact.phone = False
        self.assertIn('<Hangup', self.enter('removed')[2])
        self.assertIn('international', str(self.flow.designer_validate(
            route({'id': 'dest', 'type': 'number', 'number': '555123', 'exits': {}}), {})))

    def ai_node(self, **kw):
        return dict({'id': 'intake', 'type': 'ai_gather', 'prompt': 'Order <number> & topic?',
                     'answers': [{'name': 'order', 'type': 'string', 'description': 'Keep leading zeros ]]>'},
                                 {'name': 'items', 'type': 'integer', 'description': 'Quantity'},
                                 {'name': 'repair', 'type': 'boolean', 'description': 'Needs repair'}],
                     'match': 'order', 'equals': 'AB01',
                     'exits': {'matched': 'menu', 'collected': 'end', 'incomplete': 'end'}}, **kw)

    def test_ai_gather_signed_action_cdata_private_results_and_replay(self):
        node = self.ai_node(retain=True)
        self.publish(route(node, self.menu(), self.box(), END))
        public = self.flow.with_user(self.employee.user).designer_state()['graph']
        self.assertNotIn('AB01', str(public))
        self.assertNotIn('answers', str(public))
        call, request, xml = self.enter()
        token = call.telnyx_flow_cursor['token']
        self.assertIn('<![CDATA[', xml)
        gather = ElementTree.fromstring(xml).find('AIGather')
        self.assertIn(token, gather.get('action'))
        self.assertEqual(gather.findtext('Greeting'), node['prompt'])
        schema = json.loads(gather.findtext('Parameters'))
        self.assertEqual(schema['required'], ['order', 'items', 'repair'])
        self.assertEqual(schema['properties']['order']['description'], 'Keep leading zeros ]]>')
        answers = {'order': ' ab01 ', 'items': 2, 'repair': False}
        encoded = base64.b64encode(json.dumps({'status': 'valid', 'result': answers}).encode()).decode()
        request.update(Status='valid', Base64Result=encoded, Base64MessageHistory='PRIVATE')
        self.assertIn('<Hangup', str(call._flow_step(token, request)))
        self.assertFalse(call.telnyx_gather_data)
        self.assertIn('<Gather', str(self.signed(call)._flow_step(token, request)))
        self.assertEqual(call.telnyx_gather_data, {'intake': dict(answers, order='ab01')})
        self.assertNotIn('PRIVATE', call.telnyx_gather_summary)
        for label in ('Step 2', 'Version 1', 'Match → Step 3', 'Order', 'ab01', 'Items', 'Repair', 'No'):
            self.assertIn(label, call.telnyx_gather_summary)
        self.assertNotIn('telnyx_gather_summary', call.with_user(self.employee.user).fields_get())
        self.assertIn('<Hangup', str(self.signed(call)._flow_step(token, request)))

    def test_retained_answers_are_literal_and_stay_with_the_original_version(self):
        self.publish(route(self.ai_node(retain=True), self.menu(), self.box(), END))
        call, request, _xml = self.enter('retained-order')
        self.publish(route(END))
        result = {'status': 'valid', 'result': {'order': '0047 <b>test</b>', 'items': 0, 'repair': True}}
        data = base64.b64encode(json.dumps(result).encode()).decode()
        self.signed(call)._flow_step(call.telnyx_flow_cursor['token'], dict(
            request, Status='valid', Base64Result=data))
        summary = str(call.telnyx_gather_summary)
        self.assertIn('Version 1', summary)
        self.assertIn('Collected → Step 5', summary)
        self.assertIn('0047 &lt;b&gt;test&lt;/b&gt;', summary)
        self.assertNotIn('<b>', summary)
        self.assertIn('>0<', summary)
        self.assertIn('Yes', summary)

    def test_ai_gather_no_retention_and_incomplete_result(self):
        self.publish(route(self.ai_node(), self.menu(), self.box(), END))
        data = {'order': 'AB01', 'items': 2, 'repair': False}
        valid = base64.b64encode(json.dumps({'status': 'valid', 'result': data}).encode()).decode()
        for i, (status, encoded, target) in enumerate([
                ('valid', valid, 'menu'), ('invalid', valid, 'end'), ('valid', '!', 'end'),
                ('valid', 'a' * 17000, 'end'), ('valid', 'e30=', 'end')]):
            call, request, _xml = self.enter('input-%s' % i)
            token = call.telnyx_flow_cursor['token']
            self.signed(call)._flow_step(token, dict(request, Status=status, Base64Result=encoded))
            self.assertEqual(call.telnyx_flow_cursor['node'], target)
            self.assertFalse(call.telnyx_gather_data)

    def test_ai_gather_sample_validation_and_preview(self):
        node = self.ai_node()
        graph = route(node, self.menu(), self.box(), END)
        data = {'order': 'AB01', 'items': 2, 'repair': False}
        for values, expected in [(data, 'matched'), (dict(data, order='002'), 'collected'),
                                 (dict(data, items=True), 'incomplete'), (dict(data, x=1), 'incomplete'),
                                 ({'order': 'AB01'}, 'incomplete'), (dict(data, repair='false'), 'incomplete'),
                                 (dict(data, order='  '), 'incomplete'), ([], 'incomplete')]:
            trace = self.flow.designer_preview(graph, {}, {'intake': json.dumps(values)})
            self.assertEqual(trace['path'][1]['port'], expected)
        for changes in [{'answers': []}, {'answers': node['answers'] * 2}, {'match': 'items'}, {'equals': ''}]:
            self.assertTrue(self.flow.designer_validate(route(dict(node, **changes), *graph[2:]), {}))
        for changes in [{'retain': 1}, {'answers': node['answers'] * 3}, {'prompt': 'X' * 1001},
                        {'answers': [dict(node['answers'][0], type='object')]}, {'tools': []}]:
            with self.assertRaises(ValidationError):
                self.flow.designer_validate(route(dict(node, **changes), *graph[2:]), {})

    def test_missing_exit_uses_the_label_on_the_node(self):
        menu = {'id': 'menu', 'type': 'menu', 'prompt': 'Press two', 'choices': [{'key': '2', 'speech': ''}],
                'exits': {'silence': 'end'}}
        messages = [issue['message'] for issue in self.flow.designer_validate(route(menu, END), {})]
        self.assertIn('Connect the "Press 2" exit.', messages)
        self.assertIn('Connect the "Invalid input" exit.', messages)
        self.assertNotIn('key:', str(messages))

    @staticmethod
    def _modifiers(nodes):
        return [json.loads(node.get('modifiers') or '{}') for node in nodes]

    def test_designer_button_needs_a_published_version_for_employees(self):
        flows = self.env['connect.telnyx.callflow'].with_user(self.employee.user)
        arch = ElementTree.fromstring(flows.get_view(view_type='form')['arch'])
        buttons = arch.findall(".//button[@name='action_open_designer']")
        # A button of another group stays in the view and is hidden.
        self.assertEqual([m for m in self._modifiers(buttons) if m.get('invisible') is not True],
                         [{'invisible': [['has_published_version', '=', False]]}])
        # The web client fails on a view that uses a field without access.
        views = flows.get_views([(False, 'form')])
        self.assertIn('has_published_version', views['models'][flows._name])
        flow = self.flow.with_user(self.employee.user)
        self.assertFalse(flow.has_published_version)
        self.publish(route(END))
        self.assertTrue(flow.has_published_version)
        self._grant_group(self.employee.user, 'connect.group_admin')
        arch = ElementTree.fromstring(flows.get_view(view_type='form')['arch'])
        buttons = arch.findall(".//button[@name='action_open_designer']")
        self.assertEqual([m for m in self._modifiers(buttons) if m.get('invisible') is not True], [{}])

    def test_carrier_senders_cannot_be_created_by_hand(self):
        for model in ('whatsapp_sender', 'rcs_agent'):
            for kind in ('tree', 'form'):
                arch = self.env['connect.telnyx.' + model].get_view(view_type=kind)['arch']
                self.assertEqual(ElementTree.fromstring(arch).get('create'), '0')
