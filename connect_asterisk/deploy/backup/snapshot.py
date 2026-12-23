"""Encrypted, version-matched Oduist PBX and Odoo backups. Run outside Odoo."""
import argparse
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import time
from urllib.parse import urlsplit
import uuid


STATE = Path('/var/lib/connect-asterisk')
SPOOL = Path('/var/spool/asterisk')
FIREWALL = Path('/var/lib/oduist-firewall')
FIREWALL_FILES = ('policy.json', 'access.json')
FILESTORE = Path('/var/lib/odoo/filestore')
TARGET = Path('/restore')
PREFIX = 'oduist-pbx/backups/'
DB_NAME = re.compile(r'[a-zA-Z0-9][a-zA-Z0-9_-]{0,62}')
ATTACHMENT = re.compile(r'[a-f0-9]{2,3}/[a-f0-9]{40}')
REV_DIR = re.compile(r'revision-[a-zA-Z0-9_-]{1,60}')
KEY = re.compile(PREFIX + r'[0-9]{8}T[0-9]{6}Z-[a-f0-9]{32}\.tar\.gz\.age')
BLOCK = 1024 * 1024


class Busy(Exception):
    """Retry after calls, PBX updates or uploads have settled."""


def database_name(value):
    if not DB_NAME.fullmatch(value or '') or value.lower() in ('postgres', 'template0', 'template1'):
        raise ValueError('Use a dedicated database name.')
    return value


def file_stamp(path):
    stat = path.lstat()
    return stat.st_ino, stat.st_size, stat.st_mtime_ns


def media_stamp(state):
    # A voicemail can leave the spool after pg_export_snapshot without
    # generating another AMI event. In that case neither copy is guaranteed.
    markers = {}
    for path in (state / 'state.json', *(FIREWALL / name for name in FIREWALL_FILES)):
        if path.exists():
            markers[path] = file_stamp(path)
    for name in ('monitor', 'voicemail'):
        directory = SPOOL / name
        if directory.is_dir():
            markers[directory] = file_stamp(directory)
            for path in directory.rglob('*'):
                markers[path] = file_stamp(path)
    return markers


def fingerprint(state):
    target = os.readlink(state / 'stable')
    if (not REV_DIR.fullmatch(target) or target != os.readlink(state / 'current')
            or (state / target).is_symlink()):
        raise Busy('A stable, published revision is required.')
    revision = json.loads((state / target / 'checks.json').read_text())['revision']
    channels = state / 'state.channels.json'
    if channels.is_file() and json.loads(channels.read_text()):
        raise Busy('Calls are active.')
    marker = channels.stat().st_mtime_ns if channels.exists() else None
    with closing(sqlite3.connect((state / 'events.sqlite').as_uri() + '?mode=ro', uri=True)) as db:
        seq = db.execute("SELECT seq FROM sqlite_sequence WHERE name='events'").fetchone()
        depth = db.execute('SELECT COUNT(*) FROM events').fetchone()[0]
    try:
        return target, revision, marker, seq, depth, media_stamp(state)
    except FileNotFoundError as exc:
        raise Busy('Media changed during the snapshot.') from exc


def save_events(source, dest):
    with closing(sqlite3.connect(source.as_uri() + '?mode=ro', uri=True)) as db:
        with closing(sqlite3.connect(dest)) as copy:
            db.backup(copy)
            copy.execute('PRAGMA journal_mode=DELETE')
            if copy.execute('PRAGMA quick_check').fetchone() != ('ok',):
                raise ValueError('Invalid event database.')


def add_file(archive, file, name, size=None):
    if file.is_symlink() or not file.is_file():
        raise ValueError('Invalid source file.')
    with file.open('rb') as src:
        before = os.fstat(src.fileno())
        if size is not None and before.st_size != size:
            raise ValueError('A referenced attachment has the wrong size.')
        info = tarfile.TarInfo(name)
        info.size = before.st_size
        info.mode = 0o600
        info.mtime = before.st_mtime
        if name.startswith('spool/monitor/'):
            # The uploader compares the exact WAV timestamp with its receipt.
            info.pax_headers['oduist.mtime_ns'] = str(before.st_mtime_ns)
        archive.addfile(info, src)
        after = file.stat()
        if (after.st_ino, after.st_mtime_ns, after.st_size) != (
                before.st_ino, before.st_mtime_ns, before.st_size):
            raise Busy('A source file changed during backup.')


