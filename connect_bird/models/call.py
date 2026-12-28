# -*- coding: utf-8 -*-
import logging

from odoo import fields, models, api

from odoo.addons.connect.models.call import CALL_END_STATUSES

logger = logging.getLogger(__name__)

# Give up fetching recordings for a call after this many cron passes.
BIRD_RECORDING_MAX_ATTEMPTS = 10


class Call(models.Model):
    _inherit = 'connect.call'

    bird_call_id = fields.Char('Bird Call ID', index=True, readonly=True)
    bird_recording_pending = fields.Boolean(default=False, copy=False)
    bird_recording_attempts = fields.Integer(default=0, copy=False)

    @api.model
    def _on_bird_call_event(self, data, event_type):
        """Entry point of the voice events: channel upsert, then the
        shared call pipeline, then Bird-specific bookkeeping.
        """
        self = self.sudo()
        sid = data.get('call_id') or data.get('id')
        if not sid:
            logger.warning('Ignoring Bird voice event without a call identifier.')
            return False
        Channel = self.env['connect.channel']
        existing = Channel.search([('sid', '=', sid)], limit=1, order='id asc')
        if existing.call and existing.status in CALL_END_STATUSES:
            # Late updates must not reopen calls or repeat chatter and notifications.
            return existing.call.id
        params = Channel._map_bird_params(data, event_type, existing)
        channel = Channel.process_channel_event(params)
        channel._link_bird_session(data.get('session_id'))
        error_data = None
        if channel.status == 'failed':
            error = data.get('error') or {}
            if not isinstance(error, dict):
                error = {'message': str(error)}
            error_data = {
                'error_code': str(error.get('code')
                                  or data.get('sip_response_code') or ''),
                'error_message': (error.get('description')
                                  or error.get('message')
                                  or data.get('status') or 'failed'),
            }
        call_id = self.process_call_event(channel, error_data)
        call = channel.call
        if call and not call.bird_call_id:
            # The session identifies the call towards the recordings
            # endpoint and links its other legs.
            call.bird_call_id = (data.get('session_id')
                                 or channel.parent_channel.sid or channel.sid)
        if (call and channel.status in CALL_END_STATUSES
                and not call.bird_recording_pending
                and all(leg.status in CALL_END_STATUSES for leg in call.channels)):
            # Recordings lag call completion: flag the call for the fetch
            # cron instead of querying inline. Calls without recordings
            # simply exhaust their attempts.
            call.write({
                'bird_recording_pending': True,
                'bird_recording_attempts': 0,
            })
        return call_id
