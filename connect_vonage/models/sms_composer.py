from odoo import models
from odoo.exceptions import ValidationError


class SmsComposer(models.TransientModel):
    _inherit = 'sms.composer'

    def _action_send_sms(self):
        self.ensure_one()
        user = self.env.user.connect_user
        number = self.recipient_single_number_itf or self.recipient_single_number
        if user and number and self.env['connect.settings']._get_message_provider() == 'vonage':
            formatted = self._phone_format(number=number)
            if not formatted:
                raise ValidationError('Enter a valid recipient phone number including its country code.')
            return self.env['connect.message'].send(
                formatted, self.body,
                res_id=self.res_id, res_model=self.res_model,
                outgoing_callerid=self.env.context.get('default_vonage_callerid'))
        return super()._action_send_sms()
