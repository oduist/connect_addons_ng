"""Private MMS and WhatsApp files. See ADR-109."""

from odoo.addons.connect import compat
import hashlib
import logging
import re
import secrets
from datetime import timedelta
from time import monotonic
from urllib.parse import urlsplit

import requests
from odoo import api, fields, models, release
from odoo.addons.connect.compat import binary_value
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tools.mimetypes import guess_mimetype

from .twilio_api import account_sid, callback_url, region, reload_form, request, require_admin, valid_sid

_logger = logging.getLogger(__name__)

MAX_FILES = 10
MMS_BYTES = 5_000_000
WHATSAPP_BYTES = 16_000_000
TYPES = {
    'image/jpeg': 'jpg', 'image/png': 'png', 'image/gif': 'gif', 'image/webp': 'webp',
    'application/pdf': 'pdf', 'audio/ogg': 'ogg', 'audio/mpeg': 'mp3', 'audio/mp4': 'm4a',
    'audio/amr': 'amr', 'audio/aac': 'aac', 'video/mp4': 'mp4', 'video/3gpp': '3gp',
}
STATES = [('pending', 'Pending'), ('ready', 'Available'), ('blocked', 'Unsupported or unverified'),
          ('error', 'Download failed'), ('remote', 'Twilio copy'), ('deleted', 'Removed from Twilio')]
API_HOST = re.compile(r'api(?:\.[a-z0-9-]+){0,2}\.twilio\.com')
CDN_HOST = 'mms.twiliocdn.com'


def file_type(value):
    return (value or '').split(';')[0].strip().lower()


def allowed_size(whatsapp, mime):
    return WHATSAPP_BYTES if whatsapp and not mime.startswith('image/') else MMS_BYTES


def matches_type(data, mime):
    """Use actual bytes for common formats. Never serve active HTML or SVG."""
    if not data or mime not in TYPES:
        return False
    if mime in ('image/png', 'image/jpeg', 'image/gif', 'application/pdf'):
        return guess_mimetype(data) == mime
    if mime == 'image/webp':
        return data.startswith(b'RIFF') and data[8:12] == b'WEBP'
    if mime in ('video/mp4', 'video/3gpp', 'audio/mp4'):
        return data[4:8] == b'ftyp'
    if mime == 'audio/ogg':
        return data.startswith(b'OggS')
    if mime == 'audio/amr':
        return data.startswith(b'#!AMR')
    return ((mime == 'audio/mpeg' and data.startswith(b'ID3'))
            or (mime in ('audio/mpeg', 'audio/aac') and len(data) > 1
                and data[0] == 255 and data[1] & 224 == 224))


def media_path(account, message, sid):
    if (valid_sid(account, 'AC') and valid_sid(message, '(?:SM|MM)') and valid_sid(sid, 'ME')):
        return '/2010-04-01/Accounts/%s/Messages/%s/Media/%s' % (account, message, sid)
    return None


def inbound_sid(url, account, message):
    try:
        parts = urlsplit(url or '')
        sid = parts.path.rsplit('/', 1)[-1]
        if (parts.scheme == 'https' and API_HOST.fullmatch(parts.netloc)
                and not (parts.query or parts.fragment) and parts.path == media_path(account, message, sid)):
            return sid
    except ValueError:
        pass
    return False


def verified_media(row, message, sid=None):
    if (row.account_sid != message.account_sid or row.parent_sid != message.message_sid
            or not valid_sid(row.sid, 'ME') or (sid and row.sid != sid)):
        raise ValidationError('Twilio returned media belonging to another message.')
    return row


