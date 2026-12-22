# -*- coding: utf-8 -*-
import json
import logging
from datetime import timedelta
from urllib.parse import urljoin, urlparse

import requests

from odoo import models, fields, api, release
from odoo.exceptions import ValidationError
if release.version_info[0] >= 19:
    from odoo.models import Constraint

from odoo.addons.connect.models.settings import debug
from .whatsapp import address, is_bsuid, is_phone

logger = logging.getLogger(__name__)


class ConnectWhatsappSender(models.Model):
    _name = 'connect.whatsapp_sender'
    _description = 'Twilio WhatsApp Sender'
    _rec_name = 'number'
    _order = 'number'

    # Core identifiers
    sid = fields.Char(string='SID', index=True, readonly=True)
    number = fields.Char(required=True, help="Sender phone in E.164, e.g., +1234567890", readonly=True)
    status = fields.Char(readonly=True)
    url = fields.Char(readonly=True)
    offline_reasons = fields.Text(readonly=True)

    # Convenience fields
    number_id = fields.Many2one('connect.twilio.number', string='Linked Number', ondelete='set null',
                                help='Matched by phone number if available.', readonly=True)

    # Profile
    profile_name = fields.Char(string='Business Name', readonly=True)
    profile_about = fields.Char(string='About', readonly=True)
    profile_vertical = fields.Char(string='Vertical', readonly=True)
    profile_address = fields.Char(string='Address', readonly=True)
    profile_description = fields.Text(string='Description', readonly=True)
    callback_url = fields.Char(compute='_get_twilio_urls', compute_sudo=True)
    status_callback_url = fields.Char(compute='_get_twilio_urls', compute_sudo=True)

    # Properties
    messaging_limit = fields.Char(string='Messaging Limit', readonly=True)
    quality_rating = fields.Char(string='Quality Rating', readonly=True)

    # Voice application to use for WhatsApp voice calling integration
    voice_application = fields.Many2one('connect.twilio.twiml', string='Voice Application', ondelete='set null')

    # Local controls
    no_sync = fields.Boolean(string='Do not sync', default=False)
    is_default = fields.Boolean(string='Default WhatsApp Sender', help='Used as default when user has no personal sender set.')
    if release.version_info[0] >= 19:
        _sid_unique = Constraint('UNIQUE(sid)', 'This Sender SID already exists!')
        _number_unique = Constraint('UNIQUE(number)', 'This number already exists!')
    else:
        _sql_constraints = [
            ('sid_unique', 'UNIQUE(sid)', 'This Sender SID already exists!'),
            ('number_unique', 'UNIQUE(number)', 'This number already exists!'),
        ]

    @api.constrains('is_default')
    def _check_single_default(self):
        for rec in self:
            if rec.is_default:
                others = self.search([('is_default', '=', True), ('id', '!=', rec.id)], limit=1)
                if others:
                    raise ValidationError('Only one WhatsApp sender can be marked as default.')

    @api.onchange('number')
    def _onchange_number(self):
        for rec in self:
            num = self.env['connect.settings'].strip_number(rec.number) if hasattr(self.env['connect.settings'], 'strip_number') else rec.number
            candidate = f"+{num}" if num and not str(num).startswith('+') else num
            linked = self.env['connect.twilio.number'].search([('phone_number', '=', candidate)], limit=1)
            rec.number_id = linked.id if linked else False

    def _prepare_vals_from_api(self, data):
        profile = data.get('profile') or {}
        properties = data.get('properties') or {}
        vals = {
            'sid': data.get('sid'),
            'status': data.get('status'),
            'url': data.get('url'),
            'offline_reasons': json.dumps(data.get('offline_reasons')) if isinstance(data.get('offline_reasons'), (dict, list)) else data.get('offline_reasons'),
            'profile_name': profile.get('name'),
            'profile_about': profile.get('about'),
            'profile_vertical': profile.get('vertical'),
            'profile_address': profile.get('address'),
            'profile_description': profile.get('description'),
            'messaging_limit': properties.get('messaging_limit'),
            'quality_rating': properties.get('quality_rating'),
        }
        sender_id = data.get('sender_id')
        if sender_id and isinstance(sender_id, str) and sender_id.startswith('whatsapp:'):
            vals['number'] = sender_id.replace('whatsapp:', '', 1)
        # Link number if exists
        if vals.get('number'):
            linked = self.env['connect.twilio.number'].search([('phone_number', '=', vals['number'])], limit=1)
            if linked:
                vals['number_id'] = linked.id
        return vals

    def _get_twilio_urls(self):
        api_url = self.env['connect.settings'].get_param('api_url')
        edge = self.env['connect.settings'].get_param('twilio_edge')
        for rec in self:
            rec.callback_url = urljoin(api_url, f'twilio/webhook/message#e={edge}')
            rec.status_callback_url = urljoin(api_url, f'twilio/webhook/message_status#e={edge}')

    @api.model
    def sync(self):
        if release.version_info[0] >= 18:
            self.check_access('write')
        else:
            self.check_access_rights('write')
        settings = self.env['connect.settings'].sudo()
        account_sid = settings.get_param('account_sid')
        auth_token = settings.get_param('auth_token')
        if not account_sid or not auth_token:
            raise ValidationError('Twilio credentials are not configured.')
        url = 'https://messaging.twilio.com/v2/Channels/Senders'
        try:
            items, visited = [], set()
            params = {'Channel': 'whatsapp'}
            while url:
                parsed = urlparse(url)
                if (url in visited or parsed.scheme != 'https'
                        or parsed.hostname != 'messaging.twilio.com'):
                    raise ValidationError('Invalid WhatsApp sender pagination URL.')
                visited.add(url)
                resp = requests.get(url, params=params, auth=(account_sid, auth_token), timeout=30)
                resp.raise_for_status()
                data = resp.json()
                items.extend(data['senders'])
                next_page = (data.get('meta') or {}).get('next_page_url')
                url = urljoin(url, next_page) if next_page else None
                params = None
            twilio_sids = set()
            for item in items:
                if item.get('sid'):
                    twilio_sids.add(item.get('sid'))
                vals = self._prepare_vals_from_api(item)
                # Upsert by sid if present, else by number
                rec = self.search([('sid', '=', vals.get('sid'))]) if vals.get('sid') else self.browse()
                if not rec and vals.get('number'):
                    rec = self.search([('number', '=', vals['number'])])
                # Set default voice_application if not already set
                if not rec.voice_application and not vals.get('voice_application'):
                    domain_app = self.env['connect.twilio.domain'].get_domain_app()
                    if domain_app:
                        vals['voice_application'] = domain_app.id
                if rec:
                    # Respect local no_sync flag: skip updating this record from Twilio
                    if rec.no_sync:
                        continue
                    rec.write(vals)
                    debug(self, 'Updated a Whatsapp sender {}'.format(rec.number))
                else:
                    rec = self.create([vals])[0]
                    debug(self, 'Created a Whatsapp sender {}'.format(rec.number))
                # Update sender webhook endpoints in Twilio
                try:
                    sid = rec.sid or item.get('sid')
                    if sid:
                        debug(self, 'Update Whatsapp Sender Webhook in Twilio for sid {}'.format(sid))
                        update_url = f'https://messaging.twilio.com/v2/Channels/Senders/{sid}'
                        payload = {
                            'webhook': {
                                'callback_method': 'POST',
                                'callback_url': rec.callback_url,
                                'status_callback_method': 'POST',
                                'status_callback_url': rec.status_callback_url,
                            }
                        }
                        # Pass voice_application_sid when configured
                        if rec.voice_application and rec.voice_application.sid:
                            payload['configuration'] = {
                                'voice_application_sid': rec.voice_application.sid
                            }
                        resp_u = requests.post(update_url, auth=(account_sid, auth_token), json=payload, timeout=30)
                        if resp_u.status_code >= 400:
                            debug(self, 'Failed to update sender: {}: {} {}'.format(sid, resp_u.status_code, resp_u.text))
                            logger.warning('Failed to update sender %s: %s %s', sid, resp_u.status_code, resp_u.text)
                        else:
                            debug(self, 'Sender webhook updated.')
                    else:
                        debug(self, 'Cannot update Twilio Webhooks, no sid for Sender ID {}'.format(rec.id))
                except Exception as e:
                    logger.exception('Sender webhook update error: %s', e)
            # Remove local senders missing in Twilio (by sid)
            if twilio_sids:
                missing = self.search([('no_sync', '=', False), ('sid', '!=', False), ('sid', 'not in', list(twilio_sids))])
                if missing:
                    debug(self, 'Removing missing Whatsapp Senders: {}'.format(', '.join(
                        [k.number for k in missing])))
                    missing.unlink()
            settings.connect_notify('WhatsApp Senders synced')
        except Exception as e:
            raise ValidationError("Failed to sync WhatsApp Senders: {}".format(e))

    def action_sync(self):
        self.sync()
        return True

    @api.model
    def get_default_sender(self, user=None):
        """Return the first available WhatsApp sender.
        Preference order:
        - Given user's online connect_user.whatsapp_sender_id
        - Current env user's online connect_user.whatsapp_sender_id
        - Online sender with is_default = True
        - Any online sender
        """
        available_domain = [
            ('no_sync', '=', False),
            ('status', '=', 'ONLINE'),
        ]
        connect_user = False
        try:
            if user and getattr(user, '_name', '') == 'connect.user':
                connect_user = user
            elif user and getattr(user, '_name', '') == 'res.users':
                connect_user = user.connect_user
            else:
                connect_user = self.env.user.connect_user
        except Exception:
            connect_user = False
        # 1) User preference
        preferred = connect_user.whatsapp_sender_id if connect_user else False
        if (
            preferred
            and not preferred.no_sync
            and preferred.status == 'ONLINE'
        ):
            return preferred
        # 2) Default flag
        default = self.search(
            available_domain + [('is_default', '=', True)], limit=1
        )
        if default:
            return default
        # 3) Any
        return self.search(available_domain, limit=1)

    def send_whatsapp(self, recipient, body, res_model=None, res_id=None, raise_on_error=True,
                      content_sid=None, content_variables=None, composer_id=None, send_at=None):
        self.ensure_one()
        self.check_access('read')
        recipient = address(recipient)
        hidden = is_bsuid(recipient)
        if not hidden and not is_phone(recipient):
            raise ValidationError('Use a WhatsApp business-scoped ID or a phone number including + and country code.')
        if not is_phone(self.number) or self.no_sync or self.status != 'ONLINE':
            raise ValidationError('Select an online WhatsApp sender.')
        account = self.env['connect.settings'].get_param('account_sid')
        template = self.env['connect.message_content_template']
        if content_sid:
            template = template.search([('sid', '=', content_sid)], limit=1)
            if not template or (template.sender_id and template.sender_id != self):
                raise ValidationError('Select a template available for this sender.')
            if template.model_id and template.model_name != res_model:
                raise ValidationError('Choose a template for this document type.')
            if hidden and (template.is_call_request or template.content_type == 'whatsapp/authentication'
                           or template.category == 'AUTHENTICATION'):
                raise ValidationError('This template requires a phone number.')
            if template.is_contact_request and not hidden:
                raise ValidationError('Request contact details only when the phone number is hidden.')
            session = template.is_call_request or template.is_contact_request
            if session and send_at:
                raise ValidationError('Send contact and voice permission requests during the conversation.')
            if template.status != 'approved' and not (session and template.status == 'unsubmitted'):
                raise ValidationError('Select an approved WhatsApp template.')
        messages = self.env['connect.message']
        pair = [('account_sid', '=', account), ('message_type', '=', 'WhatsApp')]
        now = fields.Datetime.now()
        if not content_sid or template.is_call_request or template.is_contact_request:
            window = pair + [('from_number', '=', recipient), ('to_number', '=', self.number),
                             ('direction', '=', 'incoming'), ('status', '=', 'received'), ('twilio_unmatched', '=', False),
                             '|', ('twilio_received_at', '>', now - timedelta(hours=24)),
                             '&', ('twilio_received_at', '=', False),
                             ('create_date', '>', now - timedelta(hours=24))]
            if not messages.sudo().search_count(window):
                raise ValidationError('The 24-hour WhatsApp window is closed. Select an approved template.')
        if template.is_call_request:
            requests_sent = messages.sudo().search(pair + [
                ('from_number', '=', self.number), ('to_number', '=', recipient),
                ('twilio_call_request', '=', True), ('direction', '=', 'outgoing'),
                ('create_date', '>', now - timedelta(days=7))], order='create_date desc', limit=2)
            if len(requests_sent) >= 2 or (requests_sent and requests_sent[0].create_date > now - timedelta(days=1)):
                raise ValidationError('Calling permission requests are limited to one per day and two per week.')
        try:
            return messages._twilio_send(recipient, self.number, body, res_model, res_id,
                                         whatsapp=True, content_sid=content_sid,
                                         content_variables=content_variables,
                                         call_request=bool(template.is_call_request),
                                         composer_id=composer_id, send_at=send_at)
        except ValidationError:
            if raise_on_error:
                raise
            return False
