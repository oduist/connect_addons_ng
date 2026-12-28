# -*- coding: utf-8 -*-
import logging

from odoo import fields, models, api

from odoo.addons.connect.models.settings import debug

from .callflow_response import Callflow, pretty_json
from .utils import to_e164

logger = logging.getLogger(__name__)

MAX_GATHER_ATTEMPTS = 3


class CallFlow(models.Model):
    """IVR and ring group on 8x8.

    The menu is a ``sayAndCapture``; the digits come back on the VCA
    webhook and are matched against the choices. Users are rung one after
    another (8x8 bridges a single makeCall at a time and has no ring
    timeout parameter), the step index travelling in the clientActionId.
    No voicemail: 8x8 has no action recording the caller alone.
    """
    _name = 'connect.8x8.callflow'
    _description = '8x8 Call Flow'
    _order = 'name asc'

    name = fields.Char(required=True)
    exten = fields.Many2one(
        'connect.8x8.exten', ondelete='set null', readonly=True, copy=False)
    exten_number = fields.Char(related='exten.number', store=True)
    voice = fields.Char(
        help='8x8 speech profile (for example en-GB-Emma). Leave empty to '
             'use the 8x8 System Voice setting.')
    gather_input = fields.Boolean()
    gather_timeout = fields.Integer(
        string='Timeout', default=5,
        help='Seconds to wait between digits.')
    prompt_message = fields.Text(
        'Prompt Message',
        default='Welcome to our company! Please enter the extension number '
                'of the person you wish to dial.')
    invalid_input_message = fields.Text(
        default='We received wrong input. Please try again!')
    gather_digits = fields.Integer(required=True, default=1)
    choices = fields.One2many('connect.8x8.callflow_choice', 'callflow')
    ring_users = fields.Many2many('connect.user')
    record_calls = fields.Boolean()

    def create_extension(self):
        self.ensure_one()
        return self.env['connect.8x8.exten'].create_extension(self, self._name)

    def _get_say_voice(self):
        self.ensure_one()
        return self.voice or self.env[
            'connect.settings'].sudo().eightx8_get_system_voice()

    def _ring_candidates(self):
        self.ensure_one()
        return [
            user for user in self.ring_users
            if user.eightx8_phone_enabled and user.eightx8_phone_number]

    @api.private
    def render(self, request=None, params=None):
        self.ensure_one()
        request = dict(request or {})
        params = dict(params or {})
        attempt = int(params.get('gather_attempt') or 0)
        flow = Callflow()
        if params.get('invalid_input') and self.invalid_input_message:
            flow.say(self.invalid_input_message, voice=self._get_say_voice())
        if self.prompt_message and self.gather_input:
            flow.client_action_id = 'callflow:{}:gather:{}'.format(
                self.id, attempt)
            flow.say_and_capture(
                self.prompt_message, voice=self._get_say_voice(),
                max_digits=self.gather_digits, min_digits=1,
                digit_timeout=max(1, self.gather_timeout or 5) * 1000,
                overall_timeout=max(1, self.gather_timeout or 5) * 1000
                * max(1, self.gather_digits) + 10000,
                complete_on_hash=False, tries=1)
            debug(self, pretty_json(flow))
            return flow
        if self.prompt_message:
            flow.say(self.prompt_message, voice=self._get_say_voice())
        self._ring_step(flow, request, 0)
        debug(self, pretty_json(flow))
        return flow

    def _ring_step(self, flow, request, index):
        """Append the makeCall ringing the ``index``-th user, or the end of
        the flow when nobody is left."""
        self.ensure_one()
        candidates = self._ring_candidates()
        if index < len(candidates):
            user = candidates[index]
            flow.client_action_id = 'callflow:{}:ring:{}'.format(self.id, index)
            settings = self.env['connect.settings'].sudo()
            flow.make_call(
                settings.eightx8_get_bridge_callerid(request),
                to_e164(user.eightx8_phone_number),
                call_recording=self.record_calls)
            if self.record_calls:
                self.env['connect.call'].sudo().eightx8_mark_recording_pending(
                    request.get('sessionId'))
            return flow
        flow.client_action_id = 'callflow:{}:end'.format(self.id)
        if candidates or self.ring_users or self.gather_input:
            flow.say('Sorry, I could not connect your call. Goodbye!',
                     voice=self._get_say_voice())
        else:
            flow.say('This callflow has no actions! Goodbye!',
                     voice=self._get_say_voice())
        flow.hangup()
        return flow

    @api.model
    def _eightx8_dtmf(self, request):
        event_data = request.get('eventData') or {}
        digits = event_data.get('dtmf') if isinstance(event_data, dict) else None
        if digits is None:
            digits = request.get('dtmf')
        return str(digits).strip() if digits else ''

    @api.private
    @api.model
    def gather_action(self, flow_id, request, attempt=None):
        """Continue after the menu prompt: route the choice, replay the
        menu on a wrong input, ring the users when nothing was entered."""
        # The webhook user may not read the destination records the
        # choices point at (connect.user in particular).
        callflow = self.sudo().browse(flow_id).exists()
        if not callflow:
            flow = Callflow('callflow:{}:end'.format(flow_id))
            flow.say('Sorry, I could not connect your call. Goodbye!')
            flow.hangup()
            return flow
        if attempt is None:
            parts = (request.get('clientActionId') or '').split(':')
            attempt = int(parts[3]) if len(parts) > 3 and parts[3].isdigit() else 0
        digits = self._eightx8_dtmf(request)
        if digits:
            choice = callflow.choices.filtered(
                lambda x: x.choice_digits == digits)
            if choice:
                return choice[0].exten.render(request=request)
            logger.warning('Gather choice digits %s not found in Call Flow %s',
                           digits, callflow.name)
            if attempt + 1 < MAX_GATHER_ATTEMPTS:
                return callflow.render(request=request, params={
                    'invalid_input': True, 'gather_attempt': attempt + 1})
        flow = Callflow()
        if digits and callflow.invalid_input_message:
            flow.say(callflow.invalid_input_message,
                     voice=callflow._get_say_voice())
        callflow._ring_step(flow, request, 0)
        debug(self, pretty_json(flow))
        return flow

    @api.private
    @api.model
    def ring_action(self, flow_id, request, index):
        """The bridged leg to ring user ``index`` ended: hang up when it was
        answered, otherwise ring the next user."""
        callflow = self.sudo().browse(flow_id)
        answered = self.env['connect.channel'].sudo(
        )._eightx8_bridged_leg_answered(
            request.get('sessionId'), exclude_sid=request.get('callId'))
        flow = Callflow('callflow:{}:end'.format(flow_id))
        if answered or not callflow.exists():
            flow.hangup()
            return flow
        callflow._ring_step(flow, request, index + 1)
        debug(self, pretty_json(flow))
        return flow


class CallflowChoice(models.Model):
    _name = 'connect.8x8.callflow_choice'
    _description = '8x8 Callflow Choice'

    callflow = fields.Many2one('connect.8x8.callflow', required=True, ondelete='cascade')
    choice_digits = fields.Char(required=True)
    exten = fields.Many2one('connect.8x8.exten', ondelete='restrict', required=True)
