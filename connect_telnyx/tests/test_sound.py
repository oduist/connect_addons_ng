from odoo.addons.connect.compat import check_access
from odoo.addons.connect.compat import has_access
import base64
import io
import time
import wave
from unittest.mock import patch
from urllib.parse import urlsplit
from xml.etree import ElementTree

from odoo.exceptions import AccessError, ValidationError
from odoo.tests import HttpCase, new_test_user, tagged

from ..models.texml_response import pretty_xml


def wav_data(value=0):
    output = io.BytesIO()
    with wave.open(output, 'wb') as audio:
        audio.setparams((1, 2, 8000, 0, 'NONE', ''))
        audio.writeframes(bytes([value, 0]) * 800)
    return output.getvalue()


@tagged('post_install', '-at_install')
class TestTelnyxSounds(HttpCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.user = new_test_user(cls.env, login='tnx_sound_listener', groups='connect.group_user')
        cls.sound = cls.env['connect.telnyx.sound'].create({
            'name': 'First', 'audio': base64.b64encode(wav_data()),
        })
        cls.other = cls.env['connect.telnyx.sound'].create({
            'name': 'Second', 'audio': base64.b64encode(wav_data(1)),
        })
        cls.playlist = cls.env['connect.telnyx.playlist'].create({
            'name': 'Greeting', 'lines': [
                (0, 0, {'sound': cls.sound.id, 'sequence': 20}),
                (0, 0, {'sound': cls.other.id, 'sequence': 10}),
            ],
        })

    def test_listener_can_only_read(self):
        for rec in (self.sound, self.playlist, self.playlist.lines):
            listener = rec.with_user(self.user)
            check_access(listener, 'read')
            for operation in ('write', 'create', 'unlink'):
                self.assertFalse(has_access(listener, operation))
        self.assertIn('<audio', self.sound.with_user(self.user).preview)
        with self.assertRaises(AccessError):
            self.sound.with_user(self.user).action_generate()
        self.assertFalse(has_access(self.sound.with_user(self.env.ref('base.public_user')), 'read'))

    def test_wav_integrity(self):
        for data in (b'not audio', wav_data()[:-2], b''):
            with self.assertRaises(ValidationError), self.env.cr.savepoint():
                sound = self.env['connect.telnyx.sound'].create({
                    'name': 'Broken', 'audio': base64.b64encode(data),
                })
                sound.flush_recordset()

    def test_order_and_retry(self):
        flow = self.env['connect.telnyx.callflow'].create({
            'name': 'Audio menu', 'gather_input': True,
            'intro_playlist': self.playlist.id, 'prompt_sound': self.sound.id, 'prompt_message': False,
        })
        xml = str(flow.render())
        root = ElementTree.fromstring(xml)
        self.assertEqual([urlsplit(node.text).path for node in root.findall('Play')],
                         [urlsplit(item._media_url()).path for item in (self.other, self.sound)])
        self.assertTrue(root.find('Gather/Play').text)
        self.assertNotIn(self.sound._signature(int(time.time()) + 900), pretty_xml(xml))
        self.assertNotIn('media_sig=' + urlsplit(root.findtext('Gather/Play')).query.split('media_sig=')[1],
                         pretty_xml(xml))
        retry = ElementTree.fromstring(str(flow.render(params={'invalid_input': True})))
        self.assertFalse(retry.findall('Play'))
        self.assertIsNotNone(retry.find('Gather/Play'))
        with self.assertRaises(ValidationError):
            self.sound.unlink()
        self.playlist.lines.unlink()
        with self.assertRaises(ValidationError):
            self.sound.unlink()

    def test_synthesis_only_on_request(self):
        speech = self.env['connect.telnyx.sound'].create({
            'name': 'Voice', 'source': 'tts', 'voice': 'Polly.Joanna', 'text': 'Welcome',
        })
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            self.env['connect.telnyx.callflow'].create({'name': 'Draft', 'prompt_sound': speech.id})
        with patch.object(type(self.env['connect.settings']), '_telnyx_voice_sample',
                          return_value={'audio': base64.b64encode(wav_data())}) as sample:
            speech.action_generate()
            self.assertIn('<audio', speech.preview)
            self.assertEqual(speech.extension, 'wav')
            sample.assert_called_once()

    def test_public_media_is_bound_to_content_and_time(self):
        url = urlsplit(self.sound._media_url())
        path = url.path + '?' + url.query
        reply = self.url_open(path)
        self.assertEqual(reply.status_code, 200)
        self.assertEqual(reply.content, wav_data())
        self.assertEqual(reply.headers['Content-Type'], 'audio/wav')
        expired = int(time.time()) - 1
        for wrong in [url.path, path + 'a', path.replace('.wav', '.mp3'),
                      path.replace(f'/{self.sound.id}.', f'/{self.other.id}.'),
                      f'{url.path}?expires={expired}&media_sig={self.sound._signature(expired)}']:
            self.assertEqual(self.url_open(wrong).status_code, 404)
        self.sound.audio = base64.b64encode(wav_data(2))
        self.assertEqual(self.url_open(path).status_code, 404)
