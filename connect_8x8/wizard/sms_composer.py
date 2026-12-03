# -*- coding: utf-8 -*-
import re
from odoo import api, models, fields, release


class SendSMS(models.TransientModel):
    _inherit = 'sms.composer'

    outgoing_callerid = fields.Selection(selection='_list_all_numbers')

    @api.model
    def _list_all_numbers(self):
        # Our 8x8 numbers plus the alphanumeric default sender, if any.
        self._cr.execute(
            "SELECT phone_number, COALESCE(phone_number, phone_number) "
            "FROM connect_8x8_number ORDER BY 2"
        )
        options = self._cr.fetchall()
        sender = self.env['connect.settings'].sudo().get_param('eightx8_sms_sender')
        if sender and sender not in [o[0] for o in options]:
            options.insert(0, (sender, sender))
        return options

    def _action_send_sms(self):
        number = self.recipient_single_number or self.recipient_single_number_itf
        if release.version_info[0] < 17:
            number = re.sub(r"[^\d+]+", "", number)
        else:
            number = self._phone_format(number=number)
        self.env['connect.message'].send(
            number, self.body, self.res_id, self.res_model, self.outgoing_callerid)
