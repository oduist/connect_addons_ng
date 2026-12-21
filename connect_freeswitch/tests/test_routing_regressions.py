"""Cross-check XML routing, click-to-call and callback transaction boundaries."""
from types import SimpleNamespace
from unittest.mock import Mock, call, patch
from xml.etree import ElementTree as ET

from odoo import Command
from odoo.exceptions import ValidationError
from odoo.tests import new_test_user, tagged

from odoo.addons.connect.system_parameters import set_system_param
from ..models.call import Call
from .common import FsTestCommon


@tagged('post_install', '-at_install', 'connect_freeswitch')
class TestRoutingRegressions(FsTestCommon):

    def setUp(self):
        super().setUp()
        self.settings = self.env['connect.settings'].sudo()
        self.settings.set_param('freeswitch_domain', 'pbx.example')
        self.settings.set_param('freeswitch_webhook_token', 'x' * 32)
        set_system_param(self.env, 'web.base.url', 'https://odoo.example')
        self.extens = self.env['connect.freeswitch.exten']
        self.flows = self.env['connect.freeswitch.callflow']
        mock_api = patch.object(type(self.settings), 'freeswitch_api', return_value='+OK')
        self.api = mock_api.start()
        self.addCleanup(mock_api.stop)

    def test_numeric_suffix_login_round_trip(self):
        for login in ('support2@example.org', '4900@example.org', 'support@example.org'):
            user = self._create_connect_user(login)
            verto = user._get_verto_login()
            self.assertEqual(user._resolve_verto_login(verto), user.user)
            self.assertNotIn('@', verto)
            if login == 'support@example.org':
                self.assertEqual(verto, 'support%d' % user.user.id)
        self.assertFalse(user._resolve_verto_login('unrelated%d' % user.user.id))
        self.assertFalse(user._resolve_verto_login('12345678901234567890'))

    def test_unpark_calls_back_selected_verto_user(self):
        owner = new_test_user(
            self.env, login='fs_pickup', groups='base.group_user,connect.group_user')
        caller = self.env['connect.user'].create({
            'user': owner.id, 'webrtc_enabled': True, 'originate_ring': True,
        })
        slot = self.env['connect.freeswitch.parking.slot'].create({
            'name': 'Pickup', 'exten': '9849', 'parked_uuid': 'remote',
            'parked_caller_number': '+123', 'parked_caller_name': 'Bob,[]',
        })
        self.api.reset_mock()
        slot.with_user(owner).action_unpark()
        self.api.assert_called_once()
        command, args = self.api.call_args[0]
        self.assertEqual(command, 'originate')
        self.assertIn("origination_caller_id_name='Bob'", args)
        self.assertIn("verto_h_auto_answer=true]user/%s@pbx.example" % caller._get_verto_login(), args)
        self.assertTrue(args.endswith("'&valet_park(default 9849)'"))

    def test_internal_click_to_call_uses_selected_handset_and_xml(self):
        owner = new_test_user(
            self.env, login='fs_click_owner', groups='base.group_user,connect.group_user')
        caller = self.env['connect.user'].with_context(no_clear_cache=True).create({
            'user': owner.id, 'originate_provider': 'freeswitch',
        })
        other = self._create_connect_user('fs_click_other')
        flow = self.flows.create({'name': 'Click menu'})
        for number, target in [('9851', other), ('9852', flow)]:
            self.extens.create({'number': number, 'model': target._name, 'res_id': target.id})
        selected, excluded = self.env['connect.freeswitch.endpoint'].create([
            {'name': name, 'connect_user_id': caller.id, 'auth_user': name, 'originate_ring': ring}
            for name, ring in [('fs_desk', True), ('fs_spare', False)]
        ])
        for number in ('9851', '9852'):
            self.settings.with_user(owner).originate_call(number)
            command, args = self.api.call_args[0]
            self.assertEqual(command, 'originate')
            self.assertIn('user/fs_ep+%d+@pbx.example' % selected.id, args)
            self.assertNotIn('user/fs_ep+%d+' % excluded.id, args)
            self.assertTrue(args.endswith(' %s XML default' % number))

    def test_did_and_ivr_handles_with_escaped_values(self):
        target = self.extens.create({'number': '9853'})
        flow = self.flows.create({
            'name': 'Menu', 'gather_input': True, 'record_calls': True,
            'prompt_message': 'Sales & "support" <press 1>',
            'choices': [Command.create({'choice_digits': '1', 'exten': target.id})],
        })
        did = self.env['connect.freeswitch.number'].create({
            'phone_number': '+15552229999', 'destination': 'callflow', 'callflow': flow.id,
        })
        partner = self.env['res.partner'].create({'name': 'Smith & "Sons"'})
        with patch.object(type(partner), 'get_partner_by_number', return_value=partner):
            xml = ET.fromstring(did.generate_dialplan({'Caller-Caller-ID-Number': '123'}))
        actions = [item.get('data') for item in xml.iter('action')]
        self.assertIn('effective_caller_id_name=' + partner.display_name, actions)
        self.assertIn('fs_callflow_%d XML default' % flow.id, actions)
        menu = ET.fromstring(flow.generate_dialplan({}))
        self.assertEqual(menu.find('condition').get('expression'), '^fs_callflow_%d$' % flow.id)
        self.assertIn(flow.prompt_message, menu.find(".//action[@application='speak']").get('data'))
        self.assertIsNotNone(menu.find(".//action[@application='record_session']"))
        self.assertIn('fs_callflow_%d XML default' % flow.id, flow._generate_ivr_invalid_dialplan())

    def test_queue_recording_and_voicemail(self):
        user = self._create_connect_user('fs_queue_vm', voicemail_prompt='Please leave a message.')
        queue = self.env['connect.fs_fifo'].create({
            'name': 'Support', 'record_calls': True, 'timeout_action': 'voicemail',
            'voicemail_user_id': user.id,
        })
        number = self.env['connect.freeswitch.number'].create({
            'phone_number': '+15552229998', 'destination': 'fs_fifo', 'fs_fifo_id': queue.id,
        })
        self.assertIn('fs_fifo_%d XML default' % queue.id, number.generate_dialplan({}))
        xml = ET.fromstring(queue.generate_dialplan({}))
        apps = [a.get('application') for a in xml.iter('action')]
        self.assertLess(apps.index('answer'), apps.index('record_session'))
        self.assertLess(apps.index('record_session'), apps.index('fifo'))
        self.assertLess(apps.index('fifo'), apps.index('record'))
        self.assertNotIn('voicemail', apps)
        self.assertIn('/webhook/voicemail/', xml.find(".//action[@application='record']").get('data'))
        self.assertNotIn('application="record_session"', queue.generate_dialplan({
            'variable_odoo_recording_state': 'on',
        }))

    def test_preserve_edits_but_refresh_factory_defaults(self):
        template = self.env.ref('connect_freeswitch.fs_template_directory_user')
        template.write({'content': '<first/>', 'default_content': '<first/>'})
        self.assertEqual(template.content, '<first/>')
        template.content = '<custom/>'
        template.write({'content': '<second/>', 'default_content': '<second/>'})
        self.assertEqual(template.content, '<custom/>')
        template.reset_to_default()
        self.assertEqual(template.content, '<second/>')

    def test_transferred_route_skips_archived_gateway(self):
        routes = self.env['connect.freeswitch.outgoing_route']
        routes.search([]).write({'active': False})
        for name, active in [('fs_old', False), ('fs_new', True)]:
            gateway = self.env['connect.freeswitch.gateway'].create({
                'name': name, 'proxy': 'sip.example', 'active': active,
            })
            route = routes.create({'name': name, 'gateway': gateway.id, 'pattern': '^09'})
        xml = routes.generate_dialplan({
            'Caller-Destination-Number': '123', 'Hunt-Destination-Number': '09876',
        })
        self.assertIn('sofia/gateway/fs_new/09876', xml)
        with self.assertRaises(ValidationError):
            route.write({'pattern': '['})

    def test_cdr_failure_rolls_back_before_unlock(self):
        cr = Mock()
        model = SimpleNamespace(env=SimpleNamespace(cr=cr, invalidate_all=Mock()))
        with self.assertRaisesRegex(RuntimeError, 'failed'):
            with Call._freeswitch_event_locks(model, 'leg', 'chain'):
                raise RuntimeError('failed')
        self.assertEqual(cr.method_calls[-3:], [
            call.rollback(),
            call.execute('SELECT pg_advisory_unlock(%s, hashtext(%s))', (2, 'leg')),
            call.execute('SELECT pg_advisory_unlock(%s, hashtext(%s))', (1, 'chain')),
        ])

    def test_internal_dispatch_is_private_to_rpc(self):
        for model, names in [
            ('connect.freeswitch.exten', ['generate_dialplan']),
            ('connect.freeswitch.template', ['render']),
            ('connect.call', ['on_freeswitch_cdr']),
            ('connect.settings', ['get_recording_webhook_url', 'get_voicemail_webhook_url']),
        ]:
            for name in names:
                self.assertTrue(getattr(getattr(self.env[model], name), '_api_private', False), name)
