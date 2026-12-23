# -*- coding: utf-8 -*-
from odoo import api, models, fields
from odoo.exceptions import UserError, ValidationError

from odoo.addons.connect.models.message import composer_numbers, composer_recipient


class SendSMS(models.TransientModel):
    _inherit = 'sms.composer'

    outgoing_callerid = fields.Selection(selection='_list_all_numbers')
    infobip_can_send_sms = fields.Boolean(compute='_compute_infobip_can_send_sms')

    # Odoo 18 needs a form dependency on the initial onchange.
    @api.depends('composition_mode', 'res_model')
    @api.depends_context('uid', 'company')
    def _compute_infobip_can_send_sms(self):
        try:
            selected = self.env['connect.settings']._get_message_provider()
        except UserError:
            selected = False
        self.infobip_can_send_sms = selected == 'infobip'

    @api.model
    def _list_all_numbers(self):
        return composer_numbers(self, super(), 'infobip', 'connect.infobip.number')

    def _action_send_sms(self):
        self.ensure_one()
        if (self.composition_mode != 'comment'
                or not (self.recipient_single_number_itf or self.recipient_single_number)
                or not (self.env.su or self.env.user.has_group('connect.group_user'))
                or not self.env.user.connect_user
                or self.env['connect.settings']._get_message_provider() != 'infobip'):
            return super()._action_send_sms()
        self.env['connect.message']._check_composer_provider(self, 'infobip')
        number = composer_recipient(self)
        if not number:
            raise ValidationError('Enter a valid recipient number including its country code.')
        return self.env['connect.message'].send(
            number, self.body, self.res_id, self.res_model, self.outgoing_callerid)
