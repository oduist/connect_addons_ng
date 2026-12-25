# -*- coding: utf-8 -*-
from odoo import api, fields, models
from odoo.exceptions import UserError


class MailMessage(models.Model):
    _inherit = 'mail.message'

    # 'WhatsApp' is added by the connect core; RCS is Telnyx-specific.
    message_type = fields.Selection(
        selection_add=[('RCS', 'RCS')],
        ondelete={'RCS': lambda recs: recs.write({'message_type': 'comment'})},
    )

    def _message_format_extras(self, format_reply):
        values = super()._message_format_extras(format_reply)
        if self.env.user._is_internal():
            # The mail formatter already reads each visible post in sudo.
            # Expose only reply availability, never receipt IDs or numbers.
            values['telnyx_can_reply'] = bool(
                self.message_type in ('sms', 'WhatsApp', 'RCS')
                and self.connect_message.direction == 'incoming')
        return values

    @api.model
    def _telnyx_reply_sender_id(self, channel):
        """None keeps ordinary defaults. False requires a new choice for a lost route."""
        mail_id = self.env.context.get('telnyx_reply_mail_id')
        if type(mail_id) is not int or mail_id <= 0:
            return None
        message = self.browse(mail_id).exists().connect_message
        if (not message or message.message_type != channel or message.direction != 'incoming'
                or message.from_number != self.env.context.get('default_phone')
                or not message.sudo().telnyx_received_id):
            return None
        if channel == 'WhatsApp':
            sender = self.env['connect.telnyx.whatsapp_sender'].search([
                ('number', '=', message.to_number), ('no_sync', '=', False)], limit=1)
        else:
            sender = self.env['connect.telnyx.rcs_agent'].search([
                ('agent_id', '=', message.to_number), ('enabled', '=', True)], limit=1)
        if not sender:
            return False
        try:
            if channel == 'WhatsApp':
                self.env['connect.telnyx.ai.messaging']._check_manual_sender('whatsapp', sender)
            else:
                sender._checked_route(message.from_number)
        except UserError:
            return False
        return sender.id


class MailNotification(models.Model):
    _inherit = 'mail.notification'

    notification_type = fields.Selection(selection_add=[
        ('RCS', 'RCS')
    ], ondelete={'RCS': 'cascade'})
