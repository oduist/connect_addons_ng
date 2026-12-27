"""Managed PBX health, administrator notification isolation and history."""
from datetime import timedelta
import time
from unittest.mock import patch

from lxml import etree

from odoo import fields
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import TransactionCase, new_test_user, tagged

from ..models.diagnostics import HEALTH


@tagged('post_install', '-at_install', 'connect_asterisk')
class TestDiagnostics(TransactionCase):
    def setUp(self):
        super().setUp()
        self.health = self.env[HEALTH]
        self.health.search([]).unlink()
        self.settings = self.env['connect.settings'].search([], limit=1)
        self.settings.write({'asterisk_enabled': True, 'asterisk_managed': True, 'asterisk_low_space': 1024})
        self.trunk = self.env['connect.asterisk.trunk'].create({'name': 'Test Provider', 'host': 'pbx.example'})
        self.peer = 'provider-' + str(self.trunk.id)
        self.sample = {'free_mb': 2048, 'media_free_mb': 4096,
                       'disk': dict(config=1024, events=2048, logs=0, recordings=1048576,
                                    voicemail=0, partial=True),
                       'peers': [dict(peer=self.peer, state='registered', latency_ms=51.11),
                                 dict(peer='201', state='offline')]}

    def report(self):
        self.settings.write(self.settings._pbx_health(self.sample))

    def test_loss_recovery_and_sampling(self):
        admin = new_test_user(self.env, login='health-admin', groups='base.group_user,connect.group_admin')
        employee = new_test_user(self.env, login='health-staff', groups='base.group_user,connect.group_user')
        with patch.object(type(self.env['bus.bus']), '_sendone') as send:
            self.report()
            self.report()
            self.assertEqual(self.health.search_count([]), 4)
            self.assertIn('Recordings: 1.00 MiB', self.settings.asterisk_storage)
            self.assertIn('Partial scan', self.settings.asterisk_storage)
            latest = self.health.search([('provider_id', '=', self.trunk.id)])
            self.assertEqual(latest.latency_ms, 51.11)
            latest.observed_at -= timedelta(minutes=6)
            self.report()
            self.assertFalse(latest.current)
            self.sample['peers'][0]['state'] = 'rejected'
            self.sample['media_free_mb'] = 300
            self.report()
            self.report()
            self.assertEqual(self.health.search_count([('alert', '=', 'loss')]), 2)
            self.sample['peers'][0]['state'] = 'registered'
            self.sample['media_free_mb'] = 1024
            self.report()
            self.assertEqual(self.health.search_count([('alert', '=', 'recovery')]), 2)
            messages = [(c.args[0], c.args[2]) for c in send.call_args_list
                        if c.args[1] == 'simple_notification']
            self.assertEqual(len([m for p, m in messages if p == admin.partner_id]), 4)
            self.assertNotIn(employee.partner_id, [p for p, m in messages])
        with self.assertRaises(AccessError):
            self.health.with_user(employee).search_read([], ['state'])
        with self.assertRaises(AccessError):
            latest.with_user(admin).write({'state': 'offline'})
        self.assertIn('asterisk_storage', self.settings.with_user(admin).fields_get())
        self.assertNotIn('asterisk_storage', self.settings.with_user(employee).fields_get())

    def test_integrity_retirement_and_retention(self):
        self.report()
        for malformed in (['bad'], [{'peer': '201', 'state': 'registered', 'latency_ms': float('nan')}],
                          [self.sample['peers'][0]] * 2):
            with self.assertRaises(ValueError):
                self.settings._pbx_health(dict(self.sample, peers=malformed))
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            self.settings.asterisk_low_space = 0
        self.settings._pbx_health({'free_mb': 5000})
        self.assertEqual(self.health.search_count([('current', '=', True)]), 4)
        self.settings._pbx_health(dict(self.sample, peers=[]))
        old = self.health.search([('current', '=', False)])
        self.assertEqual(len(old), 2)
        old.write({'observed_at': fields.Datetime.now() - timedelta(days=31)})
        self.health._expire_health()
        self.assertFalse(old.exists())

    def test_short_registration_replay_and_contact_scope(self):
        self.report()
        t = time.time()
        event = dict(AOR='201', ContactStatus='Reachable', EventTime=t)
        self.health._contact(event)
        self.health._contact(dict(event, ContactStatus='Removed', EventTime=t + 1))
        self.health._contact(event)
        self.health._contact(dict(event, AOR=self.peer))
        self.assertEqual(self.health.search([('peer', '=', '201')]).mapped('state'),
                         ['offline', 'registered', 'offline'])
        self.assertEqual(self.health.search_count([('alert', '!=', False)]), 0)

    def test_heartbeat_timeout(self):
        self.report()
        self.settings.asterisk_health_seen -= timedelta(minutes=4)
        self.health._check_agent()
        self.health._check_agent()
        self.report()
        self.assertEqual(self.health.search([('kind', '=', 'agent')]).mapped('alert'),
                         ['recovery', 'loss', False])

    def test_charts_use_intervals_the_web_client_accepts(self):
        # The web client raises an error on any other interval.
        accepted = {'year', 'quarter', 'month', 'week', 'day'}
        views = self.env['ir.ui.view'].search([('type', '=', 'graph'), ('model', '=like', 'connect.asterisk.%')])
        self.assertTrue(views)
        for view in views:
            for node in etree.fromstring(view.arch).iterfind('.//field[@interval]'):
                self.assertIn(node.get('interval'), accepted, view.name)
