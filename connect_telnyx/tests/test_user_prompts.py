# -*- coding: utf-8 -*-
"""User TTS prompt rendering: language/voice Say attributes (ADR-037)."""
from jinja2.exceptions import SecurityError

from odoo.tests import tagged

from ..models.texml_response import VoiceResponse
from .common import TelnyxTestCommon


@tagged('at_install', '-post_install')
class TestTelnyxUserPrompts(TelnyxTestCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env['connect.settings'].sudo().set_param(
            'telnyx_system_voice', 'Polly.Joanna')
        cls.user = cls._create_connect_user(
            'tx_prompts',
            greeting_message='Welcome to my line',
            voicemail_prompt='Leave a message for {{ user.name }}.',
        )

    def test_greeting_default_language_and_voice(self):
        response = VoiceResponse()
        self.user.get_telnyx_greeting_message(response)
        xml = str(response)
        self.assertIn('language="en-US"', xml)
        self.assertIn('voice="Polly.Joanna"', xml)
        self.assertIn('Welcome to my line', xml)

    def test_voicemail_prompt_custom_language_and_voice(self):
        self.user.write({'language': 'fr-FR', 'voice': 'Polly.Lea'})
        response = VoiceResponse()
        self.user.get_telnyx_voicemail_prompt(response)
        xml = str(response)
        self.assertIn('language="fr-FR"', xml)
        self.assertIn('voice="Polly.Lea"', xml)
        self.assertIn('Leave a message for', xml)

    def test_voicemail_ends_after_one_message(self):
        response = VoiceResponse()
        self.user.telnyx_render_voicemail(response, {}, {})
        record = response.element.find('Record')
        self.assertTrue(record.get('action').endswith('/telnyx/webhook/callaction'))
        self.assertEqual(record.get('method'), 'POST')

    def test_blank_voicemail_prompt_only_records(self):
        self.user.voicemail_prompt = False
        response = VoiceResponse()
        self.user.telnyx_render_voicemail(response, {}, {})
        self.assertEqual([element.tag for element in response.element], ['Record'])

    def test_voicemail_prompt_cannot_reach_python_internals(self):
        self.user.voicemail_prompt = '{{ user.write.__globals__["x"] }}'
        with self.assertRaises(SecurityError):
            self.user.telnyx_render_voicemail_prompt()

    def test_voicemail_prompt_cannot_reach_the_orm(self):
        for prompt in ('{{ user.env["res.users"].sudo().search([]) }}', '{{ user.sudo().unlink() }}'):
            self.user.voicemail_prompt = prompt
            with self.subTest(prompt=prompt), self.assertRaises(SecurityError):
                self.user.telnyx_render_voicemail_prompt()
        self.assertTrue(self.user.exists())
