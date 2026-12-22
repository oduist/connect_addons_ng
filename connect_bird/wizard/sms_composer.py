# -*- coding: utf-8 -*-
from odoo import api, models, fields
from odoo.exceptions import ValidationError


class SendSMS(models.TransientModel):
    _inherit = 'sms.composer'

    outgoing_callerid = fields.Selection(selection='_list_all_numbers')

    @api.model
    def _list_all_numbers(self):
        # Chain other messaging providers' sender numbers (e.g. Twilio)
        # when co-installed: both modules define this selection method and
        # the MRO-resolved one must expose the union.
        parent = super()
        numbers = (parent._list_all_numbers()
                   if hasattr(parent, '_list_all_numbers') else [])
        if not self.env.su and not self.env.user.has_group('connect.group_user'):
            return numbers
        bird_numbers = self.env['connect.bird.number'].search([])
        existing = {n[0] for n in numbers}
        numbers += [
            (n.number, n.number) for n in bird_numbers
            if n.number and n.number not in existing
            and n.has_capability('sms')]
        return numbers

    def _action_send_sms(self):
        self.ensure_one()
        if (self.composition_mode != 'comment'
                or not (self.recipient_single_number_itf or self.recipient_single_number)
                or not (self.env.su or self.env.user.has_group('connect.group_user'))
                or self.env['connect.settings']._get_message_provider() != 'bird'):
            return super()._action_send_sms()
        number = self._phone_format(
            number=self.recipient_single_number_itf or self.recipient_single_number)
        if not number:
            raise ValidationError('Enter a valid recipient number including its country code.')
        return self.env['connect.message'].send(
            number, self.body, self.res_id, self.res_model, self.outgoing_callerid)
