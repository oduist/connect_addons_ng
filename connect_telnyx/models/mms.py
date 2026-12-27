"""One ordinary MMS, with scoped provider fetches and message-authorized downloads."""
from odoo.addons.connect import compat
import base64
import logging
import time
from datetime import timedelta
from io import BytesIO
from urllib.parse import urlsplit
from zipfile import ZipFile

# Odoo registers only basic image formats. This import enables WebP.
from PIL import Image, ImageOps, WebPImagePlugin  # noqa: F401
import requests

from markupsafe import Markup
from odoo import api, fields, models, tools
from odoo.exceptions import AccessError, UserError, ValidationError

from .utils import has_errors
from .utils import callback_url
from .ai_results import IDENTIFIER
from .ai_service_photos import MAX_BYTES, MAX_FILES, IMAGE_FORMATS, image_url
from .flow_graph import E164
from .message import POOL_PENDING, masked, matches_text_receipt, text_target


_log = logging.getLogger(__name__)
LIFETIME = 900
TYPES = {'image/jpeg': 'jpg', 'image/png': 'png', 'image/webp': 'webp', 'application/pdf': 'pdf'}
PROTECTED = {'telnyx_mms_job', 'telnyx_mms_data', 'telnyx_mms_until', 'telnyx_mms_state'}
LIMIT = 'Select 1–10 JPEG, PNG, WebP or PDF files up to 5 MiB combined.'
CHECK = 'Check MMS delivery in Telnyx before trying again.'


def media_base(base):
    """Keep deployment prefixes when resolving relative media paths."""
    url = urlsplit(base or '')
    if (url.scheme != 'https' or not url.hostname or url.username is not None
            or url.password is not None or '?' in base or '#' in base or '\\' in base):
        raise UserError('Configure the public HTTPS Connect API URL before sharing media.')
    return base.rstrip('/') + '/'


def normalize(data, mime):
    if not data or len(data) > MAX_BYTES or mime not in TYPES:
        raise ValidationError(LIMIT)
    if mime == 'application/pdf':
        if not data.startswith(b'%PDF-') or b'%%EOF' not in data[-1024:]:
            raise ValidationError('Invalid PDF attachment.')
        return data
    try:
        with Image.open(BytesIO(data), formats=[IMAGE_FORMATS[mime]]) as image:
            # Phone cameras embed a preview or depth map as an extra JPEG frame.
            # Only the main picture is saved below. PNG and WebP frames are animations.
            if (image.width * image.height > 12500000
                    or (mime != 'image/jpeg' and getattr(image, 'n_frames', 1) != 1)):
                raise ValidationError('Choose a still image up to 12 megapixels.')
            if mime != 'image/jpeg' and ('A' in image.getbands() or 'transparency' in image.info):
                mode = 'RGBA'
            elif mime == 'image/png' and image.mode in ('1', 'L', 'P'):
                # Expanding a scan or screenshot to RGB can inflate it past the size limit.
                mode = image.mode
            else:
                mode = 'RGB'
            clean = ImageOps.exif_transpose(image).convert(mode)
            clean.info.clear()
            # A higher quality than the source inflates a photo past the size limit.
            for quality in (90, 80, 70, 60, 50):
                result = BytesIO()
                clean.save(result, format=IMAGE_FORMATS[mime], quality=quality)
                if mime == 'image/png' or result.tell() <= len(data):
                    break
            return result.getvalue()
    except UserError:
        raise
    except Exception as exc:
        # Damaged metadata can raise struct.error, KeyError and others. One
        # unreadable picture must not stop the job for all other messages.
        raise ValidationError('Invalid or unsupported MMS image.') from exc


def pack(parts):
    """The archive is internal and only contains server-generated filenames."""
    data = BytesIO()
    size = total = count = 0
    with ZipFile(data, 'w') as archive:
        for index, (mime, raw) in enumerate(parts, 1):
            count = index
            size += len(raw)
            if index > MAX_FILES or size > MAX_BYTES:
                raise ValidationError(LIMIT)
            content = normalize(raw, mime)
            total += len(content)
            if total > MAX_BYTES:
                raise ValidationError(LIMIT)
            archive.writestr('file-%s.%s' % (index, TYPES[mime]), content)
    if not count:
        raise ValidationError(LIMIT)
    return base64.b64encode(data.getvalue())


