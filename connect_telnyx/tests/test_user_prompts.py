# -*- coding: utf-8 -*-
"""User TTS prompt rendering: language/voice Say attributes (ADR-037)."""
from unittest.mock import patch

from jinja2.exceptions import SecurityError

from odoo.exceptions import ValidationError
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
        cls.user = cls._create_web_phone_user(
            'tx_prompts',
            greeting_message='Welcome to my line',
            voicemail_prompt='Leave a message for {{ user.name }}.',
        )

    def _store_prompt(self, prompt):
        """Keep a prompt from before the validation."""
        self.env['base'].flush()
        self.env.cr.execute('UPDATE connect_user SET voicemail_prompt = %s WHERE id = %s', [prompt, self.user.id])
        self.user.invalidate_cache(['voicemail_prompt'])

    def test_broken_voicemail_prompt_is_refused_on_save(self):
        for prompt, message in (
                ('Hi\n{{ user.name', 'line 2'), ('{% if user.name %}Hi', 'line 1'), ('{{ user.name|nofilter }}', 'nofilter'),
                ('{{ user.sudo().name }}', 'only read fields'), ('{{ user.env.cr }}', 'only read fields'),
                ('{% if user.voice %}{{ user.user.partner_id.unlink() }}{% endif %}', 'only read fields'),
                ('{% set me = user %}{{ me.sudo() }}', 'only read fields'),
                ('{{ user.write.__globals__["x"] }}', 'only read fields')):
            with self.subTest(prompt=prompt), self.assertRaisesRegex(ValidationError, message), \
                    self.env.cr.savepoint():
                self.user.voicemail_prompt = prompt
        # A text method and an empty value are fine. A call can start before every field is set.
        for prompt in ('{{ user.name.upper() }}', '{{ user.user.partner_id.name }}', '{{ user.voice + "!" }}', False):
            self.user.voicemail_prompt = prompt
            self.assertEqual(self.user.voicemail_prompt, prompt)

    def test_prompt_of_another_provider_is_not_checked(self):
        prompt = '{{ user.sudo().name }}'
        other = self._create_connect_user('tx_other_provider', telnyx_client_enabled=False)
        with patch.object(type(other), '_telnyx_is_only_provider', return_value=False):
            other.voicemail_prompt = prompt
            self.assertEqual(other.voicemail_prompt, prompt)
            with self.assertRaises(ValidationError):
                self.user.voicemail_prompt = prompt

    def test_stored_broken_prompt_does_not_block_other_changes(self):
        self._store_prompt('{{ user.name')
        self.user.write({'greeting_message': 'Hello', 'voicemail_enabled': True})
        self.assertEqual(self.user.greeting_message, 'Hello')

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
        self.user._telnyx_render_voicemail(response, {}, {})
        record = response.element.find('Record')
        self.assertTrue(record.get('action').endswith('/telnyx/webhook/callaction'))
        self.assertEqual(record.get('method'), 'POST')

    def test_blank_voicemail_prompt_only_records(self):
        self.user.voicemail_prompt = False
        response = VoiceResponse()
        self.user._telnyx_render_voicemail(response, {}, {})
        self.assertEqual([element.tag for element in response.element], ['Record'])

    def test_voicemail_prompt_cannot_reach_python_internals(self):
        self._store_prompt('{{ user.write.__globals__["x"] }}')
        with self.assertRaises(SecurityError):
            self.user._telnyx_render_voicemail_prompt()

    def test_voicemail_prompt_cannot_reach_the_orm(self):
        for prompt in ('{{ user.env["res.users"].sudo().search([]) }}', '{{ user.sudo().unlink() }}'):
            self._store_prompt(prompt)
            with self.subTest(prompt=prompt), self.assertRaises(SecurityError):
                self.user._telnyx_render_voicemail_prompt()
        self.assertTrue(self.user.exists())

    def test_broken_voicemail_prompt_still_records(self):
        for prompt in ('{{ user.name', '{{ user.sudo() }}', '{{ user.name + 1 }}', '{{ 1 / 0 }}'):
            self._store_prompt(prompt)
            response = VoiceResponse()
            with self.subTest(prompt=prompt), self.assertLogs(
                    'odoo.addons.connect_telnyx.models.user', level='ERROR'):
                self.user._telnyx_render_voicemail(response, {}, {})
            self.assertEqual([element.tag for element in response.element], ['Record'])

    def test_script_functions_see_imports_and_the_request(self):
        app = self.env['connect.telnyx.texml'].with_context(install_mode=True).create({
            'name': 'Script', 'code_type': 'texpy', 'texpy': (
                'import json\n'
                'def greeting():\n'
                '    return json.dumps(request.get("From", ""))\n'
                'response = texml.VoiceResponse()\n'
                'response.say(greeting())\n'
                'self.texml = response\n')})
        self.assertIn('+12025550129', app._render_python({'From': '+12025550129'}))
