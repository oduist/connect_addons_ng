# -*- coding: utf-8 -*-
import json
import logging
from odoo import fields, models, api
from odoo.exceptions import ValidationError

from odoo.addons.connect import compat
from odoo.addons.connect.models.settings import debug
from .settings import format_connect_response, system_only

logger = logging.getLogger(__name__)


class Number(models.Model):
    _name = 'connect.voicetel.number'
    _description = 'VoiceTel Phone Number'
    _rec_name = 'phone_number'
    _order = 'phone_number'

    phone_number = fields.Char(required=True)
    friendly_name = fields.Char()
    destination = fields.Selection(selection=[
        ('user', 'User'),
        ('callflow', 'CallFlow'),
        ('voiceml', 'VoiceML'),
    ], ondelete='set null')
    callflow = fields.Many2one('connect.voicetel.callflow', ondelete='set null')
    user = fields.Many2one('connect.user', ondelete='set null')
    is_ignored = fields.Boolean('Ignored')
    sid = fields.Char(copy=False)
    voice_url = fields.Char(
        compute='_get_voicetel_urls', compute_sudo=True
    )
    voice_fallback_url = fields.Char(
        compute='_get_voicetel_urls', compute_sudo=True
    )
    voice_status_url = fields.Char(
        compute='_get_voicetel_urls', compute_sudo=True
    )
    message_url = fields.Char(
        compute='_get_voicetel_urls', compute_sudo=True
    )
    message_fallback_url = fields.Char(
        compute='_get_voicetel_urls', compute_sudo=True
    )
    voiceml = fields.Many2one(
        'connect.voicetel.voiceml', string='VoiceML', ondelete='set null'
    )

    def _get_voicetel_urls(self):
        settings = self.env['connect.settings'].sudo()
        fallback_url = settings.get_param('api_fallback_url')
        for rec in self:
            rec.voice_status_url = settings.voicetel_webhook_url(
                'voicetel/webhook/callstatus')
            rec.voice_url = settings.voicetel_webhook_url('voicetel/webhook/number')
            rec.message_url = settings.voicetel_webhook_url('voicetel/webhook/message')
            rec.message_fallback_url = rec.message_url
            if fallback_url:
                rec.voice_fallback_url = '{}/voicetel/webhook/number'.format(
                    fallback_url.rstrip('/'))
            else:
                rec.voice_fallback_url = ''

    def update_voicetel_number(self, client):
        self.ensure_one()
        if self.is_ignored:
            debug(
                self,
                'Ignoring number {} update.'.format(self.phone_number),
            )
            return
        try:
            client.incoming_phone_numbers.update(
                self.sid,
                voice_url=self.voice_url,
                voice_method='POST',
                voice_fallback_url=self.voice_fallback_url,
                voice_fallback_method='POST',
                sms_url=self.message_url,
                sms_method='POST',
                sms_fallback_url=self.message_fallback_url,
                sms_fallback_method='POST',
                status_callback=self.voice_status_url,
                status_callback_method='POST',
            )
            debug(
                self,
                'Number {} updated.'.format(self.phone_number),
            )
        except Exception as e:
            logger.exception('Number Update Exception:')
            raise ValidationError(format_connect_response(str(e)))

    def write(self, vals):
        if 'phone_number' in vals and any(
                rec.sid and rec.phone_number != vals['phone_number'] for rec in self):
            # The SID identifies this exact number: calls to it would no
            # longer find their route.
            raise ValidationError(
                'The phone number of a synced number cannot be changed!')
        if 'destination' in vals:
            vals = dict(vals)
            for field in ['user', 'callflow', 'voiceml']:
                if field != vals['destination']:
                    vals.update({field: None})
        res = super().write(vals)
        if (self.env.context.get('skip_voicetel_sync')
                or not self.env["connect.settings"].get_param("voicetel_auto_sync")):
            return res
        # A number without a SID exists only in Odoo.
        linked = self.filtered('sid')
        if linked:
            client = self.env['connect.settings'].get_voicetel_client()
            for rec in linked:
                rec.update_voicetel_number(client)
        return res

    @api.model
    def sync(self):
        # Reachable over RPC, while the API key is read with sudo.
        compat.check_access(self, 'write')
        client = self.env['connect.settings'].get_voicetel_client()
        # Finish pagination before updating webhooks or reconciling local SIDs.
        numbers = list(client.incoming_phone_numbers.iter())
        remote_sids = [k.sid for k in numbers]
        for number in numbers:
            rec = self.search([('sid', '=', number.sid)], limit=1)
            if not rec:
                # Adopt a number entered by hand, or one with the SID of a
                # previous account, together with its route. A routed entry
                # goes before one without a destination.
                rec = self.search([
                    ('phone_number', '=', number.phone_number),
                    ('sid', 'not in', remote_sids)], order='destination, id', limit=1)
                rec.with_context(skip_voicetel_sync=True).write({'sid': number.sid})
            if not rec:
                rec = self.create(
                    {
                        'phone_number': number.phone_number,
                        'sid': number.sid,
                        'friendly_name': number.friendly_name,
                    }
                )
                rec.update_voicetel_number(client)
                self.env['connect.settings'].connect_notify(
                    title="VoiceTel Sync",
                    message='Number {} added'.format(
                        number.phone_number
                    ),
                )
            else:
                rec.update_voicetel_number(client)
        # Remove numbers that exist only in Odoo
        numbers_to_remove = self.search(
            [
                ('sid', 'not in', remote_sids),
                ('sid', '!=', False),
            ]
        )
        if numbers_to_remove:
            user_message = 'Number(s) {} removed in VoiceTel!'.format(
                ','.join(
                    [k.phone_number for k in numbers_to_remove]
                )
            )
            numbers_to_remove.unlink()
            self.env['connect.settings'].connect_notify(
                title="VoiceTel Sync",
                warning=True,
                sticky=True,
                message=user_message,
            )

    @system_only
    def render(self, request=None, params=None):
        request = dict(request or {})
        params = dict(params or {})
        self.ensure_one()
        if self.destination == 'voiceml' and self.voiceml:
            return self.voiceml.render(request)
        elif self.destination == 'user' and self.user:
            return self.user.voicetel_render(request)
        elif self.destination == 'callflow' and self.callflow:
            return self.callflow.render(request)
        else:
            return '<Response><Say>Number not configured. Goodbye!</Say></Response>'

    @system_only
    @api.model
    def route_call(self, request, params=None):
        params = dict(params or {})
        debug(
            self,
            'Route number call: %s'
            % json.dumps(request, indent=2),
        )
        self.env['connect.call'].on_voicetel_call_status(request)
        numbers = self.sudo().search(
            [('phone_number', '=', request.get('Called') or request.get('To'))],
            order='sid, id')
        # A duplicate entry without a destination must not hide the routed one.
        number = numbers.filtered('destination')[:1] or numbers[:1]
        if not number:
            return '<Response><Say>Number not found. Goodbye!</Say></Response>'
        return number.render(request=request, params=params)