def incoming(items):
    if not isinstance(items, list) or not 1 <= len(items) <= MAX_FILES:
        return []
    total, seen, result = 0, set(), []
    for item in items:
        if not isinstance(item, dict):
            return []
        url, mime, size = item.get('url'), item.get('content_type'), item.get('size')
        if (not image_url(url, incoming=True) or url in seen or not isinstance(mime, str)
                or mime not in TYPES or type(size) is not int or size <= 0):
            return []
        seen.add(url)
        total += size
        if total > MAX_BYTES:
            return []
        result.append({'url': url, 'content_type': mime, 'size': size})
    return result


def fetch(item, key):
    # Revalidate stored URLs before attaching the credential. Never follow redirects.
    if not incoming([item]) or not key:
        raise ValueError('Invalid media reference.')
    with requests.get(item['url'], headers={'Authorization': 'Bearer ' + key}, stream=True,
                      allow_redirects=False, timeout=(2, 4)) as response:
        if response.status_code == 429 or response.status_code >= 500:
            raise requests.HTTPError('Media temporarily unavailable.')
        if (response.status_code != 200 or
                response.headers.get('Content-Type', '').split(';')[0].lower() != item['content_type']):
            raise ValueError('Unexpected media type.')
        data = bytearray()
        for block in response.iter_content(64 * 1024):
            data.extend(block)
            if len(data) > item['size']:
                raise ValueError('Media size mismatch.')
        if len(data) != item['size']:
            raise ValueError('Incomplete media.')
        return item['content_type'], bytes(data)


