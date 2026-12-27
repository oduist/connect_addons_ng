"""Run with FREESWITCH_TEST_IMAGE=oduist/freeswitch:2.2.5 python3 test_piper_cache.py."""
import hashlib
import io
import os
import subprocess
import time
import unittest
import wave


IMAGE = os.environ.get('FREESWITCH_TEST_IMAGE')


@unittest.skipUnless(IMAGE, 'Set FREESWITCH_TEST_IMAGE to test a FreeSWITCH image with Docker')
class TestPiperCache(unittest.TestCase):
    """Exercise the real Piper cache in a disposable switch without an Odoo backend."""

    def setUp(self):
        self.container = subprocess.check_output([
            'docker', 'run', '--detach', '--rm', '--network=none', '--platform=linux/amd64',
            '-e', 'SOUND_TYPES=', '-e', 'ODOO_WAIT_SECS=0', '-e', 'FS_ESL_PASSWORD=piper-test', IMAGE,
        ], text=True).strip()
        self.addCleanup(
            subprocess.run, ['docker', 'rm', '-f', self.container],
            check=True, stdout=subprocess.DEVNULL)
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline:
            try:
                if self.cli('module_exists mod_piper_tts') == 'true':
                    return
            except subprocess.CalledProcessError:
                # The event socket starts after the entrypoint generates TLS keys.
                pass
            time.sleep(1)
        self.fail('FreeSWITCH did not load mod_piper_tts within 90 seconds')

    def execute(self, *args):
        return subprocess.check_output(
            ['docker', 'exec', self.container, *args], timeout=30, stderr=subprocess.PIPE)

    def cli(self, command):
        return self.execute('fs_cli', '-p', 'piper-test', '-x', command).decode().strip()

    def speak(self, language):
        result = self.cli(f'originate null/loopback &speak(piper|{language}|Bonjour)')
        self.assertTrue(result.startswith('+OK'), result)
        # The SQL-backed channel count can still be zero during call startup.
        call_id = result.split()[-1]
        deadline = time.monotonic() + 60
        while self.cli(f'uuid_exists {call_id}') != 'false':
            if time.monotonic() >= deadline:
                self.fail(f'{language} loopback call did not finish')
            time.sleep(0.5)

    def cache(self):
        files = self.execute('find', '/tmp/piper-tts-cache', '-name', '*.wav')
        entries = {}
        for path in files.decode().splitlines():
            data = self.execute('cat', path)
            with wave.open(io.BytesIO(data)) as audio:
                samples = audio.readframes(audio.getnframes())
            self.assertTrue(samples, f'Empty audio in {path}')
            modified = self.execute('stat', '-c', '%y', path)
            entries[path] = (modified, hashlib.sha256(samples).hexdigest())
        return entries

    def test_same_prompt_switches_language_and_reuses_original(self):
        self.speak('en-US')
        english = self.cache()
        self.assertEqual(len(english), 1)

        self.speak('fr-FR')
        bilingual = self.cache()
        self.assertEqual(len(bilingual), 2, 'French reused the English cache entry')
        self.assertLessEqual(english.items(), bilingual.items(), 'French replaced the English WAV')
        self.assertEqual(len({digest for _, digest in bilingual.values()}), 2,
                         'English and French produced identical audio')

        self.speak('en-US')
        self.assertEqual(self.cache(), bilingual, 'The return call rewrote the cache')


if __name__ == '__main__':
    unittest.main()
