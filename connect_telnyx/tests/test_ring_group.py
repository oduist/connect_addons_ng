from odoo.addons.connect import compat
from datetime import timedelta
from xml.etree import ElementTree

from odoo import fields
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import tagged

from ..models.queue_agent import SIGNED_DOMAIN
from .common import TelnyxTestCommon


@tagged('post_install', '-at_install')
class TestRingGroup(TelnyxTestCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.first = cls._create_web_phone_user('tnx_group_first')
        cls.second = cls._create_web_phone_user('tnx_group_second')
        cls.other = cls._create_web_phone_user('tnx_group_other')
        cls.group = cls.env['connect.telnyx.ring_group'].create({
            'name': 'Support', 'timeout': 28, 'strategy': 'ordered',
            'members': [(0, 0, {'employee': cls.first.id, 'timeout': 7}),
                        (0, 0, {'employee': cls.second.id, 'timeout': 12})],
        })
        cls.ext = cls.env['connect.telnyx.exten'].create({
            'number': '8765', 'dst': f'connect.telnyx.ring_group,{cls.group.id}',
        })
        cls.call = cls.env['connect.call'].create({
            'caller': '+12025550129', 'called': '+12025550130',
            'status': 'in-progress', 'direction': 'incoming',
        })
        cls.channel = cls.env['connect.channel'].create({
            'sid': 'group-parent', 'call': cls.call.id, 'technical_direction': 'inbound',
            'caller': cls.call.caller, 'called': cls.call.called,
        })
        cls.request = {'Caller': cls.call.caller, 'CallSid': cls.channel.sid, 'CallStatus': 'in-progress'}

    def action(self, step, status, **extra):
        data = dict(self.request, step=str(step), DialCallStatus=status, **extra)
        model = self.group.with_user(self.env.ref('connect.user_connect_webhook'))
        return str(model._on_call_action(self.group.id, data))

    def test_member_and_outsider(self):
        for rec in (self.group, self.group.members[0], self.ext):
            self.assertTrue(compat.has_access(rec.with_user(self.first.user), 'read'))
            self.assertFalse(compat.has_access(rec.with_user(self.first.user), 'write'))
            self.assertFalse(compat.has_access(rec.with_user(self.other.user), 'read'))
        member = self.group.with_user(self.first.user)
        self.assertNotIn('members', member.fields_get())
        with self.assertRaises(AccessError):
            member.read(['members'])
        self.assertEqual(member.my_timeout, 7)
        self.assertEqual(self.group.with_user(self.second.user).my_timeout, 12)
        self.assertFalse(compat.has_access(self.group.members[1].with_user(self.first.user), 'read'))
        self.assertEqual(self.group.members.with_user(self.first.user).search([
            ('group_id', '=', self.group.id)]).ids, self.group.members[:1].ids)
        with self.assertRaises(AccessError):
            self.group.with_user(self.first.user)._render(self.request)
        self._grant_group(self.other.user, 'connect.group_admin')
        self.assertTrue(compat.has_access(self.group.with_user(self.other.user), 'write'))

    def _check_group_origin(self, strategy):
        self.env['connect.telnyx.outgoing_callerid'].create({
            'number': '+12025550158', 'friendly_name': 'Office', 'is_default': True})
        self.group.strategy = strategy
        self.first.with_context(no_telnyx_create=True).write({
            'telnyx_sip_enabled': True, 'telnyx_sip_username': 'origin-phone'})
        request = dict(self.request, Caller='sip:origin-phone@example.test')
        result = str(self.ext._render(request))
        self.assertNotIn('origin-phone', result)
        self.assertNotIn(self.first.telnyx_client_username, result)
        self.assertIn(self.second.telnyx_client_username, result)
        self.assertIn('callerId="+12025550158"', result)
        prompt = self.env['connect.telnyx.texml'].with_context(install_mode=True).create({
            'name': 'Backup', 'texml': '<Response><Say>Fallback</Say></Response>'})
        target = self.env['connect.telnyx.exten'].create({
            'number': '8766', 'dst': f'connect.telnyx.texml,{prompt.id}'})
        solo = self.env['connect.telnyx.ring_group'].create({
            'name': 'Solo', 'strategy': strategy, 'members': [(0, 0, {'employee': self.first.id})],
            'fallback_exten': target.id})
        self.assertIn('Fallback', str(solo._render(request)))

    def test_ordered_group_excludes_caller(self):
        self._check_group_origin('ordered')

    def test_parallel_group_excludes_caller(self):
        self._check_group_origin('all')

    def test_order_and_duplicate(self):
        result = str(self.ext._render(self.request))
        self.assertIn(self.first.telnyx_client_username, result)
        self.assertIn('timeout="7"', result)
        second = self.action(0, 'busy')
        self.assertIn(self.second.telnyx_client_username, second)
        self.assertIn('timeout="12"', second)
        self.assertEqual(self.action(0, 'busy'), second)
        self.assertIn('<Hangup', self.action(1, 'no-answer'))
        self.assertIn('<Hangup', self.action(0, 'busy'))

    def _check_recording_change_while_ringing(self, initial, changed):
        settings = self.env['connect.settings'].sudo()
        settings.set_param('telnyx_recording_policy', initial)
        self.channel._telnyx_capture_leg({'CallStatus': 'in-progress'})
        self.assertIn(self.first.telnyx_client_username, str(self.ext._render(self.request)))
        settings.set_param('telnyx_recording_policy', changed)
        dial = ElementTree.fromstring(self.action(0, 'no-answer')).find('Dial')
        self.assertIsNotNone(dial)
        self.assertIn(self.second.telnyx_client_username, dial.findtext('Sip'))
        self.assertEqual(bool(dial.get('record')), initial == 'mandatory')
        leg = self.env['connect.channel'].create({
            'call': self.call.id, 'parent_channel': self.channel.id, 'sid': 'group-answer',
            'status': 'in-progress', 'called_pbx_user': self.second.id, 'called_user': self.second.user.id})
        leg._telnyx_capture_leg({'CallStatus': 'in-progress'})
        self.assertEqual(leg._telnyx_capture_snapshot()['state'], 'automatic' if dial.get('record') else 'off')

    def _check_redaction_while_ringing(self, changed):
        settings = self.env['connect.settings'].sudo()
        settings.set_param('telnyx_verify_requests', True)
        settings.set_param('telnyx_recording_policy', 'mandatory')
        settings.set_param('telnyx_recording_redaction', 'pci')
        self.channel._telnyx_capture_leg({'CallStatus': 'in-progress'})
        self.assertIn('recordingRedaction="pci"', str(self.ext._render(self.request)))
        settings.set_param('telnyx_recording_redaction', changed)
        dial = ElementTree.fromstring(self.action(0, 'no-answer')).find('Dial')
        self.assertEqual(dial.get('recordingRedaction'), 'pci')
        leg = self.env['connect.channel'].create({
            'call': self.call.id, 'parent_channel': self.channel.id, 'sid': 'group-answer',
            'status': 'in-progress', 'called_pbx_user': self.second.id, 'called_user': self.second.user.id})
        leg._telnyx_capture_leg({'CallStatus': 'in-progress'})
        receipts = self.env['connect.recording']
        signed = receipts.with_user(self.env.ref('connect.user_connect_webhook')).with_context(
            telnyx_signed_domain=SIGNED_DOMAIN)
        signed._on_telnyx_recording_status({
            'CallSid': leg.sid, 'RecordingSid': 'protected-receipt',
            'RecordingStatus': 'completed', 'RecordingDuration': '8'})
        rec = receipts.search([('telnyx_recording_id', '=', 'protected-receipt')])
        self.assertEqual(rec.telnyx_redaction_scope, dial.get('recordingRedaction'))

    def test_second_member_keeps_redaction_after_disable(self):
        self._check_redaction_while_ringing('off')

    def test_second_member_keeps_original_redaction_categories(self):
        self._check_redaction_while_ringing('pii')

    def test_second_member_keeps_mandatory_recording(self):
        self._check_recording_change_while_ringing('mandatory', 'off')

    def test_second_member_does_not_start_recording_an_unrecorded_call(self):
        self._check_recording_change_while_ringing('off', 'mandatory')

    def test_parallel_from_number_and_caller_hangup(self):
        self.group.write({'strategy': 'all', 'record_calls': True})
        number = self.env['connect.telnyx.number'].with_context(skip_telnyx_sync=True).create({
            'phone_number': self.call.called, 'destination': 'ring_group', 'ring_group': self.group.id,
        })
        xml = ElementTree.fromstring(str(number._render(self.request)))
        self.assertEqual(len(xml.findall('Dial/Sip')), 2)
        self.assertEqual(xml.find('Dial').get('record'), 'record-from-answer-dual')
        self.assertIn('<Hangup', self.action(0, 'busy', CallStatus='completed'))

    def test_withheld_caller_uses_the_default_number(self):
        callers = self.env['connect.telnyx.outgoing_callerid']
        callers.search([('is_default', '=', True)]).write({'is_default': False})
        callers.create({'number': '+12025550177', 'friendly_name': 'Main', 'is_default': True})
        xml = ElementTree.fromstring(str(self.group._render(dict(self.request, Caller=''))))
        self.assertEqual(xml.find('Dial').get('callerId'), '+12025550177')
        self.assertIn(self.first.telnyx_client_username, xml.findtext('Dial/Sip'))

    def test_legacy_ring_list_survives_group_removal(self):
        flow = self.env['connect.telnyx.callflow'].create({
            'name': 'Group menu', 'ring_group': self.group.id, 'ring_users': [(4, self.other.id)],
        })
        self.first.telnyx_dnd_until = fields.Datetime.now() + timedelta(days=1)
        result = str(flow._render(self.request))
        self.assertIn(self.second.telnyx_client_username, result)
        self.assertNotIn(self.other.telnyx_client_username, result)
        self.assertIn('<Hangup', self.action(1, 'completed'))
        flow.ring_group = False
        self.assertIn(self.other.telnyx_client_username, str(flow._render(self.request)))

    def test_budget_and_fallback(self):
        prompt = self.env['connect.telnyx.texml'].with_context(install_mode=True).create({
            'name': 'Outside', 'code_type': 'texml', 'texml': '<Response><Say>Outside</Say></Response>',
        })
        self.group.fallback_exten = self.env['connect.telnyx.exten'].create({
            'number': '8766', 'dst': f'connect.telnyx.texml,{prompt.id}',
        })
        self.group._render(self.request)
        self.call.telnyx_group_steps = {str(self.group.id): dict(
            self.call.telnyx_group_steps[str(self.group.id)], deadline=0)}
        result = self.action(0, 'no-answer')
        self.assertIn('Outside', result)
        self.assertNotIn('<Dial', result)
        self.assertEqual(self.action(0, 'no-answer'), result)
        self.assertIn('<Hangup', self.action(0, 'busy'))
        self.assertIn('<Hangup', self.action(0, 'no-answer', DialCallSid='different'))
        self.assertIn('<Hangup', str(self.group._render(self.request)))
        self.channel.status = 'completed'
        self.assertIn('<Hangup', self.action(0, 'no-answer'))

    def test_first_request_retry_keeps_fallback_when_nobody_could_ring(self):
        prompt = self.env['connect.telnyx.texml'].with_context(install_mode=True).create({
            'name': 'Outside', 'code_type': 'texml', 'texml': '<Response><Say>Outside</Say></Response>'})
        self.group.fallback_exten = self.env['connect.telnyx.exten'].create({
            'number': '8766', 'dst': f'connect.telnyx.texml,{prompt.id}'})
        members = self.first | self.second
        members.write({'telnyx_dnd_until': fields.Datetime.now() + timedelta(hours=1)})
        result = str(self.group._render(self.request))
        self.assertIn('Outside', result)
        members.write({'telnyx_dnd_until': False})
        self.assertEqual(str(self.group._render(self.request)), result)
        # A menu that leads back to the exhausted group must not loop.
        self.assertIn('<Hangup', str(self.group._render(dict(self.request, attempt='1'))))
        self.channel.status = 'completed'
        self.assertIn('<Hangup', str(self.group._render(self.request)))

    def test_invalid_settings(self):
        for vals in [{'timeout': 4}, {'fallback_exten': self.ext.id},
                     {'members': [(0, 0, {'employee': self.first.id})]}]:
            with self.assertRaises(ValidationError), self.env.cr.savepoint():
                self.group.write(vals)

    def test_members_see_the_extension_of_a_colleague(self):
        self.env['connect.telnyx.outgoing_callerid'].create({
            'number': '+12025550158', 'friendly_name': 'Office', 'is_default': True})
        self.env['connect.telnyx.exten'].create({'number': '8766', 'dst': f'connect.user,{self.other.id}'})
        request = dict(self.request, Caller=self.other._telnyx_credential_uri(self.other.telnyx_client_username))
        dial = ElementTree.fromstring(str(self.ext._render(request))).find('Dial')
        self.assertEqual((dial.get('callerId'), dial.get('fromDisplayName')), ('+12025550158', 'Ext 8766'))
        self.assertTrue(dial.findtext('Sip').endswith('?X-From=8766'))
