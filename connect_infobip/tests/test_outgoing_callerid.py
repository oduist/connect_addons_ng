# -*- coding: utf-8 -*-
"""connect.infobip.outgoing_callerid tests (E.164 + single-default logic,
deliberately duplicated per ADR-031/ADR-036)."""
from unittest.mock import patch

from odoo.exceptions import ValidationError
from odoo.tests import tagged

from .common import InfobipTestCommon


@tagged('at_install', '-post_install')
class TestInfobipOutgoingCallerid(InfobipTestCommon):

    def test_create_valid(self):
        rec = self.env['connect.infobip.outgoing_callerid'].create({
            'number': '+15550001111',
            'friendly_name': 'Main',
        })
        self.assertTrue(rec.id)
        self.assertIn('+15550001111', rec.name)

    def test_search_by_name(self):
        Model = self.env['connect.infobip.outgoing_callerid']
        rec = Model.create({'number': '+15550001111', 'friendly_name': 'Front desk'})
        for term in ('0001111', 'front'):
            self.assertIn(rec, Model.search([('name', 'ilike', term)]))
            self.assertIn(rec.id, [res[0] for res in Model.name_search(term)])
        self.assertNotIn(rec, Model.search([('name', 'not ilike', 'front')]))

    def test_e164_constraint(self):
        with self.assertRaises(ValidationError):
            self.env['connect.infobip.outgoing_callerid'].create({
                'number': '15550001111',
                'friendly_name': 'No Plus',
            })
        with self.assertRaises(ValidationError):
            self.env['connect.infobip.outgoing_callerid'].create({
                'number': '+1555000BAD',
                'friendly_name': 'Letters',
            })

    def test_single_default(self):
        first = self.env['connect.infobip.outgoing_callerid'].create({
            'number': '+15550001111',
            'friendly_name': 'One',
            'is_default': True,
        })
        second = self.env['connect.infobip.outgoing_callerid'].create({
            'number': '+15550002222',
            'friendly_name': 'Two',
            'is_default': True,
        })
        self.assertTrue(second.is_default)
        self.assertFalse(first.is_default)

    def test_unique_number(self):
        self.env['connect.infobip.outgoing_callerid'].create({
            'number': '+15550003333',
            'friendly_name': 'Uniq',
        })
        with self.assertRaises(Exception):
            self.env['connect.infobip.outgoing_callerid'].create({
                'number': '+15550003333',
                'friendly_name': 'Dup',
            })

    def test_sync_keeps_the_name_and_a_default(self):
        CallerId = self.env['connect.infobip.outgoing_callerid']
        CallerId.search([]).unlink()
        released, kept = CallerId.create([
            {'number': '+15550001111', 'number_key': 'K1', 'friendly_name': 'Old', 'is_default': True},
            {'number': '+15550002222', 'number_key': 'K2', 'friendly_name': 'Sales'}])
        with patch.object(type(self.settings), '_infobip_list_numbers', autospec=True,
                          return_value=[{'numberKey': 'K2', 'number': '15550002222'}]):
            CallerId.sudo().sync()
        self.assertFalse(released.exists())
        self.assertEqual(kept.friendly_name, 'Sales')
        self.assertTrue(kept.is_default)

    def test_released_number_takes_its_message_configuration(self):
        Number = self.env['connect.infobip.number'].sudo().with_context(skip_infobip_sync=True)
        manual, released = Number.create([
            {'phone_number': '+15550001111'},
            {'phone_number': '+15550002222', 'number_key': 'K2'}])
        config = self.env['connect.infobip.message_configuration'].create({'number': released.id})
        with patch.object(type(self.settings), '_infobip_list_numbers', autospec=True,
                          return_value=[{'number': '15550003333'}]):
            Number.sync()
        self.assertEqual(manual.phone_number, '+15550001111')
        self.assertTrue(released.exists())
        with patch.object(type(self.settings), '_infobip_list_numbers',
                          autospec=True, return_value=[]):
            Number.sync()
        self.assertTrue(manual.exists())
        self.assertFalse(released.exists())
        self.assertFalse(config.exists())

    def test_auto_sync_off_leaves_infobip_numbers_alone(self):
        Number = self.env['connect.infobip.number'].sudo()
        Number.search([]).unlink()
        listed = [{'numberKey': 'K1', 'number': '15550001111', 'capabilities': ['SMS', 'VOICE']}]
        # The first sync creates the number, the later ones update it.
        for enabled, pushes in [(False, 0), (False, 0), (True, 1)]:
            self.settings.set_param('infobip_auto_sync', enabled)
            with patch.object(type(self.settings), '_infobip_list_numbers',
                              autospec=True, return_value=listed), \
                    patch.object(type(Number), '_update_infobip_number',
                                 autospec=True) as update:
                Number.sync()
            self.assertEqual(update.call_count, pushes)
            self.assertEqual(Number.search([]).phone_number, '+15550001111')

    def test_number_setup_updates_what_already_exists(self):
        self.settings.set_param('infobip_calls_configuration_id', 'cfg-1')
        number = self.env['connect.infobip.number'].with_context(
            skip_infobip_sync=True).create({
                'phone_number': '+15550001111', 'number_key': 'K1',
                'capabilities': 'SMS,VOICE'})
        calls = []

        def api(settings, method, path, payload=None, params=None, timeout=20):
            calls.append((method, path, payload))
            if method == 'GET':
                return {'configurations': [{'key': 'C1', 'action': {'type': 'PULL'}}]}
            if method == 'POST':
                raise ValidationError('Infobip API returned HTTP 400')
            return {}

        with patch.object(type(self.settings), '_infobip_api_request',
                          autospec=True, side_effect=api):
            number._update_infobip_number()
        self.assertEqual([call[:2] for call in calls], [
            ('GET', '/numbers/2/numbers/K1/sms'), ('PUT', '/numbers/2/numbers/K1/sms'),
            ('POST', '/numbers/2/numbers/K1/voice'), ('PUT', '/numbers/2/numbers/K1/voice')])
        self.assertEqual(calls[1][2]['key'], 'C1')
        self.assertEqual(calls[1][2]['action']['contentType'], 'JSON')
        self.assertEqual(calls[3][2]['action']['callsConfigurationId'], 'cfg-1')
