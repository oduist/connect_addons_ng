# -*- coding: utf-8 -*-
from odoo.addons.connect.compat import has_access
from odoo import api, models, fields
from odoo.exceptions import UserError

from odoo.addons.connect.models.message import composer_numbers, composer_recipient


class SendSMS(models.TransientModel):
    _inherit = 'sms.composer'

    outgoing_callerid = fields.Selection(selection='_list_all_numbers')
    eightx8_can_send_sms = fields.Boolean(compute='_compute_eightx8_can_send_sms')

    # Odoo 18 needs a form dependency on the initial onchange.
    @api.depends('composition_mode', 'res_model')
    @api.depends_context('uid', 'company')
    def _compute_eightx8_can_send_sms(self):
        try:
            selected = self.env['connect.settings']._get_message_provider()
        except UserError:
            selected = False
        self.eightx8_can_send_sms = selected == '8x8'

    @api.model
    def _list_all_numbers(self):
        options = composer_numbers(self, super(), '8x8', 'connect.8x8.number')
        settings = self.env['connect.settings']
        try:
            provider = settings._get_message_provider()
        except UserError:
            return []
        if provider != '8x8' or not has_access(self.env['connect.8x8.number'], 'read'):
            return options
        sender = settings.sudo().get_param('eightx8_sms_sender')
        if sender and sender not in dict(options):
            options.insert(0, (sender, sender))
        return options

    def _action_send_sms(self):
        if self.env['connect.settings']._get_message_provider() != '8x8':
            return super()._action_send_sms()
        self.env['connect.message']._check_composer_provider(self, '8x8')
        if self.composition_mode == 'numbers':
            # The web phone edits numbers, not the document recipient.
            number = self.sanitized_numbers
        elif self.composition_mode == 'comment':
            number = composer_recipient(self)
        else:
            number = None
        if self.composition_mode == 'mass' or ',' in (number or ''):
            raise UserError('Choose one recipient for an 8x8 message.')
        if not number:
            raise UserError('Enter a valid recipient number before sending.')
        self.env['connect.message'].send(
            number, self.body, self.res_id, self.res_model, self.outgoing_callerid)
