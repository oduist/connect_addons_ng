from datetime import datetime, timezone
import hashlib
import io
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
