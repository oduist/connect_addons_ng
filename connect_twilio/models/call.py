# -*- coding: utf-8 -*-
import re

from markupsafe import escape

from odoo import api, models

from twilio.twiml.voice_response import VoiceResponse

from odoo.addons.connect.models.settings import debug

IGNORE_ERROR_CODES = ['32009']


class Call(models.Model):
    _inherit = 'connect.call'

    @api.model
    def on_call_action(self, params):
        debug(self, 'Received Twilio call action')
        response = VoiceResponse()
        response.hangup()
        return response.to_xml()

    @api.model
    def on_call_status(self, params):
        """Twilio webhook adapter: map params, delegate to core, handle Twilio-specific logic."""
        channel = self.env['connect.channel'].on_call_status(params)
        self = self.sudo()
        if not channel:
            return False
        # A child callback can precede its parent. Do not register a
        # second call or post a premature CRM note for this leg.
        if channel.parent_sid and not channel.parent_channel and not channel.call:
            return False

        # Extract Twilio-specific error data
        error_data = None
        if (params.get('ErrorCode')
                and params.get('ErrorCode') not in IGNORE_ERROR_CODES):
            error_data = {
                'error_code': params.get('ErrorCode'),
                'error_message': params.get('ErrorMessage'),
            }

        # Core call processing
        call_id = self.process_call_event(channel, error_data)
        if channel.call and not channel.parent_sid:
            channel._twilio_link_waiting_children()

        # Twilio-specific: Desktop notification for incoming SIP calls
        if (channel.call
                and channel.call.direction == 'incoming'
                and params.get('CallStatus') == 'initiated'
                and (params.get('To') or '').startswith('sip:')):
            channel.connect_notify()

        # Twilio-specific: Error notification to caller
        if error_data and channel.call:
            user = channel.caller_user or channel.call.caller_user
            if channel.call.direction == 'outgoing' and user:
                # The notification renders its message as trusted HTML.
                message_text = str(escape(params.get('ErrorMessage') or ''))
                if 'No International Permission' in message_text:
                    message_text = re.sub(
                        r'(https?://\S+)',
                        r'<strong><a target="_blank" href="\1">'
                        r'your Twilio Console</a></strong>',
                        message_text,
                    )
                self.env['connect.settings'].connect_notify(
                    notify_uid=user.id,
                    title="Call Error",
                    message=message_text,
                    warning=True,
                )

        return call_id

    @api.model
    def on_vm_recording_status(self, params):
        return self.env['connect.recording']._twilio_completion(params, voicemail=True)
