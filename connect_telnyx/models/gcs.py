"""Private GCS media copies. Optional worker dependency, no signed URLs."""
from hashlib import sha256
import re
from uuid import uuid4

from odoo.exceptions import UserError

LIMIT = 100 * 1024 * 1024
TIMEOUT = 25


def validate(project, bucket):
    # A deliberately restricted subset of GCS names. No URL or user path.
    if (not re.fullmatch(r'[a-z][a-z0-9-]{4,28}[a-z0-9]', project or '')
            or not re.fullmatch(r'[a-z0-9][a-z0-9_-]{1,61}[a-z0-9]', bucket or '')):
        raise UserError('Set a Google project ID and a dedicated bucket name without dots or slashes.')


def _blob(target):
    validate(target['project'], target['bucket'])
    try:
        from google.cloud import storage
    except ImportError as exc:
        raise UserError('Install google-cloud-storage on every Odoo worker to enable this feature.') from exc
    return storage.Client(project=target['project']).bucket(target['bucket']).blob(target['name'])


def put(target, data, mime):
    """Create only. Reconcile a retry from the opaque name and the digest."""
    if not data or len(data) > LIMIT:
        raise ValueError('Invalid recording size')
    digest = sha256(data).hexdigest()
    blob = _blob(target)
    blob.metadata = {'sha256': digest}
    try:
        blob.upload_from_string(data, content_type=mime, checksum='auto',
                                if_generation_match=0, timeout=TIMEOUT, retry=None)
    except Exception:
        # A previous attempt may already have succeeded. Never patch the
        # object or overwrite a concurrent upload to recover from a timeout.
        blob = _blob(target)
    blob.reload(timeout=TIMEOUT, retry=None)
    if (blob.size != len(data) or not blob.generation
            or (blob.metadata or {}).get('sha256') != digest or blob.content_type != mime):
        raise ValueError('Stored object does not match the recording')
    info = dict(target, generation=str(blob.generation), digest=digest, size=len(data), mime=mime)
    # Check the data itself before treating an existing generation as ours.
    read(info)
    return info


def read(target):
    size = int(target['size'])
    if size < 1 or size > LIMIT:
        raise ValueError('Invalid recording size')
    blob = _blob(target)
    data = blob.download_as_bytes(
        if_generation_match=int(target['generation']), start=0, end=size, raw_download=True,
        checksum=None, timeout=TIMEOUT, retry=None)
    if len(data) != size or sha256(data).hexdigest() != target['digest']:
        raise ValueError('Recording integrity check failed')
    return data


def remove(target):
    try:
        blob = _blob(target)
        generation = target.get('generation')
        if not generation:
            # A failed copy may still have uploaded. Its random name is ours.
            blob.reload(timeout=TIMEOUT, retry=None)
            generation = blob.generation
        blob.delete(if_generation_match=int(generation), timeout=TIMEOUT, retry=None)
    except Exception as exc:
        # A committed delete can precede a lost HTTP response. Other errors,
        # including a generation mismatch, require administrator intervention.
        if getattr(exc, 'code', None) != 404:
            raise


def verify(project, bucket):
    target = {'project': project, 'bucket': bucket, 'name': 'connect/probe/' + uuid4().hex}
    data = b'Connect storage verification'
    remove(put(target, data, 'application/octet-stream'))