def add_tree(archive, root, prefix):
    if not root.is_dir() or root.is_symlink():
        raise ValueError('Expected a mounted data directory.')
    for entry in sorted(root.iterdir()):
        if entry.is_symlink():
            raise ValueError('Unexpected symbolic link in source.')
        if entry.is_dir():
            add_tree(archive, entry, prefix + '/' + entry.name)
        else:
            add_file(archive, entry, prefix + '/' + entry.name)


@contextmanager
def archive_stream(ciphertext, recipient):
    if not re.fullmatch(r'age1[a-z0-9]{58}', recipient):
        raise ValueError('Use an age public recipient.')
    with subprocess.Popen(['age', '-r', recipient, '-o', str(ciphertext)],
                          stdin=subprocess.PIPE, stdout=subprocess.DEVNULL) as proc:
        with proc.stdin, tarfile.open(fileobj=proc.stdin, mode='w|gz', compresslevel=3) as archive:
            yield archive
        if proc.wait():
            raise RuntimeError('Encryption failed.')


def create_snapshot(work, ciphertext, recipient):
    import psycopg2
    source = database_name(os.environ['PGDATABASE'])
    files = FILESTORE / source
    if not files.is_dir() or files.is_symlink():
        raise ValueError('Mount the database filestore read-only.')
    stamp = fingerprint(STATE)
    active, revision = stamp[:2]
    with closing(psycopg2.connect(dbname=source, connect_timeout=10)) as conn:
        conn.set_session(isolation_level='REPEATABLE READ', readonly=True)
        with conn.cursor() as cr:
            cr.execute('SELECT pg_export_snapshot()')
            snapshot, = cr.fetchone()
            cr.execute('SELECT asterisk_pbx_applied, asterisk_pbx_revision_id FROM connect_settings '
                       'WHERE asterisk_enabled AND asterisk_managed')
            if cr.fetchall() != [(revision, revision)]:
                raise Busy('Odoo and Asterisk revisions do not match.')
        dump = work / 'database.dump'
        subprocess.run(['pg_dump', '-Fc', '--no-owner', '--no-acl', '--no-password',
                        '--snapshot=' + snapshot, '--file=' + str(dump), source], check=True)
        save_events(STATE / 'events.sqlite', work / 'events.sqlite')
        with archive_stream(ciphertext, recipient) as archive:
            add_file(archive, dump, 'database.dump')
            add_file(archive, work / 'events.sqlite', 'state/events.sqlite')
            for filename in ('state.json', 'state.channels.json'):
                if (STATE / filename).exists():
                    add_file(archive, STATE / filename, 'state/' + filename)
            add_tree(archive, STATE / active, 'state/active')
            for name in ('monitor', 'voicemail'):
                add_tree(archive, SPOOL / name, 'spool/' + name)
            for name in FIREWALL_FILES:
                if (FIREWALL / name).exists():
                    add_file(archive, FIREWALL / name, 'firewall/' + name)
            count = 0
            with conn.cursor(name='pbx_files') as cr:
                cr.execute('SELECT store_fname, max(file_size) FROM ir_attachment '
                           'WHERE store_fname IS NOT NULL GROUP BY store_fname ORDER BY store_fname')
                for name, size in cr:
                    if not ATTACHMENT.fullmatch(name) or (files / name).parent.is_symlink():
                        raise ValueError('Unexpected filestore path.')
                    add_file(archive, files / name, 'filestore/' + name, size)
                    count += 1
            if stamp != fingerprint(STATE):
                raise Busy('PBX activity during the snapshot.')
            manifest = dict(format=1, revision=revision, filestore_files=count,
                            created=datetime.now(timezone.utc).isoformat())
            raw = json.dumps(manifest, sort_keys=True).encode()
            info = tarfile.TarInfo('manifest.json')
            info.size = len(raw)
            archive.addfile(info, io.BytesIO(raw))
    return manifest


def storage():
    import boto3
    from botocore.config import Config
    endpoint = os.environ['BACKUP_ENDPOINT']
    url = urlsplit(endpoint)
    if (url.scheme != 'https' or not url.hostname or url.username is not None
            or url.path not in ('', '/') or url.query or url.fragment):
        raise ValueError('Set an HTTPS S3 endpoint.')
    return boto3.client('s3', endpoint_url=endpoint, region_name=os.getenv('AWS_DEFAULT_REGION', 'us-east-1'),
                        config=Config(signature_version='s3v4', connect_timeout=10, read_timeout=90,
                                      retries={'total_max_attempts': 3}, s3={'addressing_style': 'path'}))


