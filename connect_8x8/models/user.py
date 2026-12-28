# -*- coding: utf-8 -*-
import logging
import re

from odoo import fields, models, api
from odoo.exceptions import ValidationError

from odoo.addons.connect.models.settings import debug

from .callflow_response import Callflow, pretty_json
from .utils import to_e164

logger = logging.getLogger(__name__)


class User(models.Model):
    """8x8 presence of a PBX user.

    8x8 CPaaS has no browser or SIP endpoint for agents (its Voice SDK is
    mobile-only), so a user is reached on an ordinary phone number: inbound
    calls are bridged to it with makeCall and click-to-call dials it first.
    Every field/method contributed here carries the eightx8_ prefix so the
    module co-installs with the other providers on this shared model.
    """
    _inherit = 'connect.user'

    originate_provider = fields.Selection(
        selection_add=[('8x8', '8x8')],
        ondelete={'8x8': 'set null'},
    )
    message_provider = fields.Selection(
        selection_add=[('8x8', '8x8')],
        ondelete={'8x8': 'set null'},
    )
    eightx8_exten = fields.Many2one(
        'connect.8x8.exten', ondelete='set null', readonly=True,
        string='8x8 Extension')
    eightx8_exten_number = fields.Char(
        related='eightx8_exten.number', store=True,
        string='8x8 Extension Number')
    eightx8_outgoing_callerid = fields.Many2one(
        'connect.8x8.outgoing_callerid', ondelete='set null',
        string='8x8 Outgoing CallerID')
    eightx8_phone_enabled = fields.Boolean(
        '8x8 Phone Enabled', default=True,
        help='Ring this user on their 8x8 phone number.')
    eightx8_phone_number = fields.Char(
        '8x8 Phone Number',
        help='E.164 number 8x8 dials to reach this user: inbound calls are '
             'connected to it and click-to-call rings it first.')

    @api.model
    def _pbx_number_fields(self):
        return super()._pbx_number_fields() + ['eightx8_exten_number']

    @api.constrains('eightx8_phone_number')
    def _check_eightx8_phone_number(self):
        for rec in self:
            if rec.eightx8_phone_number and not re.match(
                    r'^\+[0-9]{6,15}$', rec.eightx8_phone_number):
                raise ValidationError(
                    'The 8x8 phone number of {} must be in E.164 form: a + '
                    'followed by digits only.'.format(rec.name))

    @api.private
    @api.model
    def get_user_by_eightx8_number(self, number):
        """connect.user whose 8x8 phone matches a call leg number."""
        number = to_e164(number)
        if not number:
            return self.env['connect.user']
        return self.sudo().search(
            [('eightx8_phone_number', '=', number)], limit=1)

    def create_eightx8_extension(self):
        self.ensure_one()
        return self.env['connect.8x8.exten'].create_extension(
            self, 'connect.user', current_exten=self.eightx8_exten)

    def _eightx8_say_voice(self):
        self.ensure_one()
        return self.env['connect.settings'].sudo()._eightx8_user_voice(self.voice)

    @api.private
    def eightx8_render(self, request=None, params=None):
        """Callflow connecting an incoming call to this user's phone.

        8x8 cannot record the caller alone, so the core voicemail settings
        do not apply here: an unanswered call ends with a spoken notice.
        """
        self.ensure_one()
        request = dict(request or {})
        params = dict(params or {})
        settings = self.env['connect.settings'].sudo()
        flow = Callflow('user:{}:dial'.format(self.id))
        if self.greeting_message and not params.get('skip_greeting'):
            flow.say(self.greeting_message, voice=self._eightx8_say_voice())
        # A number or an extension can still point at an archived user.
        if not (self.active and self.eightx8_phone_enabled and self.eightx8_phone_number):
            flow.say('The person you are calling is not available. Goodbye!',
                     voice=self._eightx8_say_voice())
            flow.hangup()
            debug(self, pretty_json(flow))
            return flow
        flow.make_call(
            settings.eightx8_get_bridge_callerid(request),
            to_e164(self.eightx8_phone_number),
            call_recording=self.record_calls)
        if self.record_calls:
            self.env['connect.call'].sudo().eightx8_mark_recording_pending(
                request.get('sessionId'))
        debug(self, pretty_json(flow))
        return flow

    @api.private
    @api.model
    def eightx8_on_call_action(self, record_id, request):
        """Next step after the bridged leg to the user ended."""
        user = self.sudo().browse(record_id)
        flow = Callflow('user:{}:done'.format(record_id))
        answered = self.env['connect.channel'].sudo(
        )._eightx8_bridged_leg_answered(
            request.get('sessionId'), exclude_sid=request.get('callId'))
        if not answered:
            flow.say('Sorry, I could not connect your call. Goodbye!',
                     voice=user._eightx8_say_voice()
                     if user.exists() else None)
        flow.hangup()
        return flow
