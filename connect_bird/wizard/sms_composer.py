# -*- coding: utf-8 -*-
from odoo import api, models, fields
from odoo.exceptions import UserError, ValidationError

from odoo.addons.connect.models.message import composer_recipient


class SendSMS(models.TransientModel):
    _inherit = 'sms.composer'

    outgoing_callerid = fields.Selection(selection='_list_all_numbers')
    bird_can_send_sms = fields.Boolean(compute='_compute_bird_can_send_sms')

    # Odoo 18 needs a form dependency on the initial onchange.
    @api.depends('composition_mode', 'res_model')
    @api.depends_context('uid', 'company')
    def _compute_bird_can_send_sms(self):
        try:
            selected = self.env['connect.settings']._get_message_provider()
        except UserError:
            selected = False
        self.bird_can_send_sms = selected == 'bird'

    @api.model
    def _list_all_numbers(self):
        try:
            provider = self.env['connect.settings']._get_message_provider()
        except UserError:
            return []
        if provider != 'bird':
            parent = getattr(super(), '_list_all_numbers', None)
            return parent() if parent else []
        if not self.env.su and not self.env.user.has_group('connect.group_user'):
            return []
        numbers = self.env['connect.bird.number'].search(
            [('status', '!=', 'removed')])
        return [(number, number) for number in dict.fromkeys(
            row.number for row in numbers if row.number and row.has_capability('sms'))]

    def _action_send_sms(self):
        self.ensure_one()
        if (self.composition_mode != 'comment'
                or not (self.recipient_single_number_itf or self.recipient_single_number)
                or not (self.env.su or self.env.user.has_group('connect.group_user'))
                or self.env['connect.settings']._get_message_provider() != 'bird'):
            return super()._action_send_sms()
        self.env['connect.message']._check_composer_provider(self, 'bird')
        number = composer_recipient(self)
        if not number:
            raise ValidationError('Enter a valid recipient number including its country code.')
        return self.env['connect.message'].send(
            number, self.body, self.res_id, self.res_model, self.outgoing_callerid)
