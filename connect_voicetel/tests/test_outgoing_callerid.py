# -*- coding: utf-8 -*-
"""connect.voicetel.outgoing_callerid tests (moved from the shared core
suite after the provider model separation, ADR-031)."""
from odoo.tests import tagged
from odoo.exceptions import ValidationError

from .common import VoiceTelTestCommon


@tagged('at_install', '-post_install')
class TestVoiceTelOutgoingCallerid(VoiceTelTestCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.Cid = cls.env['connect.voicetel.outgoing_callerid'].with_context(
            skip_validation=True)

    def test_create_callerid(self):
        cid = self.Cid.create({
            'friendly_name': 'Main', 'number': '+15550001111',
        })
        self.assertTrue(cid.id)
        self.assertIn('+15550001111', cid.name)

    def test_number_e164_constraint(self):
        with self.assertRaises(ValidationError):
            self.Cid.create({
                'friendly_name': 'Bad', 'number': '0795001122',
            })

    def test_number_unique(self):
        self.Cid.create({'friendly_name': 'A', 'number': '+15550002222'})
        with self.assertRaises(Exception):
            self.Cid.create({'friendly_name': 'B', 'number': '+15550002222'})

    def test_is_default_reset(self):
        """Setting a new default clears the flag on other records."""
        a = self.Cid.create({
            'friendly_name': 'A', 'number': '+15550003333',
            'callerid_type': 'number', 'is_default': True,
        })
        b = self.Cid.create({
            'friendly_name': 'B', 'number': '+15550004444',
            'callerid_type': 'number',
        })
        b.is_default = True
        self.assertFalse(a.is_default)
        self.assertTrue(b.is_default)

    def test_user_link(self):
        cid = self.Cid.create({
            'friendly_name': 'U', 'number': '+15550005555',
        })
        user = self._create_connect_user('tw_ciduser1',
                                         voicetel_outgoing_callerid=cid.id)
        self.assertEqual(cid.callerid_users, user)

    def test_search_box_finds_number_and_name(self):
        cid = self.Cid.create({'friendly_name': 'Support line', 'number': '+15550006666'})
        self.assertIn(cid, self.Cid.search([('name', 'ilike', '0006666')]))
        self.assertIn(cid, self.Cid.search([('name', 'ilike', 'support LINE')]))
        self.assertNotIn(cid, self.Cid.search([('name', 'not ilike', 'support')]))

    def test_owned_number_added_by_hand_can_be_deleted(self):
        self.env['connect.settings'].set_param('voicetel_auto_sync', True)
        cid = self.Cid.create({
            'friendly_name': 'Typo', 'number': '+15550007777', 'callerid_type': 'number'})
        cid.unlink()
        self.assertFalse(cid.exists())
        synced = self.Cid.create({
            'friendly_name': 'Owned', 'number': '+15550007778',
            'callerid_type': 'number', 'sid': 'PNowned'})
        with self.assertRaises(ValidationError):
            synced.unlink()
