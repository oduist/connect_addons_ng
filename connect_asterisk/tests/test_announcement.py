from datetime import timedelta
import json
from unittest.mock import patch

from odoo import fields
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import new_test_user, tagged

from .common import AsteriskTestCommon
from .test_routing import greeting


@tagged('post_install', '-at_install', 'connect_asterisk')
class TestVoiceAnnouncement(AsteriskTestCommon):
    def setUp(self):
        super().setUp()
        self.admin = new_test_user(self.env, login='notice-admin', groups='base.group_user,connect.group_admin')
        self.staff = new_test_user(self.env, login='notice-staff', groups='base.group_user,connect.group_user')
        self.model = self.env['connect.asterisk.announcement'].with_user(self.admin)
        self.contacts = self.env['connect.asterisk.announcement.contact'].with_user(self.admin)
        self.jobs = self.env['connect.asterisk.announcement.attempt'].sudo()
        self.s = self.Settings.sudo().search([], limit=1)
        self.s.write(dict(asterisk_managed=True, asterisk_pbx_capabilities=['announcements'],
                          asterisk_announcement_session='a' * 32, asterisk_health_seen=fields.Datetime.now()))
        self.env['connect.asterisk.exten'].create(dict(name='Phone', number='101', user_id=self.connect_user.id))
        trunk = self.env['connect.asterisk.trunk'].create(dict(name='Private', host='pbx.example'))
        prompt = self.env['connect.asterisk.sound'].create(dict(name='Notice', audio=greeting()))
        self.route = self.env['connect.asterisk.route'].create(dict(name='Alerts', trunk_id=trunk.id, prefix='+1555',
            caller_id='+15550101011', direction='out', length=11, strip=1, announcement_sound_id=prompt.id))
        self.contact = self.contacts.create(dict(name='Alpha', number='+15550101111', evidence='Enrollment QA1'))
        self.other = self.contacts.create(dict(name='Beta', number='+15550101112', evidence='Enrollment QA2'))
        self.contact.action_confirm()
        self.other.action_confirm()
        self._publish()

    def _publish(self):
        self.s.action_pbx_apply()
        self.s.asterisk_pbx_applied = self.s.asterisk_pbx_revision_id.id

    def _campaign(self, contacts=None):
        return self.model.create(dict(name='Maintenance notice', route_id=self.route.id,
                                      verified=True, contact_ids=[(6, 0, (contacts or self.contact).ids)]))

    def _offer(self, nonce='b' * 32):
        return self.model.sudo()._offer(self.s, self.s.asterisk_pbx_applied, nonce)

    def test_only_admin_and_no_import_activation(self):
        batch = self._campaign()
        for rec in (batch, self.contact, self.jobs):
            user = rec.with_user(self.staff)
            for fn in (lambda: user.search([]), lambda: user.create({})):
                with self.assertRaises(AccessError):
                    fn()
        for fn in (batch.with_user(self.staff).action_review, batch.with_user(self.staff).action_start,
                   self.contact.with_user(self.staff).action_block, self.contact.unlink,
                   lambda: self.jobs.with_user(self.admin).create({})):
            with self.assertRaises(AccessError):
                fn()
        with self.assertRaises(ValidationError):
            self.contacts.create(dict(name='Bad', number='+15550101234', state='approved'))
        with self.assertRaises(ValidationError):
            batch.write(dict(state='running'))
        with self.assertRaises(ValidationError):
            self.contact.number = '+15550101234'
        draft = self.contacts.with_context(default_state='approved').create(dict(name='New', number='+15550101234'))
        self.assertEqual(draft.state, 'draft')
        with self.assertRaises(ValidationError):
            draft.action_confirm()
        with self.assertRaises(ValidationError):
            self._campaign(draft).action_review()
        with self.assertRaises(ValidationError):
            batch.action_start()
        self.assertFalse(self._offer())

    def test_explicit_review_one_at_a_time_and_suppression(self):
        batch = self._campaign(self.contact | self.other)
        future = self._campaign()
        for rec in (batch, future):
            rec.action_review()
        self.assertFalse(self._offer())
        self.assertEqual(batch.state, 'ready')
        self.assertEqual(len(batch.attempt_ids), 2)
        self.assertNotIn(self.contact.number, self.s.asterisk_pbx_revision_id.snapshot)
        batch.action_start()
        self.assertFalse(self._offer(''))
        cmd = self._offer()
        self.assertEqual(cmd['number'], self.contact.number)
        self.assertEqual(cmd['route'], self.route.id)
        self.assertFalse(self._offer())
        self.jobs._observe(dict(Ref=cmd['ref'], State='answered'))
        self.jobs._observe(dict(Ref=cmd['ref'], State='refused'))
        self.jobs._observe(dict(Ref=cmd['ref'], State='ended'))
        self.assertEqual(self.contact.state, 'blocked')
        self.assertTrue(self.contact.recipient_refusal)
        self.assertEqual(future.attempt_ids.state, 'skipped')
        self.assertEqual(batch.attempt_ids[0].state, 'refused')
        with self.assertRaises(ValidationError):
            self.contact.action_confirm()
        self.assertFalse(self._offer())
        sent = batch.attempt_ids[0].sent_at
        with patch.object(fields.Datetime, 'now', return_value=sent + timedelta(seconds=30)):
            self.assertFalse(self._offer())
        with patch.object(fields.Datetime, 'now', return_value=sent + timedelta(seconds=31)):
            next_cmd = self._offer()
        self.assertEqual(next_cmd['number'], self.other.number)
        self.jobs._observe(dict(Ref=next_cmd['ref'], State='confirmed'))
        self.jobs._observe(dict(Ref=next_cmd['ref'], State='failed'))
        self.assertEqual(batch.attempt_ids[1].state, 'confirmed')
        self.assertEqual(batch.state, 'finished')
        self.assertFalse(self._offer())

    def test_session_window_and_revision_change_pause(self):
        batch = self._campaign()
        batch.action_review()
        batch.action_start()
        self.s.asterisk_announcement_session = 'd' * 32
        self.assertFalse(self._offer())
        self.assertEqual(batch.state, 'paused')
        batch.action_start()
        batch._transition(until=fields.Datetime.now() - timedelta(seconds=2))
        self.model._expire()
        self.assertEqual(batch.state, 'paused')
        batch.action_start()
        self._publish()
        self.assertFalse(self._offer())
        self.assertEqual(batch.state, 'paused')
        with self.assertRaises(ValidationError):
            batch.action_start()
        batch.action_cancel()
        self.assertEqual(batch.state, 'cancelled')
        self.assertEqual(batch.attempt_ids.state, 'skipped')

    def test_unconfirmed_attempt_is_not_replayed(self):
        batch = self._campaign(self.contact | self.other)
        batch.action_review()
        batch.action_start()
        cmd = self._offer()
        first = self.jobs.search([('ref', '=', cmd['ref'])])
        first.sent_at -= timedelta(minutes=6)
        self.model._expire()
        self.assertEqual(first.state, 'unknown')
        self.assertEqual(batch.state, 'paused')
        batch.action_start()
        self.assertEqual(self._offer()['number'], self.other.number)
        self.jobs._observe(dict(Ref=cmd['ref'], State='refused'))
        self.assertEqual(first.state, 'refused')
        self.assertEqual(self.contact.state, 'blocked')

    def test_prefix_order_and_route_guards(self):
        self.assertIn('announcement', json.loads(self.s.asterisk_pbx_revision_id.snapshot)['routes'][0])
        with self.assertRaises(ValidationError):
            self.route.strip = 2
            self.s._pbx_snapshot()
        self.route.strip = 1
        self.s.asterisk_pbx_capabilities = []
        with self.assertRaises(ValidationError):
            self._publish()
        self.s.asterisk_pbx_capabilities = ['announcements']
        self.route.create(dict(name='Earlier', trunk_id=self.route.trunk_id.id, direction='out',
                               sequence=1, prefix='+1'))
        self._publish()
        with self.assertRaises(ValidationError):
            self._campaign().action_review()
        self.route.active = False
        with self.assertRaises(ValidationError):
            self._campaign().action_review()

    def test_manual_block_and_cancel_skip_queued_contacts(self):
        batch = self._campaign(self.contact | self.other)
        batch.action_review()
        self.contact.action_block()
        self.assertEqual(batch.attempt_ids[0].state, 'skipped')
        batch.action_start()
        batch.action_pause()
        self.assertFalse(self._offer())
        batch.action_start()
        job = self._offer()
        self.assertEqual(job['number'], self.other.number)
        batch.action_cancel()
        self.jobs._observe(dict(Ref=job['ref'], State='played'))
        self.assertEqual(batch.state, 'cancelled')
        self.assertEqual(batch.attempt_ids[1].state, 'played')
