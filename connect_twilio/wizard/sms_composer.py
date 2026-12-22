# -*- coding: utf-8 -*-
from odoo import api, models, fields
from odoo.exceptions import UserError

from odoo.addons.connect.models.message import composer_numbers, composer_recipient


class SendSMS(models.TransientModel):
    _inherit = 'sms.composer'

    outgoing_callerid = fields.Selection(selection='_list_all_numbers')
    twilio_upload_ids = fields.Many2many('ir.attachment', 'connect_twilio_sms_file_rel', 'composer', 'attachment',
                                         string='MMS files', copy=False)
    twilio_can_upload = fields.Boolean(compute='_compute_twilio_options')
    twilio_service_label = fields.Char('Messaging Service', compute='_compute_twilio_options')
    twilio_auto_sender = fields.Boolean(compute='_compute_twilio_options')
    twilio_can_shorten = fields.Boolean(compute='_compute_twilio_options')
    twilio_shorten_urls = fields.Boolean(
        'Shorten links', copy=False,
        help='Use only with permission to track visits. Clicks appear here if reports are routed to Connect.')
    twilio_can_schedule = fields.Boolean(compute='_compute_twilio_options')
    twilio_send_at = fields.Datetime('Send at', copy=False)
    twilio_feedback = fields.Boolean('Track customer action', copy=False,
        help='Use for an SMS with a measurable action. Confirm it on the receipt after the customer acts.')
    twilio_can_send_sms = fields.Boolean(compute='_compute_twilio_can_send_sms')

    @api.depends_context('uid', 'company')
    def _compute_twilio_can_send_sms(self):
        try:
            selected = self.env['connect.settings']._get_message_provider()
        except UserError:
            selected = False
        self.twilio_can_send_sms = selected == 'twilio'

    @api.depends_context('uid', 'company')
    def _compute_twilio_options(self):
        settings = self.env['connect.settings'].sudo()
        service = settings._delivery_service(False) if self.env.user.has_group('connect.group_user') else False
        self.twilio_service_label = service.friendly_name if service else False
        self.twilio_auto_sender = bool(service and settings.get_param('twilio_sms_policy') != 'caller')
        self.twilio_can_upload = settings.get_param('twilio_allow_uploads')
        self.twilio_can_shorten = bool(service and service.link_enabled and service._shortening_ready())
        self.twilio_can_schedule = bool(service or settings.get_param('twilio_message_service_sid'))

    @api.model
    def _list_all_numbers(self):
        return composer_numbers(self, super(), 'twilio', 'connect.twilio.number')

    def _action_send_sms(self):
        if self.env['connect.settings']._get_message_provider() != 'twilio':
            return super()._action_send_sms()
        self.env['connect.message']._check_composer_provider(self, 'twilio')
        number = composer_recipient(self)
        if not number:
            raise UserError('Enter a valid recipient number before sending.')
        options = {}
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
