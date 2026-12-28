# -*- coding: utf-8 -*-
import logging
import re

from odoo import fields, models, api
from odoo.exceptions import ValidationError

from odoo.addons.connect.models.settings import debug

from .callflow_response import Callflow
from .utils import format_eightx8_debug_payload, to_e164

logger = logging.getLogger(__name__)


class Number(models.Model):
    """Virtual numbers of the 8x8 voice subaccount.

    8x8 allocates numbers through the account team and has no per-number
    routing: every inbound call fires the subaccount's VCA webhook, and
    Odoo dispatches by the dialled number (route_call).
    """
    _name = 'connect.8x8.number'
    _description = '8x8 Phone Number'
    _rec_name = 'phone_number'
    _order = 'phone_number'

    phone_number = fields.Char(required=True)
    friendly_name = fields.Char()
    capabilities = fields.Char(
        help='Comma separated: voice, sms. Informational.')
    status = fields.Char(readonly=True)
    country = fields.Char(readonly=True)
    destination = fields.Selection(selection=[
        ('user', 'User'),
        ('callflow', 'CallFlow'),
        ('script', 'Callflow Script'),
    ], ondelete='set null')
    callflow = fields.Many2one('connect.8x8.callflow', ondelete='set null')
    user = fields.Many2one('connect.user', ondelete='set null')
    script = fields.Many2one(
        'connect.8x8.script', string='Callflow Script', ondelete='set null')
    is_ignored = fields.Boolean('Ignored')
    sid = fields.Char(help='8x8 reference ID of the virtual number.')

    @api.constrains('phone_number')
    def _check_phone_number(self):
        # Calls are routed by the exact E.164 number.
        for rec in self:
            if not re.match(r'^\+[0-9]+$', rec.phone_number or ''):
                raise ValidationError(
                    'Number must be in E.164 form: a + followed by digits only.')

    def write(self, vals):
        if 'destination' in vals:
            vals = dict(vals)
            for field in ['user', 'callflow', 'script']:
                if field != vals['destination']:
                    vals.update({field: None})
        return super().write(vals)

    @api.model
    def sync(self):
        settings = self.env['connect.settings']
        numbers = settings.eightx8_list_numbers()
        seen = []
        for item in numbers:
            seen.append(item['number'])
            rec = self.search([('phone_number', '=', item['number'])], limit=1)
            data = {
                'sid': item.get('sid'),
                'status': item.get('status'),
                'country': item.get('country'),
            }
            if not rec:
                data.update({
                    'phone_number': item['number'],
                    'friendly_name': item.get('friendly_name') or '',
                    'capabilities': 'voice',
                })
                self.create(data)
                settings.connect_notify(
                    title='8x8 Sync',
                    message='Number {} added'.format(item['number']))
            else:
                rec.write(data)
        # Numbers that exist only in Odoo were released at 8x8.
        stale = self.search([
            ('sid', '!=', False),
            ('phone_number', 'not in', seen),
        ])
        if stale:
            message = 'Number(s) {} removed in 8x8!'.format(
                ','.join(stale.mapped('phone_number')))
            stale.unlink()
            settings.connect_notify(
                title='8x8 Sync', warning=True, sticky=True, message=message)
        return True

    @api.private
    def render(self, request=None, params=None):
        self.ensure_one()
        if self.destination == 'script' and self.script:
            return self.script.render(request, params)
        elif self.destination == 'user' and self.user:
            return self.user.eightx8_render(request, params)
        elif self.destination == 'callflow' and self.callflow:
            return self.callflow.render(request, params)
        flow = Callflow()
        flow.say('Number not configured. Goodbye!')
        flow.hangup()
        return flow

    @api.private
    @api.model
    def route_call(self, request, params=None):
        """Callflow for a call arriving on one of our numbers."""
        debug(self, 'Route number call: %s' % format_eightx8_debug_payload(request))
        dialed = to_e164(request.get('destination'))
        number = self.sudo().search([('phone_number', '=', dialed)], limit=1)
        if number and number.destination:
            return number.render(request=request, params=params)
        # A number may also be routed through an extension carrying the
        # number itself, with or without the plus.
        exten = self.env['connect.8x8.exten'].sudo().search(
            [('number', 'in', [dialed, dialed.lstrip('+')])], limit=1)
        if exten:
            return exten.render(request=request, params=params)
        flow = Callflow()
        if not number:
            flow.say('Number not found. Goodbye!')
            flow.hangup()
            return flow
        return number.render(request=request, params=params)
