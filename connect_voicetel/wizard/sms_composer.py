# -*- coding: utf-8 -*-
import re
from odoo import api, models, fields, release


class SendSMS(models.TransientModel):
    _inherit = 'sms.composer'

    outgoing_callerid = fields.Selection(selection='_list_all_numbers')

    @api.model
    def _list_all_numbers(self):
        # Every messaging provider defines this selection method on the same
        # composer; chain to the ones loaded before so a co-installed
        # provider's sender numbers stay selectable instead of being
        # replaced by VoiceTel's (the connect_bird precedent).
        parent = super()
        numbers = list(
            parent._list_all_numbers()
            if hasattr(parent, '_list_all_numbers') else [])
        existing = {number[0] for number in numbers}
        self._cr.execute(
            "SELECT phone_number, phone_number "
            "FROM connect_voicetel_number "
            "WHERE phone_number IS NOT NULL ORDER BY 2"
        )
        numbers += [
            tuple(row) for row in self._cr.fetchall()
            if row[0] not in existing]
        return numbers

    def _action_send_sms(self):
        number = self.recipient_single_number or self.recipient_single_number_itf
        if release.version_info[0] < 17:
            number = re.sub(r"[^\d+]+", "", number)
        else:
            number = self._phone_format(number=number)
        self.env['connect.message'].send(
            number, self.body, self.res_id, self.res_model, self.outgoing_callerid)
