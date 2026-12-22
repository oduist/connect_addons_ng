# -*- coding: utf-8 -*-
from odoo import api, models, fields
from odoo.exceptions import ValidationError


class SendSMS(models.TransientModel):
    _inherit = 'sms.composer'

    outgoing_callerid = fields.Selection(selection='_list_all_numbers')

    @api.model
    def _list_all_numbers(self):
        parent = super()
        choices = (parent._list_all_numbers()
                   if hasattr(parent, '_list_all_numbers') else [])
        if not self.env.su and not self.env.user.has_group('connect.group_user'):
            return choices
        existing = {key for key, label in choices}
        return choices + [
            (number, number)
            for number in self.env['connect.infobip.number'].search([]).mapped('phone_number')
            if number and number not in existing
        ]

    def _action_send_sms(self):
        self.ensure_one()
        if (self.composition_mode != 'comment'
                or not (self.recipient_single_number_itf or self.recipient_single_number)
                or not (self.env.su or self.env.user.has_group('connect.group_user'))
                or not self.env.user.connect_user
                or self.env['connect.settings']._get_message_provider() != 'infobip'):
            return super()._action_send_sms()
        number = self._phone_format(
            number=self.recipient_single_number_itf or self.recipient_single_number)
        if not number:
            raise ValidationError('Enter a valid recipient number including its country code.')
        return self.env['connect.message'].send(
            number, self.body, self.res_id, self.res_model, self.outgoing_callerid)
