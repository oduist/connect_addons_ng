# -*- coding: utf-8 -*-
"""User TTS prompt rendering: language/voice Say attributes (ADR-037)."""
from odoo.tests import tagged
from jinja2.exceptions import SecurityError
from twilio.twiml.voice_response import VoiceResponse

from .common import TwilioTestCommon


@tagged('at_install', '-post_install')
class TestTwilioUserPrompts(TwilioTestCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.user = cls._create_connect_user(
            'tw_prompts',
            greeting_message='Welcome to my line',
            voicemail_prompt='Leave a message for {{ user.name }}.',
        )

    def test_greeting_default_language_and_voice(self):
        response = VoiceResponse()
        self.user.get_greeting_message(response)
        xml = str(response)
        self.assertIn('language="en-US"', xml)
        self.assertIn('voice="Woman"', xml)
        self.assertIn('Welcome to my line', xml)

    def test_voicemail_prompt_custom_language_and_voice(self):
        self.user.write({'language': 'de-DE', 'voice': 'Polly.Marlene'})
        response = VoiceResponse()
        self.user.get_voicemail_prompt(response)
        xml = str(response)
        self.assertIn('language="de-DE"', xml)
        self.assertIn('voice="Polly.Marlene"', xml)
        self.assertIn('Leave a message for', xml)

    def test_voicemail_prompt_reads_fields_only(self):
        self.user.voicemail_prompt = '{{ user.name }} {{ user.user.login }}'
        self.assertEqual(self.user.render_voicemail_prompt(), '%s tw_prompts' % self.user.name)
        for prompt in ("{{ user.env['ir.config_parameter'] }}", '{{ user.sudo().name }}',
                       "{{ user.write({'greeting_message': 'changed'}) }}"):
            self.user.voicemail_prompt = prompt
            with self.subTest(prompt=prompt), self.assertRaises(SecurityError):
                self.user.render_voicemail_prompt()
        self.assertEqual(self.user.greeting_message, 'Welcome to my line')

    def test_empty_voicemail_prompt_still_records(self):
        self.user.voicemail_prompt = False
        response = VoiceResponse()
        self.user.render_voicemail(response, {}, {})
        xml = str(response)
        self.assertNotIn('<Say', xml)
        self.assertIn('<Record', xml)

    def test_broken_voicemail_prompt_still_records(self):
        # An employee without an extension has False in that field.
        for prompt in ('{{ user.sudo().name }}', "{{ 'Extension ' + user.twilio_exten_number }}", '{{ 1 / 0 }}'):
            self.user.voicemail_prompt = prompt
            response = VoiceResponse()
            with self.subTest(prompt=prompt):
                with self.assertLogs('odoo.addons.connect_twilio.models.user', 'ERROR'):
                    self.user.render_voicemail(response, {}, {})
                self.assertNotIn('<Say', str(response))
                self.assertIn('<Record', str(response))