def digest(stream, output=None):
    check = hashlib.sha256()
    for chunk in iter(lambda: stream.read(BLOCK), b''):
        check.update(chunk)
        if output:
            output.write(chunk)
    return check.hexdigest()


def read_verified(client, key, expected, output=None):
    if not KEY.fullmatch(key) or not re.fullmatch(r'[0-9a-f]{64}', expected):
        raise ValueError('Supply the key and SHA-256 from the independent backup receipt.')
    obj = client.get_object(Bucket=os.environ['BACKUP_BUCKET'], Key=key)
    with closing(obj['Body']) as stream:
        if digest(stream, output) != expected:
            raise ValueError('Backup does not match the receipt.')


def backup():
    with tempfile.TemporaryDirectory() as folder:
        work = Path(folder)
        ciphertext = work / 'archive.age'
        metadata = create_snapshot(work, ciphertext, os.environ['AGE_RECIPIENT'])
        key = PREFIX + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ-') + uuid.uuid4().hex + '.tar.gz.age'
        with ciphertext.open('rb') as stream:
            expected = digest(stream)
        with closing(storage()) as client:
            client.upload_file(str(ciphertext), os.environ['BACKUP_BUCKET'], key)
            read_verified(client, key, expected)
        print(json.dumps(dict(metadata, key=key, sha256=expected, bytes=ciphertext.stat().st_size)))


def unpack(archive, destination):
    # Never extract paths or file types supplied by tar directly.
    for entry in archive:
        path = PurePosixPath(entry.name)
        if (not entry.isreg() or path.is_absolute() or '..' in path.parts or str(path) != entry.name
                or not (entry.name in ('manifest.json', 'database.dump',
                                       'state/events.sqlite', 'state/state.json', 'state/state.channels.json')
                        or (path.parent == PurePosixPath('firewall') and path.name in FIREWALL_FILES)
                        or entry.name.startswith(('state/active/', 'spool/monitor/', 'spool/voicemail/'))
                        or (entry.name.startswith('filestore/') and ATTACHMENT.fullmatch(entry.name[10:])))):
            raise ValueError('Unexpected backup member.')
        target = destination / path
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with archive.extractfile(entry) as stream, target.open('xb') as out:
            shutil.copyfileobj(stream, out, BLOCK)
            if out.tell() != entry.size:
                raise ValueError('Incomplete file in archive.')
        if entry.name.startswith('spool/monitor/') and 'oduist.mtime_ns' in entry.pax_headers:
            stamp = int(entry.pax_headers['oduist.mtime_ns'])
            os.utime(target, ns=(stamp, stamp))


def check_snapshot(folder):
    manifest = json.loads((folder / 'manifest.json').read_bytes())
    checks = json.loads((folder / 'state/active/checks.json').read_bytes())
    files = sum(1 for path in (folder / 'filestore').glob('*/*') if path.is_file())
    if (manifest['format'] != 1 or manifest['revision'] != checks['revision']
            or manifest['filestore_files'] != files or not (folder / 'state/active/extensions.conf').is_file()
            or not (folder / 'state/active/pjsip.conf').is_file()):
        raise ValueError('Backup metadata does not match contents.')
    with closing(sqlite3.connect((folder / 'state/events.sqlite').as_uri() + '?mode=ro', uri=True)) as db:
        if db.execute('PRAGMA quick_check').fetchone() != ('ok',):
            raise ValueError('Corrupt event queue.')
        db.execute('SELECT count(*) FROM events').fetchone()
    subprocess.run(['pg_restore', '--list', str(folder / 'database.dump')],
                   check=True, stdout=subprocess.DEVNULL)
    return manifest


def empty_targets():
    for name in ('state', 'spool', 'filestore', 'firewall'):
        directory = TARGET / name
        if not directory.is_dir() or directory.is_symlink() or any(directory.iterdir()):
            raise ValueError('Mount four empty restore directories.')


def owners():
    result = {}
    for key in ('PBX_OWNER', 'ODOO_OWNER'):
        value = os.environ.get(key, '')
        if not re.fullmatch(r'[1-9][0-9]{0,8}:[1-9][0-9]{0,8}', value):
            raise ValueError('Use non-root numeric owners.')
        result[key] = tuple(int(part) for part in value.split(':'))
    return result


