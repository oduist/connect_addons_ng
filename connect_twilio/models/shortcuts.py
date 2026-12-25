"""Twilio-specific actions on Odoo's shared contact fields."""

from odoo.addons.connect import compat
from odoo import api, models
from odoo.exceptions import AccessError, UserError, ValidationError

from .twilio_api import region
from .whatsapp import is_phone


class IrHttp(models.AbstractModel):
    _inherit = 'ir.http'

    def session_info(self):
        info = super().session_info()
        if self.env.user._is_internal():
            info['connect_twilio_shortcuts'] = self.env['connect.settings']._twilio_shortcuts()
        return info


class TwilioShortcuts(models.Model):
    _inherit = 'connect.settings'

    @api.model
    def _twilio_shortcuts(self):
        flags = {'rich_messages': False, 'whatsapp_call': False, 'sms': False, 'sms_reply': False}
        if not (self.env.user.has_group('connect.group_user') or self.env.user.has_group('connect.group_admin')):
            return flags
        selected = region(self.env)
        try:
            provider = self._get_message_provider()
        except UserError:
            provider = False
        # The standard SMS composer also handles other installed providers.
        flags['sms'] = bool(provider and (provider != 'twilio' or selected != 'au1'))
        flags['sms_reply'] = provider == 'twilio' and selected != 'au1'
        if selected == 'us1':
            flags['rich_messages'] = provider == 'twilio'
            try:
                flags['whatsapp_call'] = self._get_originate_provider() == 'twilio'
            except UserError:
                pass
        return flags

    @api.model
    def originate_twilio_whatsapp(self, number, res_model=None, res_id=None):
        """Recheck a stale contact tab before the generic provider dispatcher."""
        if not self._twilio_shortcuts()['whatsapp_call']:
            raise ValidationError('Select Twilio in US1 for WhatsApp calling and reload the page.')
        if res_model or res_id:
            if (not isinstance(res_model, str) or res_model not in self.env or type(res_id) is not int
                    or res_id <= 0):
                raise ValidationError('Open a saved document to call via WhatsApp.')
            document = self.env[res_model].browse(res_id).exists()
            if not document:
                raise AccessError('The linked document is unavailable.')
            compat.check_access(document, 'read')
        return self.originate_call(number, res_model=res_model, res_id=res_id, whatsapp_call=True)


class TwilioSmsReply(models.Model):
    _inherit = 'mail.message'

    @api.model
    def get_message_numbers(self, message_id):
        """Keep SMS replies on the customer side of the original conversation."""
        mail = self.browse(message_id).exists()
        if not mail:
            return False
        mail.ensure_one()
        compat.check_access(mail, 'read')
        msg = mail.connect_message
        if not msg or not msg.account_sid:
            return super().get_message_numbers(message_id)
        settings = self.env['connect.settings']
        if (msg.message_type not in ('sms', 'mms') or msg.twilio_unmatched or msg.twilio_deleted
                or msg.res_model != mail.model or msg.res_id != mail.res_id or not msg._twilio_can_read_files()
                or msg.account_sid != settings.get_param('account_sid') or not msg._twilio_same_region()
                or settings._get_message_provider() != 'twilio'):
            raise ValidationError('Check the original SMS document, account, provider and region before replying.')
        incoming = msg.direction == 'incoming'
        customer = msg.from_number if incoming else msg.to_number
        sender = msg.to_number if incoming else msg.from_number
        if not is_phone(customer):
            raise ValidationError('Choose a customer with a phone number for the reply.')
        panel = settings.sudo()
        service = panel._delivery_service(False)
        if service and panel.get_param('twilio_sms_policy') != 'caller':
            sender = False
        elif not is_phone(sender):
            raise ValidationError('Choose a current sender in a new message.')
        # The base method's field names reflect the incoming-message perspective.
        return {'from_number': customer, 'to_number': sender}
