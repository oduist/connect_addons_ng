"""Opt-in support images on an active, company-bound voice call."""
from odoo.addons.connect import compat
from datetime import timedelta
from io import BytesIO
import re
import secrets
import struct
from urllib.parse import urlsplit

from PIL import Image, ImageOps
import requests

from odoo import api, fields, models, tools
from odoo.exceptions import AccessError, UserError, ValidationError

from .ai_messaging import ADMIN, PROFILE
from .ai_results import IDENTIFIER
from .message import matches_text_receipt, text_target
from .utils import has_errors


MAX_BYTES = 5 * 1024 * 1024
MAX_FILES = 10
# Common 12-megapixel cameras produce 4032 x 3024 = 12,192,768 pixels.
MAX_PIXELS = 12500000
IMAGE_FORMATS = {'image/jpeg': 'JPEG', 'image/png': 'PNG', 'image/webp': 'WEBP'}
PHONE = re.compile(r'\+[1-9][0-9]{7,14}')
TEMP = 'base.group_no_one'
PROTECTED = {'telnyx_photo_request', 'telnyx_photo_expires', 'telnyx_photo_job',
             'telnyx_service_photos', 'telnyx_photo_status', 'telnyx_diagrams_sid',
             'telnyx_photo_ticket'}
TOOLS = ('request_service_photos', 'send_service_images')


def image_url(value, *, incoming=False):
    if (not isinstance(value, str) or not 1 <= len(value) <= 2048 or not value.isascii()
            or re.search(r'[\x00-\x20\\\x7f]', value)):
        return False
    try:
        url = urlsplit(value)
        if (url.scheme != 'https' or not url.hostname or url.username is not None
                or url.password is not None or url.port is not None or url.fragment or not url.path):
            return False
    except ValueError:
        return False
    if incoming:
        return url.netloc == 'media.telnyx.com' and '..' not in url.path
    return (not url.query and bool(re.fullmatch(r'(?:[a-z0-9-]+\.)+[a-z]{2,63}', url.netloc))
            and url.path.lower().endswith(('.jpg', '.jpeg', '.png', '.webp')))


def media_items(items):
    if not isinstance(items, list) or not 1 <= len(items) <= MAX_FILES:
        return []
    size, seen, result = 0, set(), []
    for item in items:
        if not isinstance(item, dict):
            return []
        url, mime, length = item.get('url'), item.get('content_type'), item.get('size')
        if (not image_url(url, incoming=True) or url in seen or not isinstance(mime, str)
                or mime not in IMAGE_FORMATS or type(length) is not int or length <= 0):
            return []
        seen.add(url)
        size += length
        if size > MAX_BYTES:
            return []
        result.append({'url': url, 'content_type': mime, 'size': length})
    return result


def fetch_photo(item):
    """Do not forward credentials or follow a carrier media redirect."""
    with requests.get(item['url'], stream=True, allow_redirects=False, timeout=(2, 4)) as response:
        if (response.status_code != 200 or
                response.headers.get('Content-Type', '').split(';')[0].lower() != item['content_type']):
            raise ValueError('Unexpected media response.')
        data = bytearray()
        for part in response.iter_content(64 * 1024):
            data.extend(part)
            if len(data) > item['size'] or len(data) > MAX_BYTES:
                raise ValueError('Oversized image.')
        if len(data) != item['size']:
            raise ValueError('Incomplete media response.')
    try:
        return clean_photo(data, item['content_type'])
    except Exception as error:
        # Decoders raise many types on damaged metadata. One photo must not stop the queue.
        raise ValueError('Unreadable image (%s).' % type(error).__name__) from None


def clean_photo(data, content_type):
    with Image.open(BytesIO(data), formats=[IMAGE_FORMATS[content_type]]) as image:
        # A phone JPEG may embed a preview or depth map as an extra frame.
        if (image.width * image.height > MAX_PIXELS
                or (content_type != 'image/jpeg' and getattr(image, 'n_frames', 1) != 1)):
            raise ValueError('Expected a single service photo.')
        # Discard metadata, including original GPS coordinates and camera serial number.
        clean = ImageOps.exif_transpose(image).convert('RGB')
        clean.info.clear()
        # A higher quality than the source inflates a photo past the storage limit.
        limit = len(data) if content_type == 'image/jpeg' else MAX_BYTES
        for quality in (89, 80, 70, 60, 50):
            result = BytesIO()
            clean.save(result, format='JPEG', quality=quality)
            if result.tell() <= limit:
                break
        return result.getvalue()


