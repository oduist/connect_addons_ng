from unittest.mock import patch

from odoo.tests import TransactionCase, new_test_user, tagged
from odoo.tools.binary import BinaryBytes
from twilio.twiml.voice_response import VoiceResponse


@tagged('post_install', '-at_install')
class TestPrompts(TransactionCase):
    def setUp(self):
        super().setUp()
        self.settings = self.env['connect.settings'].sudo()._elevenlabs_settings()
        voice = self.env['connect.elevenlabs_voice'].create({'name': 'Mock', 'voice_id': 'mock_bridge'})
        self.settings.write({'elevenlabs_enabled': True, 'elevenlabs_voice': voice.id})
        self.flow = self.env['connect.twilio.callflow'].create({'name': 'Main', 'prompt_message': 'Welcome'})

    def _ready(self, file):
        file.sudo().write({'file': BinaryBytes(b'ID3Test'), 'filename': 'test.mp3', 'state': 'done'})

    def _user(self, login, **values):
        account = new_test_user(self.env, login=login, name='Ann', groups='base.group_user')
        return self.env['connect.user'].create(dict(
            values, user=account.id, client_enabled=False, voicemail_enabled=True))

    def _spoken(self, method):
        response = VoiceResponse()
        method(response)
        return str(response)

    def test_copy_has_its_own_audio(self):
        original = self.flow.prompt_message_file
        self.assertTrue(original)
        copy = self.flow.copy()
        self.assertTrue(copy.prompt_message_file)
        self.assertNotEqual(copy.prompt_message_file, original)
        # Copies made by earlier versions share the file.
        copy.prompt_message_file = original
        copy.prompt_message = 'Closed today'
        self.assertEqual(original.text, 'Welcome')
        self.assertEqual(copy.prompt_message_file.text, 'Closed today')

    def test_outdated_audio_is_not_played(self):
        self._ready(self.flow.prompt_message_file)
        self.assertIn('<Play>', self._spoken(self.flow.get_prompt_message))
        self.settings.elevenlabs_enabled = False
        self.flow.prompt_message = 'New address'
        self.settings.elevenlabs_enabled = True
        spoken = self._spoken(self.flow.get_prompt_message)
        self.assertNotIn('<Play>', spoken)
        self.assertIn('New address', spoken)

    def test_voicemail_audio_follows_the_name(self):
        user = self._user('el_prompt_name', voicemail_prompt='This is {{user.name}}')
        self._ready(user.voicemail_prompt_file)
        self.assertIn('<Play>', self._spoken(user.get_voicemail_prompt))
        user.user.name = 'Beth'
        spoken = self._spoken(user.get_voicemail_prompt)
        self.assertNotIn('<Play>', spoken)
        self.assertIn('This is Beth', spoken)

    def test_empty_and_broken_voicemail_prompts_leave_no_audio(self):
        user = self._user('el_prompt_empty', voicemail_prompt='Hello')
        file = user.voicemail_prompt_file
        user.voicemail_prompt = False
        self.assertFalse(user.voicemail_prompt_file)
        self.assertFalse(file.exists())
        with patch.object(type(user), 'render_voicemail_prompt', autospec=True, side_effect=TypeError):
            user.voicemail_prompt = 'Broken'
        self.assertFalse(user.voicemail_prompt_file)

    def test_deleted_owner_removes_public_audio(self):
        user = self._user('el_prompt_deleted', voicemail_prompt='Hello')
        files = self.flow.prompt_message_file | user.voicemail_prompt_file
        self.assertEqual(len(files), 2)
        self.flow.unlink()
        user.unlink()
        self.assertFalse(files.exists())

    def test_one_held_prompt_does_not_stop_the_others(self):
        held = self.flow.prompt_message_file
        held.state = 'unknown'
        # Saving the same text keeps the hold and does not fail.
        self.flow.prompt_message = 'Welcome'
        self.assertEqual(held.state, 'unknown')
        # A changed voice cannot reach the held prompt either.
        self.assertIn('Main', self.settings.elevenlabs_regenerate_prompts()['params']['message'])
        self.settings.elevenlabs_enabled = False
        self.flow.prompt_message = 'Changed'
        other = self.env['connect.twilio.callflow'].create({'name': 'Other', 'prompt_message': 'Second'})
        self.assertFalse(other.prompt_message_file)
        self.settings.elevenlabs_enabled = True
        result = self.settings.elevenlabs_regenerate_prompts()
        self.assertIn('Main', result['params']['message'])
        self.assertNotIn('Other', result['params']['message'])
        self.assertEqual(other.prompt_message_file.text, 'Second')
        self.assertEqual(held.text, 'Welcome')

    def test_regeneration_reports_prompts_that_were_not_queued(self):
        self.settings.elevenlabs_voice = False
        self.assertIn('Main', self.settings.elevenlabs_regenerate_prompts()['params']['message'])
        self.assertEqual(self.flow.prompt_message_file.state, 'failed')
