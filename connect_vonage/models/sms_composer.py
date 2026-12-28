from odoo import models
from odoo.exceptions import ValidationError

from odoo.addons.connect import compat
from odoo.addons.connect.models.message import composer_recipient


class SmsComposer(models.TransientModel):
    _inherit = 'sms.composer'

    def _action_send_sms(self):
        self.ensure_one()
        user = self.env.user.connect_user
        number = self.recipient_single_number_itf or self.recipient_single_number
        if user and number and self.env['connect.settings']._get_message_provider() == 'vonage':
            # Vonage alone has no sender selector. Other adapters can add
            # one along with draft options that must survive a provider switch.
            if 'outgoing_callerid' in self._fields:
                self.env['connect.message']._check_composer_provider(self, 'vonage')
            formatted = composer_recipient(self)
            if not formatted:
                raise ValidationError('Enter a valid recipient phone number including its country code.')
            # A reply to a message of another provider proposes a number that
            # Vonage cannot send from.
            sender = self.env.context.get('default_vonage_callerid')
            if sender and not any(
                compat.search_count(self.env[model].sudo(), [(field, '=', sender)], limit=1)
                for model, field in (
                    ('connect.vonage.number', 'phone_number'),
                    ('connect.vonage.outgoing_callerid', 'number'))
            ):
                sender = None
            return self.env['connect.message'].send(
                formatted, self.body,
                res_id=self.res_id, res_model=self.res_model,
                outgoing_callerid=sender)
        return super()._action_send_sms()