class Messaging(models.Model):
    _inherit = PROFILE

    keep_service_photos = fields.Boolean('Save confirmed service photos', copy=False,
        help='Requires a signed messaging webhook, customer permission and the spoken request code.')
    service_image_caption = fields.Char('Image set description', size=160, copy=False)
    service_image_urls = fields.Text('Approved public image URLs', copy=False,
        help='One direct public HTTPS image per line, up to 10 files and 5 MiB combined.')

    def _service_images(self):
        return [line.strip() for line in (self.service_image_urls or '').splitlines() if line.strip()]

    @api.constrains('keep_service_photos', 'service_image_caption', 'service_image_urls', 'mms_number_id')
    def _check_service_images(self):
        for rec in self:
            urls = rec._service_images()
            if (urls or rec.keep_service_photos) and not rec.mms_number_id:
                raise ValidationError('Select the MMS number first.')
            if bool(urls) != bool((rec.service_image_caption or '').strip()):
                raise ValidationError('Provide both a description and the approved public image URLs.')
            if len(urls) > MAX_FILES or len(set(urls)) != len(urls) or not all(map(image_url, urls)):
                raise ValidationError('Use up to ten different public HTTPS JPEG, PNG or WebP links without query strings.')


class Assistant(models.Model):
    _inherit = 'connect.telnyx.ai_assistant'

    def _tool_payload(self):
        tools_list = super()._tool_payload()
        profile = self._messaging_profile()
        if not profile or not profile.mms_number_id:
            return tools_list
        consent = {'confirmed': {'type': 'boolean', 'description': 'True only after explicit caller consent.'}}
        if profile.keep_service_photos:
            tools_list.append(self._webhook_tool(
                'request_service_photos',
                'After consent to save repair photos, get the MMS number and eight-digit code. '
                'Ask for the code in the message text. Call again to check receipt. Never request IDs.',
                consent, ['confirmed']))
            for tool in tools_list:
                webhook = tool.get('webhook', {})
                if webhook.get('name') == 'upsert_helpdesk_ticket':
                    webhook['body_parameters']['properties']['attach_service_photos'] = {
                        'type': 'boolean', 'description': 'Only after the caller agrees to attach the saved photos.'}
        if profile._service_images():
            tools_list.append(self._webhook_tool(
                'send_service_images',
                'Send this approved image set once by MMS after explicit caller consent: %s'
                % profile.service_image_caption, consent, ['confirmed']))
        return tools_list

    def _execute_tool(self, tool_name, payload, call_control_id=None):
        if tool_name not in TOOLS:
            result = super()._execute_tool(tool_name, payload, call_control_id)
            if (tool_name == 'upsert_helpdesk_ticket' and result.get('ok') is True
                    and result.get('ticket_id') and payload.get('attach_service_photos') is True):
                call = self.env['connect.call']._telnyx_call_for_sid(call_control_id)
                result['photos_attached'] = bool(call and call.telnyx_call_sid == call_control_id
                                                 and call._attach_telnyx_photos(
                                                     self.sudo(), result['ticket_id'], payload.get('phone')))
            return result
        if not isinstance(payload, dict) or set(payload) != {'confirmed'} or payload['confirmed'] is not True:
            return {'ok': False, 'error': 'confirmation_required'}
        call = self.env['connect.call']._telnyx_call_for_sid(call_control_id)
        if not call or call.telnyx_call_sid != call_control_id or not call._service_photo_route(self):
            return {'ok': False, 'error': 'call_not_available'}
        profile = self._messaging_profile()
        if tool_name == 'request_service_photos' and profile.keep_service_photos:
            return call._issue_photo_request(profile)
        if tool_name == 'send_service_images' and profile._service_images():
            return call._send_telnyx_diagrams(profile)
        return {'ok': False, 'error': 'photos_disabled'}


