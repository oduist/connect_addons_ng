# -*- coding: utf-8 -*-
import json
import logging
from datetime import timedelta

from odoo import fields, models, api

from .settings import system_only
from .voiceml_response import VoiceResponse

from odoo.addons.connect.models.settings import debug
from odoo.addons.connect.models.call import CALL_END_STATUSES

logger = logging.getLogger(__name__)

IGNORE_ERROR_CODES = ['32009']


class Call(models.Model):
    _inherit = 'connect.call'

    @api.model
    def on_voicetel_call_action(self, params):
        debug(self, 'On call action: %s' % params)
        response = VoiceResponse()
        response.hangup()
        return response.to_xml()

    voicetel_call_sid = fields.Char(
        string='VoiceML Call SID', readonly=True,
        help='VoiceML CallSid for fetching price information'
    )
    voicetel_price = fields.Float(
        string='Call Price', readonly=True, digits=(10, 3)
    )
    voicetel_price_unit = fields.Char(
        string='Price Unit', readonly=True,
        help='The currency unit for call price (e.g., USD)'
    )
    voicetel_is_price_fetched = fields.Boolean(
        string='Price Fetched', default=False, readonly=True,
        help='Indicates if the call price has been fetched from the VoiceML API'
    )

    @system_only
    @api.model
    def on_voicetel_call_status(self, params):
        """VoiceML webhook adapter: map params, delegate to core."""
        self = self.sudo()
        channel = self.env['connect.channel'].on_voicetel_call_status(params)
        if not channel:
            logger.error('No channel returned from on_voicetel_call_status!')
            return False

        error_data = None
        # The fallback voice URL fetch carries ErrorCode 11200/12100 with
        # ErrorUrl naming the failed primary fetch: a routing detail, not a
        # call failure.
        if params.get('ErrorUrl'):
            pass
        elif (params.get('ErrorCode')
                and params.get('ErrorCode') not in IGNORE_ERROR_CODES):
            error_data = {
                'error_code': params.get('ErrorCode'),
                'error_message': params.get('ErrorMessage'),
            }

        call_id = self.process_call_event(channel, error_data)

        # Desktop notification for incoming calls to a SIP device.
        if (channel.call
                and channel.call.direction == 'incoming'
                and params.get('CallStatus') == 'initiated'
                and str(params.get('To') or '').startswith('sip:')):
            channel.voicetel_notify()

        if params.get('CallStatus') in CALL_END_STATUSES:
            if self.env['connect.settings'].sudo().get_param(
                'voicetel_fetch_call_prices'
            ):
                self.voicetel_save_call_price(channel.call, params)

        if error_data and channel.call:
            user = channel.caller_user or channel.call.caller_user
            if channel.call.direction == 'outgoing' and user:
                self.env['connect.settings'].connect_notify(
                    notify_uid=user.id,
                    title="Call Error",
                    message=params.get('ErrorMessage')
                    or 'VoiceTel error {}'.format(params.get('ErrorCode')),
                    warning=True,
                )

        return call_id

    @system_only
    @api.model
    def on_voicetel_vm_recording_status(self, params):
        debug(
            self.sudo(),
            'On voicemail recording status: %s' % json.dumps(params, indent=2),
        )
        if params.get('RecordingStatus') not in (None, 'completed'):
            # in-progress / absent carry no audio to store.
            return True
        channel = self.sudo().env['connect.channel'].search(
            [('sid', '=', params['CallSid'])]
        )
        if channel and channel.call:
            channel.call.write(
                {
                    'voicemail_url': self.env['connect.recording']._voicetel_media_url(
                        params.get('RecordingUrl')),
                    'voicemail_duration': int(
                        params.get('RecordingDuration') or 0
                    ),
                }
            )
        return True

    def voicetel_save_call_price(self, call, params):
        """Mark the call for price fetching (processed by the cron job)."""
        try:
            call_sid = params.get('CallSid')
            if not call_sid:
                return
            call.write(
                {
                    'voicetel_call_sid': call_sid,
                    'voicetel_is_price_fetched': False,
                }
            )
        except Exception as e:
            logger.error('Error in voicetel_save_call_price: %s', e)

    def _voicetel_fetch_call_price(self, call, call_sid):
        """Fetch the call price from the VoiceML REST API."""
        try:
            client = self.env['connect.settings'].get_voicetel_client()
            remote_call = client.calls.get(call_sid)
            if remote_call.price is not None and remote_call.price != '':
                try:
                    price_value = round(abs(float(remote_call.price)), 3)
                    price_unit = remote_call.price_unit or 'USD'
                    call.write(
                        {
                            'voicetel_price': price_value,
                            'voicetel_price_unit': price_unit,
                        }
                    )
                    return True
                except ValueError as e:
                    logger.error(
                        'Error converting call price %s to float: %s',
                        remote_call.price, e,
                    )
            else:
                debug(
                    self,
                    'Call price not yet available for {}'.format(call_sid),
                )
        except Exception as e:
            logger.error(
                'Error fetching call price from API for %s: %s', call_sid, e
            )
        return False

    @api.model
    def voicetel_fetch_call_prices_batch(self):
        """Cron job: fetch prices for finished calls that have none yet."""
        if not self.env['connect.settings'].sudo().get_param(
            'voicetel_fetch_call_prices'
        ):
            return
        calls_to_fetch = self.search(
            [
                ('voicetel_is_price_fetched', '=', False),
                ('voicetel_call_sid', '!=', False),
                ('status', 'in', CALL_END_STATUSES),
                (
                    'create_date',
                    '>=',
                    fields.Datetime.now() - timedelta(days=30),
                ),
            ]
        )
        for call in calls_to_fetch:
            try:
                # A database error must not abort the remaining calls.
                with self.env.cr.savepoint():
                    if self._voicetel_fetch_call_price(call, call.voicetel_call_sid):
                        call.write({'voicetel_is_price_fetched': True})
            except Exception as e:
                logger.error(
                    'Error fetching price for call %s: %s', call.id, e
                )
            # A cron timeout must not discard the prices already fetched, and
            # a webhook must not wait until the whole batch is done.
            self.env.cr.commit()
