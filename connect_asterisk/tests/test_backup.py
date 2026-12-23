from datetime import datetime, timezone
import hashlib
import io
import json
from pathlib import Path
import sqlite3
import tarfile
import tempfile
from unittest.mock import patch, MagicMock

from odoo.tests import TransactionCase, tagged

from ..deploy.backup import snapshot


@tagged('post_install', '-at_install', 'connect_asterisk')
class TestBackup(TransactionCase):

    def test_schedule_and_restore_boundaries(self):
        time = datetime(2026, 12, 31, 23, 58, tzinfo=timezone.utc)
        self.assertEqual(snapshot.next_run(time, 2), datetime(2027, 1, 1, 2, tzinfo=timezone.utc))
        for name in ['template0', 'postgres', '../bad', 'other host=localhost', '--help', '']:
            with self.assertRaises(ValueError):
                snapshot.database_name(name)
        self.assertEqual(snapshot.database_name('opbx_restore1'), 'opbx_restore1')
        with patch.dict('os.environ', {'PBX_OWNER': '0:0', 'ODOO_OWNER': '100:101'}):
            with self.assertRaises(ValueError):
                snapshot.owners()
        with tempfile.TemporaryDirectory() as tmp, patch.object(snapshot, 'TARGET', Path(tmp)):
            for name in ('state', 'spool', 'filestore', 'firewall'):
                (Path(tmp) / name).mkdir()
            snapshot.empty_targets()
            (Path(tmp) / 'state' / 'events.sqlite').touch()
            with self.assertRaises(ValueError):
                snapshot.empty_targets()

    def test_wal_snapshot_and_busy_pbx(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'revision-1').mkdir()
            (root / 'revision-1' / 'checks.json').write_text('{"revision": 8}')
            for link in ['stable', 'current']:
                (root / link).symlink_to('revision-1')
            source = sqlite3.connect(root / 'events.sqlite')
            self.addCleanup(source.close)
            source.execute('PRAGMA journal_mode=WAL')
            source.execute('CREATE TABLE events (id INTEGER PRIMARY KEY AUTOINCREMENT, payload TEXT)')
            old = snapshot.fingerprint(root)
            source.execute("INSERT INTO events(payload) VALUES ('pending')")
            source.commit()
            self.assertNotEqual(snapshot.fingerprint(root), old)
            snapshot.save_events(root / 'events.sqlite', root / 'copy')
            copy = sqlite3.connect(root / 'copy')
            self.addCleanup(copy.close)
            self.assertEqual(copy.execute('SELECT payload FROM events').fetchone(), ('pending',))
            (root / 'state.channels.json').write_text('{"active": true}')
            with self.assertRaises(snapshot.Busy):
                snapshot.fingerprint(root)

    def test_restore_rejects_bad_members_and_receipts(self):
        key = snapshot.PREFIX + '20261201T110000Z-' + 'a' * 32 + '.tar.gz.age'
        client = MagicMock()
        with patch.dict('os.environ', {'BACKUP_BUCKET': 'test'}):
            client.get_object.return_value = {'Body': io.BytesIO(b'changed')}
            with self.assertRaises(ValueError):
                snapshot.read_verified(client, key, hashlib.sha256(b'original').hexdigest())
            with self.assertRaises(ValueError):
                snapshot.read_verified(client, 'recordings/private', 'a' * 64)
        with tempfile.TemporaryDirectory() as tmp:
            for name, kind in [('/tmp/file', tarfile.REGTYPE), ('filestore/file', tarfile.REGTYPE),
                               ('state/active/../../escape', tarfile.REGTYPE),
                               ('spool/monitor/loop', tarfile.SYMTYPE),
                               ('state/active/alias', tarfile.LNKTYPE)]:
                content = io.BytesIO()
                with tarfile.open(fileobj=content, mode='w') as archive:
                    info = tarfile.TarInfo(name)
                    info.type = kind
                    archive.addfile(info)
                content.seek(0)
                with tarfile.open(fileobj=content, mode='r') as archive, self.assertRaises(ValueError):
                    snapshot.unpack(archive, Path(tmp))
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_snapshot_round_trip_and_concurrent_upload(self):
        """Use a real SQLite queue, tar stream and filesystem with the database tools stubbed."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for attr in ('STATE', 'SPOOL', 'FIREWALL', 'FILESTORE', 'TARGET'):
                directory = root / attr
                directory.mkdir()
                self.patch(snapshot, attr, directory)
            state = snapshot.STATE
            active = state / 'revision-8'
            active.mkdir()
            for link in ('stable', 'current'):
                (state / link).symlink_to(active.name)
            (active / 'checks.json').write_text('{"revision":8}')
            for name in ('pjsip.conf', 'extensions.conf'):
                (active / name).write_text('[example]')
            queue = sqlite3.connect(state / 'events.sqlite')
            queue.execute('CREATE TABLE events (id INTEGER PRIMARY KEY AUTOINCREMENT, payload TEXT)')
            queue.close()
            (state / 'state.json').write_text('{}')
            f = snapshot.FILESTORE / 'example' / 'ab' / ('a' * 40)
            f.parent.mkdir(parents=True)
            f.write_bytes(b'123')
            (snapshot.FIREWALL / 'policy.json').write_text('{"revision":"demo"}')
            acl = json.dumps({'id': 'a' * 32, 'rules': {'sip': '192.0.2.0/24'}})
            (snapshot.FIREWALL / 'access.json').write_text(acl)
            for name in ('monitor', 'voicemail'):
                (snapshot.SPOOL / name).mkdir()
            voice = snapshot.SPOOL / 'voicemail' / '101-1.wav'
            voice.write_bytes(b'voicemail')
            audio = snapshot.SPOOL / 'monitor' / '1.wav'
            audio.write_bytes(b'wave')
            marker = audio.with_suffix('.wav.uploaded')
            marker.write_text('4:%d' % audio.stat().st_mtime_ns)
            db = MagicMock()
            cr = db.cursor.return_value.__enter__.return_value
            cr.fetchone.return_value = ('snapshot',)
            cr.fetchall.return_value = [(8, 8)]
            cr.__iter__.return_value = [(f.relative_to(snapshot.FILESTORE / 'example').as_posix(), 3)]
            self.patch(snapshot, 'archive_stream', lambda path, _: tarfile.open(str(path), 'w|gz'))
            path = root / 'archive.tar.gz'

            def run(args, **kw):
                if args[0] == 'pg_dump':
                    Path(args[-2].removeprefix('--file=')).write_bytes(b'dump')

            with patch.dict('os.environ', {'PGDATABASE': 'example', 'PBX_OWNER': '999:999',
                                           'ODOO_OWNER': '100:101'}), patch('psycopg2.connect', return_value=db), \
                    patch.object(snapshot.subprocess, 'run', side_effect=run) as command:
                snapshot.create_snapshot(root, path, 'test')
                data = root / 'unpacked'
                with tarfile.open(path, 'r|gz') as archive:
                    snapshot.unpack(archive, data)
                self.assertEqual(snapshot.check_snapshot(data)['filestore_files'], 1)
                for name in ('state', 'spool', 'filestore', 'firewall'):
                    (snapshot.TARGET / name).mkdir()
                with patch.object(snapshot.os, 'chown'):
                    snapshot.restore(data, 'new_database')
                self.assertEqual((snapshot.TARGET / 'firewall/access.json').read_text(), acl)
                self.assertEqual((snapshot.TARGET / 'state/stable/checks.json').read_text(), '{"revision":8}')
                self.assertEqual((snapshot.TARGET / 'filestore/new_database/ab' / f.name).read_bytes(), b'123')
                for file in (audio, marker):
                    restored = snapshot.TARGET / 'spool/monitor' / file.name
                    self.assertEqual(restored.read_bytes(), file.read_bytes())
                    self.assertEqual(restored.stat().st_mtime_ns, file.stat().st_mtime_ns)

                # The DB snapshot excludes any later successful voicemail upload.
                def concurrent_upload(args, **kw):
                    run(args, **kw)
                    voice.unlink()

                command.side_effect = concurrent_upload
                with self.assertRaises(snapshot.Busy):
                    snapshot.create_snapshot(root, path, 'test')
                before = snapshot.fingerprint(state)
                (state / 'state.json').write_text('{"pending":{}}')
                self.assertNotEqual(snapshot.fingerprint(state), before)

    def test_upload_receipt_requires_complete_readback(self):
        client = MagicMock()
        content = b'encrypted'
        def encrypt(work, path, recipient):
            path.write_bytes(content)
            return {'revision': 8}

        with patch.dict('os.environ', {'BACKUP_BUCKET': 'test', 'AGE_RECIPIENT': 'example'}), \
                patch.object(snapshot, 'storage', return_value=client), \
                patch.object(snapshot, 'create_snapshot', side_effect=encrypt), \
                patch('builtins.print') as receipt:
            client.get_object.return_value = {'Body': io.BytesIO(content[:-1])}
            with self.assertRaises(ValueError):
                snapshot.backup()
            receipt.assert_not_called()
            client.get_object.return_value = {'Body': io.BytesIO(content)}
            snapshot.backup()
            self.assertIn(hashlib.sha256(content).hexdigest(), receipt.call_args.args[0])
