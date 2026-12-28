# -*- coding: utf-8 -*-
import logging
import re

from odoo import fields, models, api

logger = logging.getLogger(__name__)


def bird_e164(number):
    """Drop formatting from an international number.

    A national number stays national: its country is unknown here.
    """
    number = re.sub(r'[^\d+]', '', str(number or ''))
    if number.startswith('00'):
        number = '+' + number[2:]
    if number and not number.startswith(('+', '0')):
        number = '+' + number
    return number


class User(models.Model):
    _inherit = 'connect.user'

    originate_provider = fields.Selection(
        selection_add=[('bird', 'Bird')],
        ondelete={'bird': 'set null'},
    )
    message_provider = fields.Selection(
        selection_add=[('bird', 'Bird')],
        ondelete={'bird': 'set null'},
    )
    # Bird has no WebRTC SDK, so click-to-call is a two-leg callback:
    # Bird dials this number first, then connects the destination.
    bird_phone_number = fields.Char(
        'Bird Agent Phone',
        help='E.164 number Bird dials first on click-to-call.')
    bird_voice_number = fields.Many2one(
        'connect.bird.number', string='Bird Voice Number',
        ondelete='set null',
        help='Caller ID for click-to-call (default number when empty).')
    bird_message_number = fields.Many2one(
        'connect.bird.number', string='Bird Message Number',
        ondelete='set null',
        help='Default sender for outgoing messages.')

    @api.model
    def _pbx_number_fields(self):
        return super()._pbx_number_fields() + ['bird_phone_number']

    @api.model
    def get_user_by_bird_number(self, number):
        """connect.user whose agent phone matches a Bird call leg number."""
        number = bird_e164(number)
        if not number:
            return self.env['connect.user']
        # The field accepts formatted numbers, Bird reports plain E.164.
        return self.sudo().search([
            ('bird_phone_number', '!=', False),
        ]).filtered(lambda user: bird_e164(user.bird_phone_number) == number)[:1]