class Message(models.Model):
    _inherit = 'connect.message'

    telnyx_mms_state = fields.Selection([
        ('pending', 'Receiving files'), ('saved', 'Files available'), ('failed', 'Files unavailable'),
        ('temporary', 'Temporary carrier access'), ('removed', 'Temporary files removed'),
    ], string='MMS files', readonly=True, index=True, copy=False)
    telnyx_mms_data = fields.Binary(attachment=True, readonly=True, copy=False,
                                    groups='base.group_no_one', prefetch=False)
    telnyx_mms_job = compat.Json(readonly=True, copy=False, groups='base.group_no_one', prefetch=False)
    telnyx_mms_until = fields.Integer(readonly=True, copy=False, groups='base.group_no_one')
    telnyx_mms_links = fields.Html(compute='_compute_mms_links')

    @api.model_create_multi
    def create(self, vals_list):
        if not self.env.su and any(
                any(vals.get(k) or self.env.context.get('default_' + k) for k in PROTECTED) for vals in vals_list):
            raise AccessError('MMS files are managed by Telnyx.')
        return super().create(vals_list)

    def write(self, vals):
        if not self.env.su and (PROTECTED.intersection(vals) or self.filtered('telnyx_mms_state')):
            raise AccessError('MMS receipts are read-only.')
        return super().write(vals)

    @api.depends('telnyx_mms_state', 'num_media', 'telnyx_masked')
    def _compute_mms_links(self):
        for row in self:
            row.telnyx_mms_links = False
            if row.telnyx_mms_state == 'saved' and not row.telnyx_masked:
                row.telnyx_mms_links = Markup(' · ').join(
                    Markup('<a href="/telnyx/mms/{}/{}">Download file {}</a>').format(row.id, i, i)
                    for i in range(1, min(row.num_media, MAX_FILES) + 1))

    def _mms_file(self, index):
        self.ensure_one()
        if not 1 <= index <= min(self.num_media, MAX_FILES) or self.telnyx_mms_state not in ('saved', 'temporary'):
            return False
        data = self.with_context(bin_size=False).telnyx_mms_data
        if not data:
            return False
        with ZipFile(BytesIO(base64.b64decode(data))) as archive:
            for mime, ext in TYPES.items():
                filename = 'file-%s.%s' % (index, ext)
                if filename in archive.namelist():
                    return filename, mime, archive.read(filename)
        return False

    def _mms_signature(self, index):
        self.ensure_one()
        return tools.hmac(self.env, 'connect.telnyx.mms', (self.id, index, self.telnyx_mms_until))

    def _mms_urls(self, base):
        return [callback_url(base, 'telnyx/media/mms/%s/%s?sig=%s' % (self.id, i, self._mms_signature(i)))
                for i in range(1, self.num_media + 1)]

    @api.model
    def _mms_incoming_values(self, payload):
        profile = self.env['connect.telnyx.sms.profile']._sid()
        items = incoming(payload.get('media'))
        if (not items or not self.env['connect.call']._telnyx_signed_event()
                or not profile or payload.get('messaging_profile_id') != profile
                or not isinstance(payload.get('id'), str) or not IDENTIFIER.fullmatch(payload['id'])):
            return {'telnyx_mms_state': 'failed'}
        return {'telnyx_mms_state': 'pending', 'telnyx_mms_job': items, 'telnyx_sms_profile_sid': profile}

    @api.model
    def _cron_mms_files(self, limit=8):
        if not self.env.su and not self.env.user.has_group('connect.group_admin'):
            return
        messages = self.sudo()
        expired = messages.search([('telnyx_mms_state', '=', 'temporary'),
                                   ('telnyx_mms_until', '<=', int(time.time()))], limit=100)
        if expired:
            expired.write({'telnyx_mms_data': False, 'telnyx_mms_state': 'removed'})
        settings = self.env['connect.settings'].sudo()
        if settings._telnyx_binding_state() != 'ready':
            return
        rows = messages.search([('telnyx_mms_state', '=', 'pending')], order='write_date, id', limit=limit)
        key = settings.get_param('telnyx_api_key')
        profile = self.env['connect.telnyx.sms.profile']._current()
        for row in rows:
            values = {'telnyx_mms_job': False, 'telnyx_mms_state': 'failed'}
            items = incoming(row.telnyx_mms_job)
            if (not row.telnyx_masked and not profile._private() and items and len(items) == row.num_media
                    and row.telnyx_sms_profile_sid == settings.get_param('telnyx_messaging_profile_id')):
                try:
                    data = pack(fetch(item, key) for item in items)
                except requests.RequestException:
                    _log.warning('Unable to retrieve Telnyx MMS files on message %d', row.id)
                    if row.create_date > fields.Datetime.now() - timedelta(hours=1):
                        # Retry a temporary error after other pending messages.
                        row.write({'telnyx_mms_state': 'pending'})
                        continue
                except (OSError, UserError, ValueError):
                    _log.warning('Skipped an incomplete Telnyx MMS batch on message %d', row.id)
                else:
                    values.update(telnyx_mms_data=data, telnyx_mms_state='saved')
            row.write(values)

    @api.model
    def _mms_route(self, recipient, sender, pooled):
        compat.check_access(self, 'create')
        settings = self.env['connect.settings'].sudo()
        profile = self.env['connect.telnyx.sms.profile']._current()
        if (not profile or not profile.enabled or profile.uncertain
                or settings._get_message_provider() != 'telnyx'
                or not settings.get_param('telnyx_verify_requests')):
            raise UserError('Review the SMS profile and enable signed Telnyx webhooks before sending MMS.')
        self.env['connect.telnyx.sms.consent']._check_send(recipient, sender, profile.profile_sid)
        if pooled:
            profile._check_pool(mms=True)
        else:
            settings._telnyx_check_binding()
            if (not isinstance(sender, str) or not E164.fullmatch(sender)
                    or not any(line['number'] == sender and line['mms'] and line['company'] == self.env.company.id
                               for line in profile.snapshot['attached'])):
                raise UserError('Choose an active MMS sender for this company on the reviewed SMS profile.')
            if not profile._matches_snapshot(profile._read_profile(settings, profile.profile_sid)):
                raise UserError('Refresh the SMS profile before sending MMS.')
        return profile, media_base(settings.get_param('api_url'))

    @api.model
    def _queue_mms(self, recipient, sender, pooled, text, files, model, record_id):
        profile, base = self._mms_route(recipient, sender, pooled)
        private = profile._private()
        document = self._telnyx_message_document(model, record_id, post=not private)
        partner = False if private else self.env['res.partner'].get_partner_by_number(recipient).id
        row = self.with_context({}).sudo().create({
            'sender_user': self.env.uid, 'to_number': masked(recipient) if private else recipient,
            'from_number': POOL_PENDING if pooled else sender,
            'body': False if private else text, 'num_media': len(files), 'message_type': 'mms',
            'partner': partner, 'res_model': False if private else model,
            'res_id': False if private else record_id, 'status': 'unconfirmed',
            'telnyx_mms_until': int(time.time()) + LIFETIME,
            'telnyx_mms_data': pack(files), 'telnyx_mms_state': 'temporary' if private else 'saved',
            'telnyx_sms_profile_sid': profile.profile_sid, 'telnyx_masked': private, 'telnyx_pooled': pooled,
        })
        if document and not private:
            if hasattr(document, 'message_post'):
                body = Markup('{}<br/><a href="/web#id={}&amp;model=connect.message&amp;view_type=form">'
                              'Open MMS ({} files)</a>').format(text or '', row.id, len(files))
                document.with_context(mail_create_nosubscribe=True).message_post(
                    body=body, subtype_xmlid='mail.mt_note', message_type='sms')
        registry, uid, company, message_id = self.env.registry, self.env.uid, self.env.company.id, row.id

        # Telnyx must be able to fetch the committed files before it accepts the MMS.
        @self.env.cr.postcommit.add
        def submit():
            try:
                with registry.cursor() as cr:
                    env = api.Environment(cr, uid, {'allowed_company_ids': [company]})
                    env['connect.message'].browse(message_id)._submit_mms(recipient, text, base)
            except Exception:
                # The carrier error can include the customer number or a signed URL.
                _log.warning('Unconfirmed Telnyx MMS submission on message %d', message_id)

        return row

    def _submit_mms(self, recipient, text, base):
        self.ensure_one()
        compat.check_access(self, 'read')
        row = self.sudo()
        if (row.sender_user.id != self.env.uid or row.status != 'unconfirmed' or row.message_sid
                or row.telnyx_mms_until <= int(time.time()) or row.telnyx_mms_state not in ('temporary', 'saved')):
            return
        if (row.to_number != (masked(recipient) if row.telnyx_masked else recipient)
                or (not row.telnyx_masked and (row.body or '') != (text or ''))):
            raise UserError(CHECK)
        profile, current = self._mms_route(recipient, row.from_number, row.telnyx_pooled)
        if (current != base or profile.profile_sid != row.telnyx_sms_profile_sid
                or profile._private() != row.telnyx_masked):
            raise UserError(CHECK)
        data = {'to': recipient, 'type': 'MMS', 'messaging_profile_id': profile.profile_sid,
                'media_urls': row._mms_urls(base), 'text': text or ''}
        if not row.telnyx_pooled:
            data['from'] = row.from_number
        result = self.env['connect.settings'].sudo()._telnyx_api_request(
            'POST', 'messages/number_pool' if row.telnyx_pooled else 'messages', payload=data,
            idempotency_key=tools.hmac(row.env, 'connect.telnyx.mms.submit', (row.id, row.telnyx_mms_until)))
        item = result.get('data') if isinstance(result, dict) else None
        if (not isinstance(item, dict) or has_errors(result) or not isinstance(item.get('id'), str)
                or not IDENTIFIER.fullmatch(item['id'])):
            raise UserError(CHECK)
        row._check_new_receipt(item['id'])
        values = {'message_sid': item['id'], 'status': text_target(item).get('status', 'queued')}
        sender = row.from_number
        if row.telnyx_pooled and 'from' in item:
            origin = item['from']
            sender = origin.get('phone_number') if isinstance(origin, dict) else None
            if not isinstance(sender, str) or sender not in {n['number'] for n in profile.snapshot['attached']}:
                raise UserError(CHECK)
            values['from_number'] = sender
        if not matches_text_receipt(item, 'MMS', sender, recipient, profile.profile_sid):
            raise UserError(CHECK)
        row.write(values)
