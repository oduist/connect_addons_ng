# -*- coding: utf-8 -*-
import re
from odoo import api, models, fields, release
from odoo.exceptions import UserError


class SendSMS(models.TransientModel):
    _inherit = 'sms.composer'

    outgoing_callerid = fields.Selection(selection='_list_all_numbers')

    telnyx_pool_available = fields.Boolean(compute='_compute_telnyx_pool')
    telnyx_pool = fields.Boolean('Use sticky sender pool')

    @api.depends_context('uid', 'company')
    def _compute_telnyx_pool(self):
        try:
            telnyx = self.env['connect.settings']._get_message_provider() == 'telnyx'
        except UserError:
            telnyx = False
        profile = self.env['connect.telnyx.sms.profile']._current() if telnyx else False
        self.telnyx_pool_available = bool(profile and profile.offer_pool and profile._pool_ready())

    @api.model
    def _list_all_numbers(self):
        self._cr.execute(
            "SELECT phone_number, COALESCE(phone_number, phone_number) "
            "FROM connect_telnyx_number ORDER BY 2"
        )
        return self._cr.fetchall()

    def _action_send_sms(self):
        if self.env['connect.settings']._get_message_provider() != 'telnyx':
            return super()._action_send_sms()
        number = self.recipient_single_number or self.recipient_single_number_itf
        if release.version_info[0] < 17:
            number = re.sub(r"[^\d+]+", "", number)
        else:
            number = self._phone_format(number=number)
        self.env['connect.message'].send(
            number, self.body, self.res_id, self.res_model,
            None if self.telnyx_pool else self.outgoing_callerid, telnyx_pool=self.telnyx_pool)
