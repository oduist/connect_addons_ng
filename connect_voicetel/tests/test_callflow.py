# -*- coding: utf-8 -*-
"""connect.voicetel.callflow tests (moved from the shared core callflow
suite after the provider model separation, ADR-031)."""
from lxml import etree

from odoo import Command
from odoo.tests import tagged
from odoo.addons.connect.system_parameters import set_system_param

from .common import VoiceTelTestCommon


@tagged('at_install', '-post_install')
class TestVoiceTelCallflow(VoiceTelTestCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.callflow = cls.env['connect.voicetel.callflow'].create({
            'name': 'Main IVR',
        })

    def test_create_callflow(self):
        self.assertTrue(self.callflow.id)

    def test_defaults(self):
        self.assertEqual(self.callflow.language, 'en-US')
        self.assertEqual(self.callflow.voice, 'Woman')
        self.assertEqual(self.callflow.gather_input_type, 'dtmf')
        self.assertEqual(self.callflow.gather_timeout, 5)
        self.assertEqual(self.callflow.gather_digits, 1)

    def test_gather_input_type_speech_available(self):
        """The VoiceML callflow offers the speech gather modes."""
        keys = [k for k, _ in self.callflow._fields['gather_input_type'].selection]
        self.assertIn('speech', keys)
        self.assertIn('dtmf speech', keys)

    def test_prompt_is_rendered_without_gather(self):
        """Prompt remains a standalone Say when input collection is disabled."""
        self.callflow.write({
            'gather_input': False,
            'prompt_message': 'Please wait while we connect your call.',
        })

        response = str(self.callflow.render(request={'Caller': 'client:test'}))

        self.assertIn('Please wait while we connect your call.', response)
        self.assertNotIn('<Gather', response)

    def test_prompt_field_is_visible_without_gather(self):
        """Callflow form must expose prompts that are played without Gather."""
        view = self.env.ref('connect_voicetel.view_voicetel_callflow_form')
        arch = etree.fromstring(view.arch_db.encode())
        prompt = arch.xpath("//field[@name='prompt_message']")[0]

        self.assertFalse(
            prompt.xpath("ancestor::group[contains(@attrs, 'gather_input')]")
        )

    def test_invalid_message_is_aligned_with_gather_settings(self):
        """Gather settings and their validation message share one row."""
        view = self.env.ref('connect_voicetel.view_voicetel_callflow_form')
        arch = etree.fromstring(view.arch_db.encode())
        gather_settings = arch.xpath("//group[@string='Gather Settings']")[0]
        invalid_message = arch.xpath(
            "//group[@string='Invalid Input Message']"
        )[0]

        self.assertIs(gather_settings.getparent(), invalid_message.getparent())
        self.assertEqual(
            gather_settings.getparent().get('attrs'),
            "{'invisible': [('gather_input', '=', False)]}"
        )

    def test_callflow_with_choices(self):
        exten = self.env['connect.voicetel.exten'].create({'number': '400'})
        self.callflow.write({
            'choices': [
                Command.create({
                    'choice_digits': '1',
                    'exten': exten.id,
                    'speech': 'sales',
                }),
            ],
        })
        self.assertEqual(len(self.callflow.choices), 1)
        self.assertEqual(self.callflow.choices[0].speech, 'sales')

    def test_callflow_with_ring_users(self):
        user1 = self._create_connect_user('tw_ringuser1')
        self.callflow.write({'ring_users': [Command.set([user1.id])]})
        self.assertEqual(len(self.callflow.ring_users), 1)

    def test_ring_group_voicemail_requires_enabled(self):
        self.callflow.write({
            'voicemail_enabled': False,
            'voicemail_prompt': 'Leave a message.',
        })

        response = self.callflow.voicetel_on_call_action(
            self.callflow.id, {'DialCallStatus': 'no-answer'})

        self.assertNotIn('<Record', str(response))
        self.assertIn('Sorry, I could not connect your call', str(response))

    def test_ring_group_voicemail_enabled_records(self):
        set_system_param(self.env, 'connect.api_url', 'https://odoo.test/')
        self.callflow.write({
            'voicemail_enabled': True,
            'voicemail_prompt': 'Leave a message.',
        })

        response = self.callflow.voicetel_on_call_action(
            self.callflow.id, {'DialCallStatus': 'no-answer'})

        self.assertIn('<Record', str(response))
        self.assertIn('Leave a message.', str(response))

    def test_create_extension_action(self):
        result = self.callflow.create_extension()
        self.assertEqual(result['res_model'], 'connect.voicetel.exten')

    def test_callflow_name_required(self):
        with self.assertRaises(Exception):
            self.env['connect.voicetel.callflow'].create({})
