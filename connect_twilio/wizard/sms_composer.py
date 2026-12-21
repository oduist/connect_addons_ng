# -*- coding: utf-8 -*-
from odoo import api, models, fields
from odoo.exceptions import UserError

from odoo.addons.connect.models.message import composer_numbers, composer_recipient


class SendSMS(models.TransientModel):
    _inherit = 'sms.composer'

    outgoing_callerid = fields.Selection(selection='_list_all_numbers')
    twilio_can_send_sms = fields.Boolean(compute='_compute_twilio_can_send_sms')

    @api.depends_context('uid', 'company')
    def _compute_twilio_can_send_sms(self):
        try:
            selected = self.env['connect.settings']._get_message_provider()
        except UserError:
            selected = False
        self.twilio_can_send_sms = selected == 'twilio'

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
        self.env['connect.message'].send(
            number, self.body, self.res_id, self.res_model, self.outgoing_callerid)
