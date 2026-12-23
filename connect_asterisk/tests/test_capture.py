"""Private SIP metadata, discard, expiration and late event correlation."""
from datetime import timedelta
import time

from odoo import fields
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import new_test_user, tagged
from odoo.addons.connect.compat import binary_content

from .common import AsteriskTestCommon


@tagged('post_install', '-at_install', 'connect_asterisk')
class TestCapture(AsteriskTestCommon):
    def setUp(self):
        super().setUp()
        settings = self.Settings.search([], limit=1)
        settings.asterisk_managed = True
        self.env['connect.asterisk.exten'].create({
            'name': 'Alice', 'number': '101', 'user_id': self.connect_user.id})
        settings.action_pbx_apply()
        self.captures = self.env['connect.asterisk.capture']
        self.captures.search([('slot', '=', 'pbx')])._clear('discarded')
        self.cap = self.captures.browse(self.captures.action_request()['res_id'])
        self.key = self.captures._pending()
        self.assertTrue(self.captures._report(dict(key=self.key, state='begin')))
        self.packet = dict(src='192.0.2.1', dst='0.0.0.0', sport=5060, dport=0, seq=11, code=0,
                           sec=int(time.time()), usec=1000, method='INVITE', dialog='a' * 32,
                           unknown='SECRET')
        self.done = dict(state='done', key=self.key, packets=[self.packet], skipped=0, truncated=False)

    def test_finish_and_expire(self):
        with self.assertRaises(ValidationError):
            self.captures.action_request()
        self.assertTrue(self.captures._report(dict(key=self.key, state='check')))
        self.assertFalse(self.captures._report(self.done))
        self.assertEqual(self.cap.state, 'done')
        self.assertFalse(self.cap.slot)
        self.assertNotIn('SECRET', str(self.cap.packets))
        data = binary_content(self.cap.pcap)
        self.assertTrue(data.startswith(b'\xd4\xc3\xb2\xa1'))
        self.assertIn(b'CSeq: 11 INVITE', data)
        self.assertNotIn(b'SECRET', data)
        self.assertFalse(self.captures._report(self.done))
        self.cap.deadline = fields.Datetime.now() - timedelta(seconds=1)
        self.assertFalse(self.cap.pcap)
        self.captures._expire()
        self.assertEqual(self.cap.state, 'expired')
        self.assertFalse(self.cap.packets)

    def test_rights_and_discard(self):
        employee = new_test_user(self.env, login='trace-capture', groups='base.group_user,connect.group_user')
        admin = new_test_user(self.env, login='capture-admin', groups='base.group_user,connect.group_admin')
        self.captures._report(self.done)
        for action in ('action_request', 'action_refresh', 'action_discard'):
            with self.assertRaises(AccessError):
                getattr(self.cap.with_user(employee), action)()
        with self.assertRaises(AccessError):
            self.cap.with_user(employee).read(['pcap'])
        with self.assertRaises(AccessError):
            self.cap.with_user(admin).write({'packets': []})
        self.assertTrue(self.cap.with_user(admin).pcap)
        self.cap.with_user(admin).action_discard()
        self.assertFalse(self.cap.packets)
        self.assertEqual(self.cap.state, 'discarded')
        self.assertFalse(self.captures._report(self.done))

    def test_bad_values_and_deadline(self):
        for bad in (dict(method='OTHER'), dict(dialog='private@example.com'), dict(sec=1),
                    dict(sport=70000), dict(src='256.0.0.1'), dict(seq=True)):
            with self.assertRaises(ValueError):
                self.captures._report(dict(self.done, packets=[dict(self.packet, **bad)]))
        with self.assertRaises(ValueError):
            self.captures._report(dict(self.done, packets=[self.packet] * 1001))
        self.cap.deadline = fields.Datetime.now() - timedelta(seconds=1)
        self.assertFalse(self.captures._report(self.done))
        self.captures._expire()
        self.assertEqual(self.cap.state, 'failed')
        self.assertFalse(self.cap.packets)

    def _dialog(self):
        event = self._ami_event('Newchannel', 'pcap-phone', channel='PJSIP/101-00000001', exten='102')
        self.Channel._on_ami_new_channel(event)
        self.env['connect.asterisk.trace']._ingest([
            dict(event, Event='VarSet', Variable='PBX_SIPID', Value=self.packet['dialog'])])

    def test_match_before_upload_and_discard(self):
        self._dialog()
        self.captures._report(self.done)
        self.assertEqual(self.cap.trace_ids.kind, 'sip')
        self.assertTrue(self.cap.trace_ids.call_id)
        sip = self.cap.trace_ids
        self.cap.action_discard()
        self.assertFalse(sip.exists())

    def test_match_after_upload_and_deduplicate(self):
        self.captures._report(self.done)
        self.assertFalse(self.cap.trace_ids)
        self._dialog()
        self.cap._match_dialogs()
        self.assertEqual(len(self.cap.trace_ids), 1)
        self.assertIn('192.0.2.1', self.cap.trace_ids.detail)
