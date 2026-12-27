"""Optional S3-compatible archive for managed PBX recordings."""
from odoo.addons.connect.compat import check_access
from contextlib import contextmanager, ExitStack
from datetime import timedelta
import hashlib
import logging
import re
import ssl
import tempfile
from urllib.parse import urlsplit
import uuid

from odoo import api, fields, models, release
from odoo.exceptions import ValidationError
from odoo.addons.connect.compat import binary_content, binary_value
from odoo.addons.connect.system_parameters import get_system_param, set_system_param

from .pbx import require_admin

if release.version_info[0] >= 19:
    from odoo.models import Constraint


_logger = logging.getLogger(__name__)
STORE = 'connect.asterisk.storage'
ITEM = 'connect.asterisk.archive'
CONFIG = 'connect_asterisk.pbx_storage'
SECRET = 'connect_asterisk.archive_secret'
ROOT = 'oduist-pbx/recordings/'
MAX_FILE = 200 * 1024 * 1024


def _object(bucket, key, version=None):
    target = dict(Bucket=bucket, Key=key)
    if version:
        target['VersionId'] = version
    return target


def _read_back(client, target, size, digest, output):
    response = client.get_object(**target)
    body = response['Body']
    check = hashlib.sha256()
    remaining = size
    try:
        if not 0 < size <= MAX_FILE or response.get('ContentLength') != size:
            raise ValidationError('The recording size does not match the archive.')
        while remaining:
            chunk = body.read(min(remaining, 1024 * 1024))
            if not chunk:
                break
            check.update(chunk)
            remaining -= len(chunk)
            if output:
                output.write(chunk)
        if remaining or check.hexdigest() != digest:
            raise ValidationError('Could not verify the archived audio.')
    finally:
        body.close()


class Storage(models.Model):
    _name = STORE
    _description = 'PBX Recording Storage'
    _rec_name = 'name'

    name = fields.Char(default='Recording Storage', readonly=True)
    enabled = fields.Boolean(string='Archive new PBX recordings')
    endpoint = fields.Char(string='S3 endpoint', help='HTTPS origin without a bucket or path.')
    region = fields.Char(default='us-east-1', required=True)
    bucket = fields.Char()
    access_key = fields.Char(string='Access key ID', copy=False)
    new_secret = fields.Char(string='New secret key', compute='_hide_secret', readonly=False, store=False)
    configured = fields.Boolean(compute='_hide_secret', string='Key saved')
    ca_pem = fields.Text(string='Private CA certificate', copy=False,
                         help='Optional PEM certificate for your own HTTPS endpoint. Never paste a private key.')
    keep_local = fields.Boolean(default=True, string='Keep a copy in Odoo')
    retention_days = fields.Integer(string='Audio retention (days)', default=0,
        help='Zero keeps audio indefinitely. Changes apply to new archive entries only.')

    def _hide_secret(self):
        for config in self:
            config.new_secret = False
            config.configured = bool(get_system_param(self.env, SECRET))

    def write(self, vals):
        require_admin(self.env)
        self.ensure_one()
        vals = dict(vals)
        key = vals.pop('new_secret', False)
        destination = any(k in vals and vals[k] != self[k] for k in ('endpoint', 'bucket', 'region'))
        if destination and self.env[ITEM].sudo().search_count([('state', '!=', 'expired')]):
            raise ValidationError('Existing recordings still use this archive destination.')
        changed = destination or any(k in vals and vals[k] != self[k] for k in ('access_key', 'ca_pem'))
        if changed and not key and self.configured:
            raise ValidationError('Enter the secret key again when changing the connection.')
        if key and (not isinstance(key, str) or not key.strip() or len(key) > 1024):
            raise ValidationError('Enter a valid secret key.')
        result = super().write(vals)
        if key:
            set_system_param(self.env, SECRET, key)
            self.invalidate_recordset(['new_secret', 'configured'])
        if self.enabled or self.endpoint:
            self._validate_destination()
        if self.enabled and not self.configured:
            raise ValidationError('Enter the archive credentials.')
        if not 0 <= self.retention_days <= 3650:
            raise ValidationError('Use a retention period of 0–3650 days.')
        return result

    def _validate_destination(self):
        self.ensure_one()
        try:
            url = urlsplit(self.endpoint or '')
            if (not self.access_key or not re.fullmatch(r'[A-Za-z0-9_.-]{1,128}', self.access_key)
                    or not re.fullmatch(r'[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]', self.bucket or '')
                    or '..' in self.bucket or not re.fullmatch(r'[a-z0-9-]{1,63}', self.region or '')
                    or url.scheme != 'https' or url.path not in ('', '/') or url.query or url.fragment
                    or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9.-]{0,251}(:[0-9]{1,5})?', url.netloc)
                    or url.port == 0):
                raise ValueError()
            if self.ca_pem:
                if len(self.ca_pem) > 65536 or 'PRIVATE KEY' in self.ca_pem:
                    raise ValueError()
                ssl.create_default_context(cadata=self.ca_pem)
        except (ValueError, ssl.SSLError):
            raise ValidationError('Check the HTTPS endpoint, bucket, region, access key and CA certificate.') from None

    @contextmanager
    def _client(self):
        self._validate_destination()
        key = get_system_param(self.env, SECRET)
        if not key:
            raise ValidationError('Missing archive secret.')
        try:
            import boto3
            from botocore.config import Config
        except ImportError:
            raise ValidationError('Install boto3 on the Odoo server to use recording storage.') from None
        with ExitStack() as stack:
            verify = True
            if self.ca_pem:
                bundle = stack.enter_context(tempfile.NamedTemporaryFile(mode='w'))
                bundle.write(self.ca_pem)
                bundle.flush()
                verify = bundle.name
            client = boto3.client('s3', region_name=self.region, endpoint_url=self.endpoint.rstrip('/'),
                                  aws_access_key_id=self.access_key, aws_secret_access_key=key,
                                  verify=verify, config=Config(signature_version='s3v4', connect_timeout=4,
                                  read_timeout=20, retries={'total_max_attempts': 2},
                                  s3={'addressing_style': 'path'}))
            stack.callback(client.close)
            yield client

    def action_test(self):
        require_admin(self.env)
        self.ensure_one()
        key = ROOT + 'check-' + uuid.uuid4().hex
        data = b'Oduist PBX storage test'
        try:
            with self._client() as client:
                response = client.put_object(Bucket=self.bucket, Key=key, Body=data)
                target = _object(self.bucket, key, response.get('VersionId'))
                try:
                    _read_back(client, target, len(data), hashlib.sha256(data).hexdigest(), None)
                finally:
                    client.delete_object(**target)
        except ValidationError:
            raise
        except Exception as exc:
            raise ValidationError(f'Archive test failed ({type(exc).__name__}). Check HTTPS and bucket permissions.') from None
        return dict(type='ir.actions.client', tag='display_notification',
                    params=dict(message='Test object uploaded, verified and deleted.', type='success'))

    def action_process(self):
        require_admin(self.env)
        self.ensure_one()
        if not self.enabled:
            raise ValidationError('Enable recording storage first.')
        self.env[ITEM].sudo()._process()
        return self.env['ir.actions.actions']._for_xml_id('connect_asterisk.action_pbx_archive')