class TwilioMessageMedia(models.Model):
    _name = 'connect.twilio.message.media'
    _description = 'Twilio message file'
    _order = 'position, id'
    _rec_name = 'filename'

    message_id = fields.Many2one('connect.message', required=True, index=True, ondelete='cascade')
    position = fields.Integer(required=True)
    sid = fields.Char('Media SID', copy=False)
    filename = fields.Char(required=True)
    mimetype = fields.Char()
    state = fields.Selection(STATES, required=True, default='pending', index=True)
    upload = fields.Boolean('Local upload')
    content = fields.Binary(attachment=True, copy=False)
    size = fields.Integer('Bytes')
    attempts = fields.Integer()
    retry_at = fields.Datetime()
    removed = fields.Boolean('Remote copy removed')
    fetch_digest = fields.Char(copy=False)
    expires_at = fields.Datetime(copy=False)

    if release.version_info[0] >= 19:
        _slot_unique = models.Constraint('UNIQUE(message_id, upload, position)', 'Duplicate file position.')
        _sid_unique = models.Constraint('UNIQUE(message_id, sid)', 'Duplicate Twilio media SID.')
    else:
        _sql_constraints = [
            ('slot_unique', 'UNIQUE(message_id, upload, position)', 'Duplicate file position.'),
            ('sid_unique', 'UNIQUE(message_id, sid)', 'Duplicate Twilio media SID.'),
        ]

    @api.model
    def _receive(self, message, data, trusted):
        seen = set()
        for index in range(message.num_media):
            mime = file_type(data.get('MediaContentType%d' % index))
            sid = inbound_sid(data.get('MediaUrl%d' % index), message.account_sid, message.message_sid)
            if sid in seen:
                sid = False
            seen.add(sid)
            pending = trusted and sid and (not mime or mime in TYPES)
            self.create({
                'message_id': message.id, 'position': index + 1, 'sid': sid if trusted else False,
                'filename': 'attachment-%s.%s' % (index + 1, TYPES.get(mime, 'bin')),
                'mimetype': mime if mime in TYPES else False, 'state': 'pending' if pending else 'blocked',
            })

    def _lock_files(self):
        """Wait for a running download before a remote removal that cannot be repeated."""
        if self:
            self.flush(records=self)
            self.env.cr.execute('SELECT id FROM connect_twilio_message_media WHERE id IN %s ORDER BY id FOR UPDATE',
                                (tuple(self.ids),))
            compat.invalidate_recordset(self, flush=False)

    def _remote(self):
        self.ensure_one()
        message = self.message_id
        if self.removed or not media_path(message.account_sid, message.message_sid, self.sid):
            raise UserError('This file has no active Twilio reference.')
        client, ref = message._twilio_resource()
        resource = ref.media(self.sid)
        row = verified_media(request('media metadata', resource.fetch), message, self.sid)
        return client, resource, row

    def _read_bytes(self, client, mime, limit):
        message = self.message_id
        path = media_path(message.account_sid, message.message_sid, self.sid)
        url = client.get_hostname('https://api.twilio.com' + path)
        parts = urlsplit(url)
        if parts.scheme != 'https' or not API_HOST.fullmatch(parts.netloc) or parts.path != path:
            raise ValidationError('Unexpected Twilio media host.')
        auth = (client.username, client.password)
        deadline = monotonic() + 30
        with requests.Session() as session:
            session.trust_env = False
            for hop in range(2):
                with session.get(url, auth=auth, stream=True, timeout=(4, 10), allow_redirects=False,
                                 headers={'Accept-Encoding': 'identity'}) as result:
                    if not hop and result.status_code in (301, 302, 303, 307, 308):
                        url = result.headers.get('Location', '')
                        target = urlsplit(url)
                        if target.scheme != 'https' or target.netloc != CDN_HOST or target.fragment:
                            raise ValidationError('Unexpected Twilio media redirect.')
                        auth = None
                        continue
                    if result.status_code != 200:
                        raise UserError('Media is unavailable.')
                    if (file_type(result.headers.get('Content-Type')) != mime
                            or int(result.headers.get('Content-Length', '0')) > limit):
                        raise ValidationError('Unexpected media type or size.')
                    content = bytearray()
                    for block in result.iter_content(chunk_size=65536):
                        if len(content) + len(block) > limit or monotonic() > deadline:
                            raise ValidationError('Media exceeded the download limit.')
                        content.extend(block)
                    return bytes(content)
        raise UserError('Media is unavailable.')

    def _download(self):
        self.ensure_one()
        if self.state != 'pending' or self.removed or self.message_id.twilio_deleted:
            return
        try:
            client, _, row = self._remote()
            mime = file_type(row.content_type)
            if mime not in TYPES or (self.mimetype and mime != self.mimetype):
                raise ValidationError('Unsupported or changed media type.')
            whatsapp = self.message_id.message_type == 'WhatsApp'
            data = self._read_bytes(client, mime, allowed_size(whatsapp, mime))
            if not matches_type(data, mime):
                raise ValidationError('Media does not match the declared content type.')
        except ValidationError:
            self.state = 'blocked'
        except Exception as exc:
            # URLs, credentials, response bodies and signed query strings are private.
            _logger.warning('Twilio media %s unavailable (%s)', self.id, type(exc).__name__)
            self.attempts += 1
            if self.attempts >= 3:
                self.state = 'error'
            else:
                self.retry_at = fields.Datetime.now() + timedelta(minutes=2 ** self.attempts)
        else:
            self.with_context(image_no_postprocess=True).write({
                'content': binary_value(data), 'mimetype': mime, 'size': len(data),
                'filename': 'attachment-%s.%s' % (self.position, TYPES[mime]),
                'state': 'ready', 'retry_at': False,
            })

    @api.model
    def _cron_download(self):
        now = fields.Datetime.now()
        self.search([('fetch_digest', '!=', False), ('expires_at', '<=', now)], limit=200).write({
            'fetch_digest': False})
        account = self.env['connect.settings'].get_param('account_sid')
        if not account or region(self.env) != 'us1':
            return
        items = self.search([
            ('message_id.account_sid', '=', account), ('message_id.twilio_deleted', '=', False),
            ('message_id.twilio_message_region', 'in', [False, 'us1']),
            ('state', '=', 'pending'), ('removed', '=', False),
            '|', ('retry_at', '=', False), ('retry_at', '<=', now),
        ], order='id', limit=8)
        deadline = monotonic() + 30
        for item in items:
            if monotonic() >= deadline:
                break
            self.env.cr.execute('SELECT id FROM connect_twilio_message_media WHERE id = %s FOR UPDATE SKIP LOCKED',
                                (item.id,))
            if self.env.cr.fetchone():
                item._download()
        if items:
            self.env['connect.settings'].connect_reload_view('connect.message')

    def action_retry_download(self):
        self.ensure_one()
        require_admin(self)
        if (self.state not in ('blocked', 'error') or not self.sid or self.removed or self.message_id.twilio_deleted
                or region(self.env) != 'us1' or not self.message_id._twilio_same_region()
                or self.message_id.account_sid != account_sid(self.env)):
            raise UserError('Review the media list before retrying.')
        self.write({'state': 'pending', 'attempts': 0, 'retry_at': False, 'mimetype': False})
        return reload_form()

    def action_delete_remote(self):
        self.ensure_one()
        require_admin(self)
        self.message_id._twilio_removal_check()
        self._lock_files()
        _, resource, _ = self._remote()
        if not request('media deletion', resource.delete):
            raise UserError('Twilio did not confirm media deletion.')
        self.write({'removed': True, 'state': 'ready' if self.state == 'ready' else 'deleted'})
        return reload_form()

    @api.model
    def _uploads(self, wizard_id, whatsapp, body):
        """Check rights as the sender before any privileged storage operation."""
        if not self.env['connect.settings'].sudo().get_param('twilio_allow_uploads'):
            raise ValidationError('Ask a Connect administrator to enable Twilio file sending.')
        if type(wizard_id) is not int or wizard_id <= 0:
            raise ValidationError('Open the original composer to attach files.')
        model = 'connect.whatsapp_composer' if whatsapp else 'sms.composer'
        wizard = self.env[model].browse(wizard_id).exists()
        compat.check_access(wizard, 'write')
        if not wizard or wizard.create_uid != self.env.user:
            raise AccessError('Use your own message composer.')
        files = wizard.twilio_upload_ids
        if not files or len(files) > (1 if whatsapp else MAX_FILES):
            raise ValidationError('Attach one file for WhatsApp or up to ten for MMS.')
        compat.check_access(files, 'read')
        compat.check_access(files, 'unlink')
        total = len((body or '').encode())
        for item in files:
            meta = item.sudo()
            if (item.create_uid != self.env.user or item.res_model != model
                    or item.res_id not in (False, wizard.id) or item.type != 'binary'
                    or item.public or meta.res_field or meta.access_token or meta.url):
                raise AccessError('Use new private files uploaded in this composer.')
            mime = file_type(item.mimetype)
            total += item.file_size
            if (total > allowed_size(whatsapp, mime) or mime not in TYPES or mime == 'image/webp'
                    or (not whatsapp and not mime.startswith('image/') and item.file_size > 500_000)
                    or (whatsapp and mime in ('image/gif', 'audio/mp4')) or not matches_type(item.raw, mime)):
                raise ValidationError('Check the file type and total message size.')
            if whatsapp and body and not (mime.startswith('image/') or mime.startswith('video/')):
                raise ValidationError('Send text separately from this WhatsApp document or audio file.')
        return files

    @api.model
    def _reserve_uploads(self, message, files):
        base = callback_url(self.env, 'message_status', edge=False).removesuffix('webhook/message_status')
        urls = []
        expires = fields.Datetime.now() + timedelta(minutes=15)
        for pos, item in enumerate(files, 1):
            token = secrets.token_urlsafe(32)
            mime = file_type(item.mimetype)
            rec = self.with_context(image_no_postprocess=True).create({
                'message_id': message.id, 'upload': True, 'position': pos, 'state': 'ready',
                'filename': 'attachment-%s.%s' % (pos, TYPES[mime]), 'mimetype': mime, 'size': item.file_size,
                'content': binary_value(item.raw), 'expires_at': expires,
                'fetch_digest': hashlib.sha256(token.encode()).hexdigest(),
            })
            urls.append('%smedia/fetch/%d/%s' % (base, rec.id, token))
        # Only new temporary uploads owned by the sender reach this point.
        files.unlink()
        return urls

    def _fetch_allowed(self, token):
        return bool(self and self.upload and self.state == 'ready' and self.fetch_digest
                    and self.expires_at and self.expires_at > fields.Datetime.now()
                    and region(self.env) == 'us1' and self.message_id._twilio_same_region()
                    and self.message_id.account_sid == account_sid(self.env)
                    and not self.message_id.twilio_deleted
                    and self.env['connect.settings'].get_param('twilio_allow_uploads')
                    and secrets.compare_digest(hashlib.sha256(token.encode()).hexdigest(), self.fetch_digest))
