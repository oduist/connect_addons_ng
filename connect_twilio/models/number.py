# -*- coding: utf-8 -*-
import logging
from urllib.parse import urljoin

from odoo import fields, models, api
from odoo.exceptions import ValidationError

from odoo.addons.connect.models.settings import debug

from .twilio_api import message_fallback

logger = logging.getLogger(__name__)


class Number(models.Model):
    _name = 'connect.twilio.number'
    _description = 'Twilio Phone Number'
    _rec_name = 'phone_number'
    _order = 'phone_number'

    phone_number = fields.Char(required=True)
    friendly_name = fields.Char()
    destination = fields.Selection(selection=[
        ('user', 'User'),
        ('callflow', 'CallFlow'),
        ('queue', 'Queue'),
        ('twiml', 'TwiML'),
    ], ondelete='set null')
    queue = fields.Many2one('connect.twilio.queue', ondelete='set null')
    callflow = fields.Many2one('connect.twilio.callflow', ondelete='set null')
    user = fields.Many2one('connect.user', ondelete='set null')
    is_ignored = fields.Boolean('Ignored')
    sid = fields.Char()
    twilio_account_sid = fields.Char(readonly=True, copy=False)
    voice_url = fields.Char(
        compute='_get_twilio_urls', compute_sudo=True
    )
    voice_fallback_url = fields.Char(
        compute='_get_twilio_urls', compute_sudo=True
    )
    voice_status_url = fields.Char(
        compute='_get_twilio_urls', compute_sudo=True
    )
    message_url = fields.Char(
        compute='_get_twilio_urls', compute_sudo=True
    )
    message_fallback_url = fields.Char(
        compute='_get_twilio_urls', compute_sudo=True
    )
    twiml = fields.Many2one(
        'connect.twilio.twiml', string='TwiML', ondelete='set null'
    )

    def _get_twilio_urls(self):
        api_url = self.env['connect.settings'].get_param('api_url')
        fallback_url = self.env['connect.settings'].get_param(
            'api_fallback_url'
        )
        sms_backup = message_fallback(self.env)
        edge = self.env['connect.settings'].get_param('twilio_edge')
        for rec in self:
            rec.voice_status_url = urljoin(
                api_url,
                'twilio/webhook/callstatus#e={}'.format(edge),
            )
            rec.voice_url = urljoin(
                api_url, 'twilio/webhook/number#e={}'.format(edge)
            )
            if (
                self.env['connect.settings'].get_param('twilio_region')
                == 'us1'
            ):
                rec.message_url = urljoin(
                    api_url,
                    'twilio/webhook/message#e={}'.format(edge),
                )
                rec.message_fallback_url = urljoin(
                    sms_backup.rstrip('/') + '/',
                    'twilio/webhook/message#e={}'.format(edge),
                ) if sms_backup else ''
            else:
                rec.message_url = ''
                rec.message_fallback_url = ''
            if fallback_url:
                rec.voice_fallback_url = urljoin(
                    fallback_url,
                    'twilio/webhook/number#e={}'.format(edge),
                )
            else:
                rec.voice_fallback_url = ''

    def write(self, vals):
        # The local dial plan is resolved at call time. Publishing a webhook
        # or changing a region requires a separate routing review.
        if 'phone_number' in vals and any(rec.sid and rec.phone_number != vals['phone_number'] for rec in self):
            # The SID identifies this exact number. Calls to it would no longer find their route.
            raise ValidationError('Create a separate record for another phone number.')
        if 'destination' in vals:
            vals = dict(vals)
            for field in ('user', 'callflow', 'twiml', 'queue'):
                if field != vals['destination']:
                    vals[field] = False
        return super().write(vals)

    @api.model
    def sync(self):
        return self.env['connect.settings']._twilio_open_catalog('numbers')

    def render(self, request={}, params={}):
        self.ensure_one()
        if self.destination == 'twiml' and self.twiml:
            return self.twiml.render(request)
        elif self.destination == 'queue' and self.queue:
            return self.queue.render(request)
        elif self.destination == 'user' and self.user:
            whatsapp = any((request.get(key) or '').startswith('whatsapp:') for key in ('Caller', 'From', 'To', 'Called'))
            if (not whatsapp and self.sudo().twilio_conference
                    and self.env['connect.settings'].sudo().get_param('twilio_conferences')):
                try:
                    with self.env.cr.savepoint():
                        return self.env['connect.twilio.conference'].sudo()._incoming(self.sudo(), request)
                except ValidationError:
                    # A disabled phone or incomplete setup must not drop the caller.
                    logger.warning('Twilio number %s cannot start a conference. Using the ordinary user route.',
                                   self.id)
            return self.user.render(request)
        elif self.destination == 'callflow' and self.callflow:
            return self.callflow.render(request)
        else:
            return '<Response><Say>Number not configured. Goodbye!</Say></Response>'

    @api.model
    def route_call(self, request, params={}):
        debug(self, 'Routing Twilio number call')
        self.env['connect.call'].on_call_status(request)
        number = self.sudo().search(
            [('phone_number', '=', request['Called']),
             ('twilio_account_sid', 'in', [False, self.env['connect.settings'].get_param('account_sid')])], limit=2
        )
        if len(number) != 1:
            return '<Response><Say>Number not found. Goodbye!</Say></Response>'
        return number.render(request=request, params=params)
