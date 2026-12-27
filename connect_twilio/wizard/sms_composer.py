# -*- coding: utf-8 -*-
import json

from odoo import api, models, fields
from odoo.exceptions import AccessError, UserError, ValidationError

from odoo.addons.connect import compat
from odoo.addons.connect.models.message import composer_numbers

from ..models.sms_options import ENCODINGS
from ..models.twilio_api import region, revision


class SendSMS(models.TransientModel):
    _inherit = 'sms.composer'

    twilio_use_rcs = fields.Boolean('Send via RCS', copy=False)
    twilio_rcs_expected = fields.Char(default=lambda self: self._default_rcs_expected(), copy=False)
    twilio_rcs_label = fields.Char('RCS service', compute='_compute_rcs_label')
    twilio_rcs_account = fields.Char(compute='_compute_rcs_label')
    twilio_rcs_template_id = fields.Many2one('connect.message_content_template', 'RCS template', copy=False)
    twilio_rcs_variables = fields.Text('Template values', copy=False)
    twilio_rcs_content = fields.Char(copy=False)
    twilio_rcs_backup = fields.Text(copy=False)
    twilio_rcs_preview = fields.Text('RCS preview', compute='_compute_rcs_preview')
    twilio_rcs_alternatives = fields.Text('Fallback preview', compute='_compute_rcs_preview')
    outgoing_callerid = fields.Selection(selection='_list_all_numbers')
    twilio_upload_ids = fields.Many2many('ir.attachment', 'connect_twilio_sms_file_rel', 'composer', 'attachment',
                                         string='Attach files', copy=False)
    twilio_can_upload = fields.Boolean(compute='_compute_twilio_options')
    twilio_service_label = fields.Char('Messaging Service', compute='_compute_twilio_options')
    twilio_auto_sender = fields.Boolean(compute='_compute_twilio_options')
    twilio_can_shorten = fields.Boolean(compute='_compute_twilio_options')
    twilio_shorten_urls = fields.Boolean(
        'Shorten links', copy=False,
        help='Use only with permission to track visits. Clicks appear here if reports are routed to Connect.')
    twilio_delivery_options = fields.Boolean('Delivery options', copy=False)
    twilio_validity_period = fields.Integer('Queue limit (seconds)', copy=False,
        help='1 to 36,000 seconds while queued at Twilio. Zero uses the service default.')
    twilio_smart_encoding = fields.Selection(ENCODINGS, 'Smart Encoding', copy=False)
    twilio_can_redact = fields.Boolean(compute='_compute_twilio_options')
    twilio_hide_text = fields.Boolean('Hide text at Twilio', copy=False)
    twilio_mask_recipient = fields.Boolean('Mask recipient at Twilio', copy=False)
    twilio_can_text_mms = fields.Boolean(compute='_compute_twilio_options')
    twilio_as_mms = fields.Boolean('Send text as one MMS', copy=False)
    twilio_can_schedule = fields.Boolean(compute='_compute_twilio_options')
    twilio_send_at = fields.Datetime('Send at', copy=False)
    twilio_feedback = fields.Boolean('Track customer action', copy=False,
        help='Use for an SMS with a measurable action. Confirm it on the receipt after the customer acts.')
    twilio_sms_expected = fields.Char(default=lambda self: self._sms_route_revision(), copy=False)
    twilio_sms_region = fields.Char(compute='_compute_twilio_options')
    twilio_can_send_sms = fields.Boolean(compute='_compute_twilio_can_send_sms')

    recipient_single_number_itf = fields.Char(compute='_compute_twilio_recipient')

    # Odoo 15 fills the editable number while it computes the stored one. That
    # restores a recipient the user has cleared, and the message is sent to the
    # contact after all. Compute them separately, as Odoo 17 does.
    @api.depends('res_model', 'number_field_name')
    def _compute_twilio_recipient(self):
        for composer in self:
            records = composer._get_records()
            if (not records or not isinstance(records, self.pool['mail.thread'])
                    or not composer.comment_single_recipient):
                composer.recipient_single_number_itf = ''
            elif not composer.recipient_single_number_itf:
                records.ensure_one()
                info = records._sms_get_recipients_info(
                    force_field=composer.number_field_name, partner_fallback=True)[records.id]
                composer.recipient_single_number_itf = info['number'] or ''

    def _compute_recipient_single(self):
        entered = [(composer, composer.recipient_single_number_itf) for composer in self]
        super()._compute_recipient_single()
        for composer, number in entered:
            if composer.recipient_single_number_itf != number:
                composer.recipient_single_number_itf = number

    def _twilio_recipient(self):
        """Read the edited number in the country of the document."""
        self.ensure_one()
        value = self.recipient_single_number_itf
        record = self._get_records()
        if not value or not record:
            return False
        compat.check_access(record, 'read')
        return compat.phone_number(record, value)

    # Odoo 18 needs a form dependency to evaluate these flags on the initial onchange.
    @api.depends('composition_mode', 'res_model')
    @api.depends_context('uid', 'company')
    def _compute_twilio_can_send_sms(self):
        try:
            selected = self.env['connect.settings']._get_message_provider()
        except UserError:
            selected = False
        self.twilio_can_send_sms = selected == 'twilio'

    @api.depends('composition_mode', 'res_model')
    @api.depends_context('uid', 'company')
    def _compute_twilio_options(self):
        settings = self.env['connect.settings'].sudo()
        service = settings._delivery_service(False) if self.env.user.has_group('connect.group_user') else False
        self.twilio_service_label = service.friendly_name if service else False
        self.twilio_auto_sender = bool(service and settings.get_param('twilio_sms_policy') != 'caller')
        selected = settings.get_param('twilio_region') or 'us1'
        self.twilio_sms_region = selected
        self.twilio_can_redact = bool(selected == 'us1' and service and service.allow_sms_redaction)
        self.twilio_can_text_mms = bool(selected == 'us1' and service and service.allow_text_mms)
        self.twilio_can_upload = selected == 'us1' and settings.get_param('twilio_allow_uploads')
        self.twilio_can_shorten = bool(selected == 'us1' and service and service.link_enabled and service._shortening_ready())
        self.twilio_can_schedule = selected == 'us1' and bool(service or settings.get_param('twilio_message_service_sid'))

    @api.model
    def _sms_route_revision(self):
        # A stale composer must not silently switch company, service or region.
        settings = self.env['connect.settings']
        try:
            if settings._get_message_provider() != 'twilio':
                return False
        except UserError:
            return False
        panel = settings.sudo()
        service = panel._delivery_service(False)
        sender = panel.get_param('twilio_sms_sender_id')
        return revision(self.env.company.id, panel.get_param('account_sid'), region(self.env),
                        service and service.sid, panel.get_param('twilio_sms_policy'),
                        sender and sender.sid, panel.get_param('twilio_message_service_sid'))

    @api.model
    def _rcs_selection(self):
        settings = self.env['connect.settings']
        try:
            if settings.sudo().get_param('twilio_rcs_service_id') and settings._get_message_provider() == 'twilio':
                return settings._rcs_route(self.env.company)
        except (UserError, AccessError):
            return False
        return False

    @api.model
    def _default_rcs_expected(self):
        selection = self._rcs_selection()
        return selection and selection.digest

    @api.depends('composition_mode', 'res_model')
    @api.depends_context('uid', 'company')
    def _compute_rcs_label(self):
        selection = self._rcs_selection()
        self.twilio_rcs_label = selection.label if selection else False
        self.twilio_rcs_account = self.env['connect.settings'].get_param('account_sid') if selection else False

    @api.depends('twilio_use_rcs', 'twilio_rcs_template_id', 'twilio_rcs_variables')
    def _compute_rcs_preview(self):
        for wizard in self:
            template = wizard.twilio_rcs_template_id
            data = template._rcs_preview(wizard.twilio_rcs_variables) if template and wizard.twilio_use_rcs else {}
            wizard.twilio_rcs_preview = data.get('primary')
            wizard.twilio_rcs_alternatives = data.get('fallback')

    @api.onchange('twilio_delivery_options', 'twilio_as_mms')
    def _onchange_delivery_options(self):
        if not self.twilio_delivery_options:
            self.twilio_as_mms = False
        if not self.twilio_delivery_options or self.twilio_as_mms:
            self.twilio_validity_period = 0
            self.twilio_smart_encoding = False

    @api.onchange('twilio_use_rcs')
    def _onchange_rcs_mode(self):
        if not self.twilio_use_rcs:
            self.twilio_rcs_template_id = False
            self._onchange_rcs_content()

    @api.onchange('twilio_rcs_template_id')
    def _onchange_rcs_content(self):
        template = self.twilio_rcs_template_id
        if not template:
            if self.twilio_rcs_content:
                self.body = self.twilio_rcs_backup
            self.twilio_rcs_backup = self.twilio_rcs_variables = self.twilio_rcs_content = False
            return
        if not self.twilio_rcs_content:
            self.twilio_rcs_backup = self.body
        data = template._rcs_preview()
        self.twilio_rcs_content = data['revision']
        self.twilio_rcs_variables = json.dumps(dict.fromkeys(data['keys'], '')) if data['keys'] else False
        # The base composer requires a body. The send path always recomputes it from Content.
        self.body = data['primary']

    @api.onchange('twilio_rcs_variables')
    def _onchange_rcs_variables(self):
        if self.twilio_rcs_template_id:
            self.body = self.twilio_rcs_template_id._rcs_preview(self.twilio_rcs_variables)['primary']

    @api.model
    def _list_all_numbers(self):
        numbers = composer_numbers(self, super(), 'twilio', 'connect.twilio.number')
        if not numbers or self.env['connect.settings']._get_message_provider() != 'twilio':
            return numbers
        selected = region(self.env)
        if selected == 'ie1':
            return [pair for pair in numbers if not pair[0].startswith('+1')]
        return numbers if selected == 'us1' else []

    def _has_twilio_draft(self):
        self.ensure_one()
        return bool(
            self.twilio_sms_expected or self.twilio_rcs_expected or self.twilio_upload_ids
            or self.twilio_send_at or self.twilio_feedback or self.twilio_shorten_urls
            or self.twilio_use_rcs or self.twilio_rcs_template_id or self.twilio_rcs_variables
            or self.twilio_rcs_content or self.twilio_rcs_backup or self.twilio_delivery_options
            or self.twilio_hide_text or self.twilio_mask_recipient or self.twilio_as_mms
            or self.twilio_smart_encoding or self.twilio_validity_period)

    def _check_twilio_draft(self, provider=None):
        if provider == 'twilio' or not self._has_twilio_draft():
            return
        if provider is None:
            provider = self.env['connect.settings']._get_message_provider()
        if provider != 'twilio':
            raise ValidationError('Reopen the composer before changing messaging providers.')

    def action_send_sms(self):
        # A co-installed provider may handle _action_send_sms without
        # delegating. Check bound drafts before the private dispatch.
        self._check_twilio_draft()
        return super().action_send_sms()

    def _action_send_sms(self):
        provider = self.env['connect.settings']._get_message_provider()
        if provider != 'twilio':
            self._check_twilio_draft(provider)
            return super()._action_send_sms()
        if not self.twilio_use_rcs and self.twilio_sms_expected != self._sms_route_revision():
            raise ValidationError('The SMS route changed. Reopen the composer and check the sender.')
        self.env['connect.message']._check_composer_provider(self, 'twilio')
        if self.composition_mode == 'numbers':
            # The web phone edits numbers, not the document recipient widget.
            number = self.sanitized_numbers
            if number and ',' in number:
                raise ValidationError('Choose one recipient for a Twilio message.')
        elif self.comment_single_recipient:
            number = self._twilio_recipient()
        else:
            raise ValidationError('Choose one recipient for a Twilio message.')
        if not number:
            raise UserError('Enter a valid recipient number before sending.')
        options = {}
        if self.twilio_delivery_options:
            if (self.twilio_use_rcs or self.twilio_upload_ids or self.composition_mode == 'mass'
                    or self.twilio_sms_region != 'us1'):
                raise ValidationError('Use delivery options only for a US1 text message to one recipient.')
            options.update(twilio_validity_period=self.twilio_validity_period,
                           twilio_smart_encoding=self.twilio_smart_encoding, twilio_as_mms=self.twilio_as_mms,
                           twilio_discard_body=self.twilio_hide_text, twilio_obfuscate_phone=self.twilio_mask_recipient)
        elif (self.twilio_validity_period or self.twilio_smart_encoding or self.twilio_as_mms
              or self.twilio_hide_text or self.twilio_mask_recipient):
            raise ValidationError('Review the SMS delivery options before sending.')
        template = self.twilio_rcs_template_id
        if self.twilio_use_rcs:
            if not self.twilio_rcs_expected:
                raise ValidationError('Check the company RCS settings and reopen the composer.')
            options.update(twilio_rcs=True, twilio_rcs_expected=self.twilio_rcs_expected)
            if template:
                if not template.sid or not self.twilio_rcs_content:
                    raise ValidationError('Select the RCS template again to review the latest version.')
                options.update(content_sid=template.sid, content_variables=self.twilio_rcs_variables,
                               twilio_rcs_content=self.twilio_rcs_content)
            elif self.twilio_rcs_content or self.twilio_rcs_variables:
                raise ValidationError('Review the RCS template selection before sending.')
        elif template or self.twilio_rcs_content or self.twilio_rcs_variables:
            raise ValidationError('Clear the RCS template before sending an SMS.')
        if self.twilio_upload_ids:
            options['twilio_composer_id'] = self.id
        if self.twilio_send_at:
            options['twilio_send_at'] = self.twilio_send_at
        if self.twilio_shorten_urls:
            options['twilio_shorten_urls'] = True
        if self.twilio_feedback:
            options['twilio_feedback'] = True
        self.env['connect.message'].send(
            number, self.body, self.res_id, self.res_model, self.outgoing_callerid, **options)
