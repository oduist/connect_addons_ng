# -*- coding: utf-8 -*-
from odoo import api, models, fields
from odoo.exceptions import UserError

from odoo.addons.connect.models.message import composer_numbers, composer_recipient


class SendSMS(models.TransientModel):
    _inherit = 'sms.composer'

    outgoing_callerid = fields.Selection(selection='_list_all_numbers')
    voicetel_can_send_sms = fields.Boolean(compute='_compute_voicetel_can_send_sms')

    @api.depends_context('uid', 'company')
    def _compute_voicetel_can_send_sms(self):
        try:
            selected = self.env['connect.settings']._get_message_provider()
        except UserError:
            selected = False
        self.voicetel_can_send_sms = selected == 'voicetel'

    @api.model
    def _list_all_numbers(self):
        # The core helper lists this module's numbers only for a user whose
        # messaging provider is VoiceTel and otherwise defers to the provider
        # modules loaded before, so co-installed providers do not overwrite
        # each other's sender list.
        return composer_numbers(self, super(), 'voicetel', 'connect.voicetel.number')

    def _action_send_sms(self):
        if self.env['connect.settings']._get_message_provider() != 'voicetel':
            return super()._action_send_sms()
        self.env['connect.message']._check_composer_provider(self, 'voicetel')
        number = composer_recipient(self)
        if not number:
            raise UserError('Enter a valid recipient number before sending.')
        self.env['connect.message'].send(
            number, self.body, self.res_id, self.res_model, self.outgoing_callerid)