class Call(models.Model):
    _inherit = 'connect.call'

    telnyx_photo_request = fields.Char(copy=False, readonly=True, index='btree_not_null', groups=TEMP)
    telnyx_photo_expires = fields.Datetime(copy=False, readonly=True, index='btree_not_null', groups=TEMP)
    telnyx_photo_job = compat.Json(copy=False, readonly=True, groups=TEMP)
    telnyx_service_photos = fields.Many2many(
        'ir.attachment', 'connect_telnyx_service_photos_rel', 'call_id', 'attachment_id',
        string='Service photos', readonly=True, copy=False)
    telnyx_photo_status = fields.Selection([
        ('waiting', 'Waiting for photos'), ('pending', 'Receiving photos'), ('saved', 'Photos saved'),
        ('expired', 'Request expired'), ('failed', 'Photos unavailable'),
    ], readonly=True, copy=False, string='Service photo status')
    telnyx_photo_ticket = fields.Integer(readonly=True, copy=False, groups=TEMP)
    telnyx_diagrams_sid = fields.Char(readonly=True, copy=False, groups=ADMIN, string='Image set message')

    @api.model_create_multi
    def create(self, vals_list):
        if not self.env.su and any(PROTECTED.intersection(vals) for vals in vals_list):
            raise AccessError('Service photos are managed by Telnyx call events.')
        return super().create(vals_list)

    def write(self, vals):
        if not self.env.su and PROTECTED.intersection(vals):
            raise AccessError('Service photos are managed by Telnyx call events.')
        return super().write(vals)

    def _service_photo_route(self, assistant, *, previously_received=False):
        self.ensure_one()
        call = self.sudo()
        profile = assistant._messaging_profile()
        if (not profile or profile.state != 'active' or not profile.mms_number_id
                or not assistant.active or call.telnyx_ai_assistant != assistant
                or not call.telnyx_ai_conversation_id or not call.telnyx_call_sid
                or call.telnyx_ai_fallback_user or call.direction != 'incoming'
                or (not previously_received and not call._telnyx_ai_line_active())
                or not PHONE.fullmatch(call.caller or '') or call.caller == call.called
                or call.called != profile.mms_number_id.phone_number
                or call._telnyx_route_company() != profile.company_id
                or profile.mms_number_id.routing_company_id != profile.company_id
                or not profile.mms_number_id.active or profile.mms_number_id._release_pending()
                or profile.mms_number_id.released_at):
            return False
        settings = call.env['connect.settings'].with_company(profile.company_id)
        return bool(settings._telnyx_binding_state() == 'ready' and settings.get_param('telnyx_verify_requests')
                    and not settings.get_param('telnyx_private_analysis'))

    def _issue_photo_request(self, profile):
        self.ensure_one()
        now = fields.Datetime.now()
        if self.telnyx_photo_status in ('pending', 'saved'):
            return {'ok': True, 'status': self.telnyx_photo_status, 'received': len(self.telnyx_service_photos)}
        if not self.telnyx_photo_request or self.telnyx_photo_expires <= now:
            self.write({'telnyx_photo_request': '%08d' % secrets.randbelow(100000000),
                        'telnyx_photo_job': {'profile': profile.id, 'profile_sid': profile.profile_sid,
                                             'conversation': self.telnyx_ai_conversation_id},
                        'telnyx_photo_expires': now + timedelta(minutes=10), 'telnyx_photo_status': 'waiting'})
        elif not self._photo_request_matches(profile):
            return {'ok': False, 'error': 'profile_changed'}
        return {'ok': True, 'status': 'waiting', 'number': self.called, 'code': self.telnyx_photo_request,
                'expires_utc': fields.Datetime.to_string(self.telnyx_photo_expires)}

    def _photo_request_matches(self, profile):
        job = self.telnyx_photo_job or {}
        return (profile.id == job.get('profile') and profile.profile_sid == job.get('profile_sid')
                and self.telnyx_ai_conversation_id == job.get('conversation'))

    def _photo_ledger(self, sid, count, *, incoming, status='sent', profile=False):
        message = self.env['connect.message'].sudo()
        try:
            message._check_new_receipt(sid)
        except ValidationError:
            return False
        return message.create({
            'message_sid': sid, 'message_type': 'mms', 'num_media': count,
            'from_number': self.caller if incoming else self.called,
            'to_number': self.called if incoming else self.caller,
            'status': 'received' if incoming else status, 'telnyx_service_call_id': self.id,
            'telnyx_sms_profile_sid': profile,
            'res_model': self._name, 'res_id': self.id,
            'body': 'Customer service photos' if incoming else 'Approved service images',
        })

    def _send_telnyx_diagrams(self, profile):
        self.ensure_one()
        if self.telnyx_diagrams_sid:
            return {'ok': True, 'status': 'already_sent'}
        settings = self.env['connect.settings'].sudo().with_company(profile.company_id)
        if self.env['connect.telnyx.sms.consent']._latest(self.caller, profile.profile_sid).blocked:
            return {'ok': False, 'error': 'recipient_opted_out'}
        if profile._profile(settings).get('ai_assistant_id') != profile.assistant_id.sid:
            return {'ok': False, 'error': 'profile_changed'}
        urls = profile._service_images()
        payload = {'from': self.called, 'to': self.caller, 'type': 'MMS', 'media_urls': urls,
                   'messaging_profile_id': profile.profile_sid, 'text': profile.service_image_caption}
        key = tools.hmac(self.env, 'connect.telnyx.service.mms', (self.id, self.telnyx_call_sid))
        try:
            response = settings._telnyx_api_request('POST', 'messages', payload=payload,
                                                     idempotency_key=key, timeout=3)
        except UserError:
            return {'ok': False, 'error': 'delivery_unconfirmed'}
        item = response.get('data') if isinstance(response, dict) else None
        if (not isinstance(item, dict) or has_errors(response)
                or not isinstance(item.get('id'), str)
                or not IDENTIFIER.fullmatch(item['id'])
                or not matches_text_receipt(item, 'MMS', self.called, self.caller, profile.profile_sid)):
            return {'ok': False, 'error': 'delivery_unconfirmed'}
        if not self._photo_ledger(item['id'], len(urls), incoming=False, profile=profile.profile_sid,
                                  status=text_target(item).get('status', 'sent')):
            return {'ok': False, 'error': 'delivery_unconfirmed'}
        self.telnyx_diagrams_sid = item['id']
        return {'ok': True, 'status': 'submitted', 'count': len(urls)}

    def _telnyx_photo_destination(self, ticket_id):
        # The optional Helpdesk bridge owns the lookup and ticket creation.
        return self.env['helpdesk.ticket'].sudo().browse(ticket_id).exists()

    def _attach_telnyx_photos(self, assistant, ticket_id, requested_phone):
        if (not self or type(ticket_id) is not int or ticket_id < 1
                or self.telnyx_photo_status != 'saved' or not self.telnyx_service_photos
                or not self._service_photo_route(assistant)
                or not assistant._messaging_profile().keep_service_photos
                or (requested_phone and requested_phone != self.caller)
                or not assistant._helpdesk_tool_available()):
            return False
        ticket = self._telnyx_photo_destination(ticket_id)
        if (not ticket or ticket._name != 'helpdesk.ticket' or ticket.id != ticket_id
                or ticket.company_id != self._telnyx_route_company()
                or not self.partner or ticket.partner_id != self.partner
                or re.sub(r'[ ()-]', '', ticket.partner_phone or '') != self.caller
                or ('ticket' in self._fields and self.ticket and self.ticket != ticket)
                or any(image.public or image.res_model != self._name or image.res_id != self.id
                       for image in self.telnyx_service_photos)):
            return False
        if self.telnyx_photo_ticket:
            return self.telnyx_photo_ticket == ticket.id
        self.telnyx_photo_ticket = ticket.id
        for image in self.telnyx_service_photos:
            image.copy({'res_model': ticket._name, 'res_id': ticket.id, 'company_id': ticket.company_id.id,
                        'public': False, 'access_token': False})
        ticket.message_post(body='The caller confirmed the attached service photos.', subtype_xmlid='mail.mt_note')
        return True

    @api.model
    def _receive_telnyx_photos(self, payload):
        """Return True when the MMS belongs to a dedicated, private photo route."""
        if not isinstance(payload, dict) or str(payload.get('type') or '').lower() != 'mms':
            return False
        to = payload.get('to')
        if not isinstance(to, list) or not to or not isinstance(to[0], dict):
            return False
        receiver = to[0].get('phone_number')
        if not isinstance(receiver, str) or not PHONE.fullmatch(receiver):
            return False
        profiles = self.env[PROFILE].sudo().search([
            ('mms_number_id.phone_number', '=', receiver), ('state', '=', 'active')], limit=2)
        sender = payload.get('from')
        code = payload.get('text')
        event = payload.get('id')
        if (not isinstance(sender, dict) or not isinstance(sender.get('phone_number'), str)
                or not isinstance(code, str) or not re.fullmatch('[0-9]{8}', code.strip())):
            return bool(profiles)
        # A reply to a live code stays private even after the number moves
        # to an ordinary inbox. Consumed codes are covered by the message ID.
        now = fields.Datetime.now()
        call = self.sudo().search([
            ('telnyx_photo_request', '=', code.strip()), ('telnyx_photo_expires', '>', now),
            ('telnyx_photo_status', '=', 'waiting'), ('called', '=', receiver),
            ('caller', '=', sender['phone_number']),
        ], limit=2)
        if not profiles:
            if call:
                return True
            if not isinstance(event, str) or not IDENTIFIER.fullmatch(event):
                return False
            return bool(compat.search_count(self.env['connect.message'].sudo(), [
                ('message_sid', '=', event), ('telnyx_service_call_id', '!=', False)], limit=1))
        if (len(profiles) != 1 or len(to) != 1 or not profiles.keep_service_photos
                or not self._telnyx_signed_event() or payload.get('messaging_profile_id') != profiles.profile_sid
                or not isinstance(event, str) or not IDENTIFIER.fullmatch(event)
                or len(call) != 1 or not call._photo_request_matches(profiles)):
            return True
        items = media_items(payload.get('media'))
        if (not items or not call._service_photo_route(profiles.assistant_id)
                or not call._photo_ledger(event, len(items), incoming=True)):
            return True
        call.write({'telnyx_photo_request': False, 'telnyx_photo_status': 'pending',
                    'telnyx_photo_expires': now + timedelta(minutes=10),
                    'telnyx_photo_job': dict(call.telnyx_photo_job, items=items)})
        return True

    @api.model
    def _process_telnyx_photos(self):
        now = fields.Datetime.now()
        self.sudo().search([('telnyx_photo_expires', '<=', now)], limit=200).write({
            'telnyx_photo_status': 'expired', 'telnyx_photo_job': False,
            'telnyx_photo_request': False, 'telnyx_photo_expires': False})
        pending = self.sudo().search([('telnyx_photo_status', '=', 'pending'),
                                      ('telnyx_photo_expires', '>', now)], order='id', limit=5)
        for call in pending:
            try:
                with self.env.cr.savepoint():
                    call._save_telnyx_photos()
            except UserError:
                # Roll back partial attachments without retaining signed media URLs.
                call.write({'telnyx_photo_status': 'failed', 'telnyx_photo_job': False,
                            'telnyx_photo_expires': False})

    def _save_telnyx_photos(self):
        self.ensure_one()
        job = self.telnyx_photo_job or {}
        profile = self.telnyx_ai_assistant._messaging_profile() if self.telnyx_ai_assistant else False
        vals = {'telnyx_photo_status': 'failed', 'telnyx_photo_job': False, 'telnyx_photo_expires': False}
        items = media_items(job.get('items'))
        if (profile and self._photo_request_matches(profile) and profile.keep_service_photos and items
                and self._service_photo_route(profile.assistant_id, previously_received=True)):
            try:
                contents = []
                for item in items:
                    contents.append(fetch_photo(item))
                    if sum(map(len, contents)) > MAX_BYTES:
                        raise ValueError('Service photos exceed the storage limit.')
            except (OSError, ValueError, SyntaxError, EOFError, struct.error, Image.DecompressionBombError):
                # Signed media links can include temporary credentials. Never log them.
                pass
            else:
                images = self.env['ir.attachment'].sudo().create([{
                    'name': 'service-%s-%s.jpg' % (self.id, index), 'res_model': self._name,
                    'company_id': profile.company_id.id,
                    'res_id': self.id, 'mimetype': 'image/jpeg', 'raw': image, 'public': False,
                } for index, image in enumerate(contents, 1)])
                vals.update(telnyx_photo_status='saved', telnyx_service_photos=[(6, 0, images.ids)])
        self.write(vals)


class Message(models.Model):
    _inherit = 'connect.message'

    telnyx_service_call_id = fields.Many2one('connect.call', readonly=True, copy=False,
                                            index='btree_not_null', ondelete='cascade')

    @api.model_create_multi
    def create(self, vals_list):
        if not self.env.su and any(vals.get('telnyx_service_call_id') for vals in vals_list):
            raise AccessError('Service media receipts are created by Telnyx.')
        return super().create(vals_list)

    def write(self, vals):
        if not self.env.su and ('telnyx_service_call_id' in vals or self.sudo().mapped('telnyx_service_call_id')):
            raise AccessError('Service media receipts are read-only.')
        return super().write(vals)