def restore(folder, db):
    import psycopg2
    from psycopg2 import sql
    db = database_name(db)
    empty_targets()
    accounts = owners()
    # CREATE DATABASE deliberately fails on existing databases. Never replace or drop one.
    with closing(psycopg2.connect(dbname='postgres', connect_timeout=10)) as conn:
        conn.autocommit = True
        with conn.cursor() as cr:
            cr.execute(sql.SQL('CREATE DATABASE {} TEMPLATE template0 ENCODING {}').format(
                sql.Identifier(db), sql.Literal('UTF8')))
    subprocess.run(['pg_restore', '--no-owner', '--no-acl', '--exit-on-error', '--single-transaction',
                    '--no-password', '--dbname=' + db, str(folder / 'database.dump')], check=True)
    for name in ('state', 'spool', 'filestore', 'firewall'):
        destination = TARGET / name
        if name == 'filestore':
            destination = destination / db
            destination.mkdir(mode=0o700)
        if (folder / name).exists():
            shutil.copytree(folder / name, destination, dirs_exist_ok=True)
    for name in ('monitor', 'voicemail', 'outgoing'):
        (TARGET / 'spool' / name).mkdir(exist_ok=True)
    state = TARGET / 'state'
    (state / 'active').rename(state / 'revision-restored')
    for link in ('stable', 'current'):
        (state / link).symlink_to('revision-restored', target_is_directory=True)
    for volume, owner in [('state', 'PBX_OWNER'), ('spool', 'PBX_OWNER'), ('filestore', 'ODOO_OWNER')]:
        uid, gid = accounts[owner]
        directory = TARGET / volume
        for path in directory.rglob('*'):
            os.chown(path, uid, gid, follow_symlinks=False)
        os.chown(directory, uid, gid)


def recover(args):
    if args.command == 'restore':
        owners()
        empty_targets()
    with tempfile.TemporaryDirectory() as folder:
        work = Path(folder)
        encrypted = work / 'archive.age'
        tar = work / 'data.tar.gz'
        with closing(storage()) as client, encrypted.open('xb') as output:
            read_verified(client, args.key, args.sha256, output)
        subprocess.run(['age', '--decrypt', '-i', args.identity, '-o', str(tar), str(encrypted)], check=True)
        encrypted.unlink()
        data = work / 'data'
        with tarfile.open(tar, mode='r|gz') as archive:
            unpack(archive, data)
        tar.unlink()
        manifest = check_snapshot(data)
        if args.command == 'restore':
            restore(data, args.database)
        print(json.dumps(dict(manifest, operation=args.command, result='ok')))


def next_run(now, hour):
    when = now.replace(hour=hour, minute=0, second=0, microsecond=0)
    return when if when >= now else when + timedelta(days=1)


def schedule(hour):
    while True:
        now = datetime.now(timezone.utc)
        due = next_run(now, hour)
        print('Next backup in UTC', due.isoformat())
        time.sleep(max(0, (due - now).total_seconds()))
        for attempt in range(12):
            try:
                backup()
                break
            except Exception as exc:
                report_failure(exc)
                if attempt < 11:
                    time.sleep(300)
        else:
            print('Daily backup failed', file=sys.stderr)


def report_failure(exc):
    # Keep connection strings, file paths and credentials out of logs.
    message = type(exc).__name__
    if isinstance(exc, Busy):
        message = str(exc)
    if isinstance(exc, KeyError) and exc.args and exc.args[0] in (
            'PGDATABASE', 'BACKUP_ENDPOINT', 'BACKUP_BUCKET', 'AGE_RECIPIENT'):
        message = 'Missing ' + exc.args[0]
    print('PBX backup operation failed', message, file=sys.stderr)


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    commands.add_parser('backup')
    commands.add_parser('schedule').add_argument('--utc-hour', required=True, choices=range(24), type=int)
    for name in ('verify', 'restore'):
        command = commands.add_parser(name)
        command.add_argument('--key', required=True)
        command.add_argument('--sha256', required=True)
        command.add_argument('--identity', required=True)
        if name == 'restore':
            command.add_argument('--database', required=True, type=database_name)
    args = parser.parse_args()
    try:
        if args.command == 'backup':
            backup()
        elif args.command == 'schedule':
            schedule(args.utc_hour)
        else:
            recover(args)
    except Exception as exc:
        report_failure(exc)
        return 1


if __name__ == '__main__':
    sys.exit(main())
