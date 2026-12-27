"""Read-only Max Pricing estimates and explicit typing notifications."""

from odoo.addons.connect.compat import check_access
import math
import re
from datetime import timedelta

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError
from psycopg2 import sql

from .catalog import ADMIN
from .twilio_api import (
    JsonPayload, account_sid, messaging_client, paid_request, request,
    require_admin, valid_sid, verified_callbacks,
)

WINDOWS = [('L1D', '1 day'), ('L7D', '7 days'), ('L14D', '14 days'), ('L28D', '28 days')]


def _bounds(item, key):
    bounds = item.get(key)
    if isinstance(bounds, dict):
        low, high = bounds.get('lower'), bounds.get('upper')
        if (all(type(v) in (int, float) and 0 <= v < 10**20 and math.isfinite(v) for v in (low, high))
                and low <= high):
            return '%s–%s' % (low, high)
    raise UserError('Twilio returned an invalid estimate range.')


class ChannelSettings(models.Model):
    _inherit = 'connect.settings'

    twilio_manage_wa_senders = fields.Boolean('Manage WhatsApp senders', groups=ADMIN)
    twilio_allow_wa_removal = fields.Boolean('Allow removal of senders registered here', groups=ADMIN)
    twilio_wa_typing = fields.Selection([('off', 'Disabled'), ('v3', 'WhatsApp v3'), ('v2', 'WhatsApp v2')],
                                        'Typing indicator', groups=ADMIN, default='off')
    twilio_estimate_country = fields.Many2one('res.country', string='Destination', groups=ADMIN)
    twilio_estimate_window = fields.Selection(WINDOWS, 'Lookback', default='L7D', groups=ADMIN)
    twilio_estimate = fields.Text('Max Pricing estimate', readonly=True, copy=False, groups=ADMIN)

    def write(self, vals):
        if {'account_sid', 'twilio_region', 'twilio_estimate_country', 'twilio_estimate_window'}.intersection(vals):
            vals = dict(vals, twilio_estimate=False)
        if 'twilio_manage_wa_senders' in vals and not vals['twilio_manage_wa_senders']:
            vals = dict(vals, twilio_allow_wa_removal=False)
        return super().write(vals)

    def action_twilio_estimate_whatsapp(self):
        self.ensure_one()
        require_admin(self)
        country = self.twilio_estimate_country.code
        window = self.twilio_estimate_window
        if not re.fullmatch('[A-Z]{2}', country or '') or window not in dict(WINDOWS):
            raise ValidationError('Select a destination country and lookback window.')
        client = messaging_client(self)
        if client.username != account_sid(self.env):
            raise ValidationError('Use the active account Auth Token to confirm the estimate account.')
        ref = client.messaging.v3.message_cost_estimate
        data = request('WhatsApp Max Pricing estimate', ref.fetch, country=country, lookback_window=window)
        if (data.country != country or data.lookback_window != window or not isinstance(data.estimates, list)
                or not re.fullmatch('[A-Z]{3}', data.currency or '')):
            raise UserError('Twilio did not confirm the requested estimate. Check the country and time window.')
        lines = ['%s   %s   %s   %s UTC' % (country, dict(WINDOWS)[window], data.currency, fields.Datetime.now()),
                 'Bid in minor units per 1,000 deliveries   ·   Users   ·   Deliveries   ·   Estimated cost']
        for item in data.estimates:
            if (not isinstance(item, dict)
                    or any(type(item.get(k)) is not int or item[k] < 0 for k in ('bidAmount', 'targetedUsers'))):
                raise UserError('Twilio returned an invalid bid estimate.')
            lines.append('%d   ·   %d   ·   %s   ·   %s' % (
                item['bidAmount'], item['targetedUsers'], _bounds(item, 'estimatedDeliveries'),
                _bounds(item, 'estimatedCost')))
        if not data.estimates:
            lines.append('No estimates available for this country and time window.')
        lines.append('Historical estimates only. Delivery volume and actual prices may differ.')
        self.twilio_estimate = '\n'.join(lines)
        return True


class TypingIndicator(models.Model):
    _inherit = 'connect.message'

    twilio_verified_arrival = fields.Boolean(readonly=True, copy=False)
    twilio_typing_at = fields.Datetime(readonly=True, copy=False)
    twilio_can_type = fields.Boolean(compute='_compute_twilio_can_type')

    @api.depends_context('uid', 'company')
    @api.depends('status', 'message_type', 'twilio_verified_arrival', 'twilio_received_at', 'twilio_unmatched',
                 'twilio_deleted', 'twilio_company_id', 'account_sid', 'message_sid', 'res_model', 'res_id')
    def _compute_twilio_can_type(self):
        for msg in self:
            try:
                msg.twilio_can_type = bool(msg.twilio_verified_arrival and msg.message_type in ('WhatsApp', 'RCS')
                                           and msg._typing_data())
            except (UserError, AccessError):
                msg.twilio_can_type = False

    def _typing_data(self):
        self.ensure_one()
        if not self._twilio_same_region():
            raise ValidationError('Check the Messaging region on the original message.')
        check_access(self, 'read')
        settings = self.env['connect.settings']
        if (not self.env.su and not self.env.user.has_group('connect.group_user')
                and not self.env.user.has_group(ADMIN)):
            raise AccessError('A Connect operator is required.')
        if (not self.twilio_verified_arrival or not self.twilio_received_at or self.twilio_unmatched
                or self.twilio_deleted or self.status != 'received' or self.direction != 'incoming'
                or not valid_sid(self.message_sid, '(?:SM|MM)') or self.account_sid != account_sid(self.env)
                or self.twilio_received_at <= fields.Datetime.now() - timedelta(hours=24)
                or not self._twilio_can_read_files() or settings._get_message_provider() != 'twilio'):
            raise ValidationError('Select a recent verified message you can reply to.')
        self._twilio_document(self.res_model, self.res_id)
        verified_callbacks(self.env)
        return self._channel_typing_data()

    def _channel_typing_data(self):
        version = self.env['connect.settings'].sudo().get_param('twilio_wa_typing')
        if self.message_type != 'WhatsApp' or version not in ('v2', 'v3'):
            raise ValidationError('Typing indicators are not enabled for this channel.')
        self._twilio_reply_sender()
        if version == 'v2':
            return version, {'channel': 'whatsapp', 'message_id': self.message_sid}
        return version, {'typing_indicator_request': JsonPayload(channel='WHATSAPP', messageId=self.message_sid)}

    def action_twilio_typing(self):
        version, payload = self._typing_data()
        self.env.cr.execute(
            sql.SQL('SELECT id FROM {} WHERE id = %s FOR UPDATE').format(sql.Identifier(self._table)), (self.id,))
        if not self.env.cr.fetchone():
            raise ValidationError('Reopen the incoming message.')
        now = fields.Datetime.now()
        if self.twilio_typing_at and self.twilio_typing_at > now - timedelta(seconds=25):
            raise UserError('The typing indicator was just sent.')
        api_ref = messaging_client(self.env['connect.settings']).messaging
        resource = api_ref.v3.typing_indicator if version == 'v3' else api_ref.v2.typing_indicator

        def submit():
            result = request('typing indicator', resource.create, **payload)
            if result.success is not True:
                raise UserError('Twilio did not confirm the typing indicator.')
            return {'twilio_typing_at': now}

        receipt = paid_request(self.env, 'typing ' + version, self.id, payload, submit)
        self.sudo().write(receipt)
        return {'type': 'ir.actions.client', 'tag': 'display_notification',
                'params': {'type': 'success', 'message': 'Typing indicator sent.', 'sticky': False}}