class Archive(models.Model):
    _name = ITEM
    _description = 'PBX Recording Archive'
    _order = 'id desc'
    _rec_name = 'recording_id'

    recording_id = fields.Many2one('connect.recording', ondelete='set null', index=True, readonly=True)
    call_id = fields.Many2one(related='recording_id.call', string='Call')
    local_copy = fields.Boolean(compute='_local_copy', string='Audio in Odoo')
    key = fields.Char(required=True, copy=False, readonly=True)
    version = fields.Char(readonly=True, copy=False)
    sha256 = fields.Char(readonly=True, copy=False)
    size = fields.Integer(readonly=True, string='Bytes')
    keep_local = fields.Boolean(readonly=True)
    state = fields.Selection([('pending', 'Pending'), ('failed', 'Retry'), ('ready', 'Verified'),
                              ('expired', 'Expired')], default='pending', index=True, required=True, readonly=True)
    archived_at = fields.Datetime(readonly=True)
    expires_at = fields.Datetime(readonly=True, index=True)
    restored_at = fields.Datetime(readonly=True)
    retry_at = fields.Datetime(readonly=True, index=True)
    error = fields.Char(readonly=True)

    if release.version_info[0] >= 19:
        _single_recording = Constraint('UNIQUE(recording_id)', 'The recording is already queued.')
    else:
        _sql_constraints = [('single_recording', 'UNIQUE(recording_id)', 'The recording is already queued.')]

    @api.model
    def _enqueue(self, recording):
        config = self.env.ref(CONFIG)
        if not config.enabled or recording.source != 'asterisk':
            return
        if not self.env['connect.settings'].sudo().get_param('asterisk_managed'):
            return
        expires = (fields.Datetime.now() + timedelta(days=config.retention_days)) if config.retention_days else False
        self.create(dict(recording_id=recording.id, key=ROOT + uuid.uuid4().hex + '.wav',
                         keep_local=config.keep_local, expires_at=expires))

    @api.depends('recording_id.recording_attachment', 'restored_at', 'state')
    def _local_copy(self):
        for item in self:
            item.local_copy = bool(item.recording_id.with_context(bin_size=True).recording_attachment)

    def _target(self):
        self.ensure_one()
        return _object(self.env.ref(CONFIG).bucket, self.key, self.version)

    def _download(self, output):
        self.ensure_one()
        if self.state != 'ready' or self._due():
            raise ValidationError('This recording is unavailable or has expired.')
        try:
            with self.env.ref(CONFIG)._client() as client:
                _read_back(client, self._target(), self.size, self.sha256, output)
        except ValidationError:
            raise
        except Exception as exc:
            raise ValidationError(f'Cannot read the archived recording ({type(exc).__name__}).') from None

    def _due(self):
        return self.expires_at and self.expires_at <= fields.Datetime.now()

    def _run(self):
        self.ensure_one()
        rec = self.recording_id.with_context(bin_size=False).with_prefetch(self.recording_id.ids)
        config = self.env.ref(CONFIG)
        if self._due() or not rec:
            # Do not let an extended outage silently turn an unverified upload into data loss.
            if rec and not self.archived_at:
                self.write(dict(state='failed', retry_at=False,
                                error='Retention date reached without a verified backup. Local audio retained.'))
                return
            if self.archived_at:
                with config._client() as client:
                    client.delete_object(**self._target())
            if rec:
                rec.write({'recording_attachment': False})
            self.write(dict(state='expired', retry_at=False, error=False))
            return
        if rec.source != 'asterisk' or not rec.recording_attachment:
            raise ValidationError('No Asterisk audio is available for upload.')
        content = binary_content(rec.recording_attachment, validate=True)
        if not 0 < len(content) <= MAX_FILE:
            raise ValidationError('Invalid audio size.')
        digest = hashlib.sha256(content).hexdigest()
        with config._client() as client:
            response = client.put_object(Bucket=config.bucket, Key=self.key, Body=content, ContentType='audio/wav')
            version = response.get('VersionId')
            target = _object(config.bucket, self.key, version)
            try:
                _read_back(client, target, len(content), digest, None)
            except Exception:
                # Only discard our new upload. The original attachment is still authoritative.
                client.delete_object(**target)
                raise
        self.write(dict(version=version, sha256=digest, size=len(content), state='ready',
                        retry_at=False, error=False, archived_at=fields.Datetime.now()))
        if not self.keep_local:
            rec.write({'recording_attachment': False})
        rec.invalidate_recordset(['recording_attachment'])

    @api.model
    def _process(self, limit=10):
        # Turning off new uploads must not suspend expiry of existing objects.
        enabled = bool(self.env.ref(CONFIG).enabled)
        self.flush_model()
        self.env.cr.execute("""
            SELECT id FROM connect_asterisk_archive
             WHERE (state = 'pending'
                    OR (state = 'failed' AND (retry_at IS NOT NULL OR recording_id IS NULL
                                               OR expires_at IS NULL OR expires_at > %s))
                    OR (state = 'ready' AND (expires_at <= %s OR recording_id IS NULL)))
               AND (retry_at IS NULL OR retry_at <= %s)
               AND (%s OR state = 'ready' OR recording_id IS NULL)
             ORDER BY COALESCE(retry_at, CASE WHEN state='ready' THEN expires_at END, create_date),
                      id LIMIT %s FOR UPDATE SKIP LOCKED
        """, (fields.Datetime.now(), fields.Datetime.now(), fields.Datetime.now(), enabled, limit))
        for item in self.browse([r[0] for r in self.env.cr.fetchall()]):
            try:
                with self.env.cr.savepoint():
                    item._run()
            except Exception as exc:
                _logger.warning('PBX archive item %s failed (%s)', item.id, type(exc).__name__)
                item.write(dict(state='ready' if item.archived_at else 'failed',
                                retry_at=fields.Datetime.now() + timedelta(minutes=15), error=type(exc).__name__))

    def action_restore(self):
        require_admin(self.env)
        self.ensure_one()
        check_access(self, 'read')
        rec = self.recording_id
        if not rec or rec.source != 'asterisk' or rec.with_context(bin_size=True).recording_attachment:
            raise ValidationError('Choose an archived recording without a local copy.')
        check_access(rec, 'write')
        self.env.cr.execute("SELECT id FROM connect_asterisk_archive WHERE id = %s FOR UPDATE", (self.id,))
        with tempfile.TemporaryFile() as output:
            self.sudo()._download(output)
            output.seek(0)
            rec.write({'recording_attachment': binary_value(output.read())})
            # Drop the bin_size lookup cached by the preflight check.
            rec.invalidate_recordset(['recording_attachment'])
        self.sudo().restored_at = fields.Datetime.now()
        return dict(type='ir.actions.client', tag='connect_asterisk.soft_reload')
