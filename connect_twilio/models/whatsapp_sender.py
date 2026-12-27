# -*- coding: utf-8 -*-
from odoo.addons.connect import compat
import json
from datetime import timedelta
from urllib.parse import urljoin


from odoo import models, fields, api, release
from odoo.exceptions import ValidationError
if release.version_info[0] >= 19:
    from odoo.models import Constraint

from .whatsapp import address, is_bsuid, is_phone


class ConnectWhatsappSender(models.Model):
    _name = 'connect.whatsapp_sender'
    _description = 'Twilio WhatsApp Sender'
    _rec_name = 'number'
    _order = 'number'

    twilio_account_sid = fields.Char(readonly=True, copy=False)

    # Core identifiers
    sid = fields.Char(string='SID', index=True, readonly=True, copy=False)
    number = fields.Char(required=True, help="Sender phone in E.164, e.g., +1234567890", copy=False)
    status = fields.Char(readonly=True, copy=False)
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
        if not isinstance(profile, dict) or not isinstance(properties, dict):
            raise ValidationError('Unexpected WhatsApp sender profile or properties.')
        vals = {
            'sid': data.get('sid'),
            # Twilio keeps an online sender in service while it applies a profile change.
            'status': 'ONLINE' if data.get('status') == 'ONLINE:UPDATING' else data.get('status'),
            'offline_reasons': json.dumps(data.get('offline_reasons')) if isinstance(data.get('offline_reasons'), (dict, list)) else data.get('offline_reasons'),
            'profile_name': profile.get('name'),
            'profile_about': profile.get('about'),
            'profile_vertical': profile.get('vertical'),
            'profile_address': profile.get('address'),
            'profile_description': profile.get('description'),
            'messaging_limit': str(properties.get('messaging_limit') or '') or False,
            'quality_rating': properties.get('quality_rating'),
        }
        sender_id = data.get('sender_id')
        if sender_id and isinstance(sender_id, str) and sender_id.startswith('whatsapp:'):
            vals['number'] = sender_id.replace('whatsapp:', '', 1)
        return vals

    def _get_twilio_urls(self):
        api_url = self.env['connect.settings'].get_param('api_url')
        edge = self.env['connect.settings'].get_param('twilio_edge')
        for rec in self:
            rec.callback_url = urljoin(api_url, f'twilio/webhook/message#e={edge}')
            rec.status_callback_url = urljoin(api_url, f'twilio/webhook/message_status#e={edge}')

    @api.model
    def sync(self):
        return self.env['connect.settings']._twilio_open_catalog('senders')

    def action_sync(self):
        return self.sync()

    @api.model
    def _registration(self, account, number):
        return self.sudo().search([
            ('number', '=', number), ('twilio_account_sid', 'in', [False, account])], limit=1)

    @api.model
    def get_default_sender(self, user=None):
        """Return the first available WhatsApp sender.
        Preference order:
        - Given user's online connect_user.whatsapp_sender_id
        - Current env user's online connect_user.whatsapp_sender_id
        - Online sender with is_default = True
        - Any online sender
        """
        account = self.env['connect.settings'].get_param('account_sid')
        available_domain = [
            ('twilio_account_sid', 'in', [False, account]),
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
            and (not preferred.twilio_account_sid or preferred.twilio_account_sid == account)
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

    def _conversation_domain(self, account):
        self.ensure_one()
        return [('account_sid', '=', account), ('message_type', '=', 'WhatsApp'),
                ('twilio_wa_registration', '=', self.sid)]

    def _check_service_window(self, account, recipient, now, *, location=False):
        since = now - timedelta(hours=24)
        window = self._conversation_domain(account) + [
            ('from_number', '=', recipient), ('to_number', '=', self.number),
            ('direction', '=', 'incoming'), ('status', '=', 'received'), ('twilio_unmatched', '=', False),
            '|', ('twilio_received_at', '>', since),
            '&', ('twilio_received_at', '=', False), ('create_date', '>', since)]
        if location:
            window += [('twilio_verified_arrival', '=', True), ('twilio_company_id', '=', self.env.company.id),
                       ('twilio_message_region', '=', 'us1')]
        if not compat.search_count(self.env['connect.message'].sudo(), window, limit=1):
            raise ValidationError('The 24-hour WhatsApp window is closed. Select an approved template.')

    def send_whatsapp(self, recipient, body, res_model=None, res_id=None, raise_on_error=True,
                      content_sid=None, content_variables=None, composer_id=None, send_at=None, shorten=False,
                      location=None):
        self.ensure_one()
        compat.check_access(self, 'read')
        if location is not None and (content_sid or content_variables or composer_id or send_at or shorten):
            raise ValidationError('Send a location separately from files, templates, scheduling and link tracking.')
        recipient = address(recipient)
        hidden = is_bsuid(recipient)
        if not hidden and not is_phone(recipient):
            raise ValidationError('Use a WhatsApp business-scoped ID or a phone number including + and country code.')
        if not is_phone(self.number) or self.no_sync or self.status != 'ONLINE':
            raise ValidationError('Select an online WhatsApp sender.')
        account = self.env['connect.settings'].get_param('account_sid')
        if self.twilio_account_sid and self.twilio_account_sid != account:
            raise ValidationError('Select a WhatsApp sender from the active account.')
        template = self.env['connect.message_content_template']
        if content_sid:
            template = template.search([('sid', '=', content_sid), ('twilio_account_sid', 'in', [False, account])], limit=2)
            if len(template) != 1 or (template.sender_id and template.sender_id != self):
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
        now = fields.Datetime.now()
        if not content_sid or template.is_call_request or template.is_contact_request:
            self._check_service_window(account, recipient, now, location=location is not None)
        if template.is_call_request:
            requests_sent = messages.sudo().search(self._conversation_domain(account) + [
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
                                         composer_id=composer_id, send_at=send_at, shorten=shorten, location=location)
        except ValidationError:
            if raise_on_error:
                raise
            return False
