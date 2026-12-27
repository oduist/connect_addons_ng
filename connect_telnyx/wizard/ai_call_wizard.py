# -*- coding: utf-8 -*-
from odoo.addons.connect import compat
import re

import phonenumbers

from odoo import fields, models
from odoo.exceptions import ValidationError

from ..models.flow_graph import E164
from ..models.utils import has_errors


class TelnyxAICallWizard(models.TransientModel):
    _name = 'connect.telnyx.ai_call_wizard'
    _description = 'Call with Telnyx AI Assistant'

    assistant = fields.Many2one(
        'connect.telnyx.ai_assistant', required=True, ondelete='cascade'
    )
    caller_id = fields.Many2one(
        'connect.telnyx.outgoing_callerid', required=True,
    )
    to_number = fields.Char(required=True)
    partner = fields.Many2one('res.partner', ondelete='set null')

    def _texml_connection_id(self):
        # Outbound AI calls run through the number application, the same
        # one click-to-call uses; a SIP domain is not required for them.
        connection_id = self.env['connect.telnyx.number'].get_number_app().sid
        if not connection_id:
            raise ValidationError(
                'Synchronize the Telnyx TeXML applications first.'
            )
        return connection_id

    def _local_number(self, number):
        """Read a number without + in the company country. Never guess another one."""
        try:
            parsed = phonenumbers.parse(number, self.env.company.country_id.code)
        except phonenumbers.NumberParseException:
            return number
        if not phonenumbers.is_valid_number(parsed):
            return number
        return phonenumbers.format_number(parsed, phonenumbers.PhoneNumberFormat.E164)

    def action_call(self):
        self.ensure_one()
        compat.check_access(self, 'write')
        # Serialize submissions and remove the wizard on confirmed success.
        self.env.cr.execute('SELECT id FROM connect_telnyx_ai_call_wizard WHERE id=%s FOR UPDATE', [self.id])
        if not self.env.cr.fetchone():
            raise ValidationError('This call wizard is no longer available.')
        self.assistant._require_ai_admin()
        if not self.assistant.active or not self.assistant.sid:
            raise ValidationError('Synchronize the AI assistant first.')
        self.assistant._check_outbound_assistant(self.env.company)
        if not self.caller_id.active or not self.caller_id.number:
            raise ValidationError('Select a valid Telnyx caller ID.')
        # Accept the separators of a number copied from a contact. A trunk
        # prefix such as (0) is not dialed internationally and stays invalid.
        number = re.sub(r'[\s.-]|\((?!0\))|(?<!\(0)\)', '', self.to_number)
        if not number.startswith('+'):
            number = self._local_number(number)
        if not E164.fullmatch(number):
            raise ValidationError('Enter an international phone number starting with + and the country code.')
        if self.partner:
            compat.check_access(self.partner, 'read')
            if (not self.partner.active or self.partner.company_id and self.partner.company_id != self.env.company
                    or number not in (self.partner._lookup_number('phone'), self.partner._lookup_number('mobile'))):
                raise ValidationError('Choose an active contact in this company with the dialed phone or mobile number.')
        dynamic_variables = self.assistant.sudo()._partner_values(
            self.partner, match_count=1 if self.partner else 0)
        dynamic_variables['odoo_partner_id'] = (
            str(self.partner.id) if self.partner else '')
        channels = self.env['connect.channel'].with_context({}, allowed_company_ids=[self.env.company.id]).sudo()
        calls = channels.env['connect.call']
        partner = self.partner or calls._telnyx_scoped_partner(number, self.env.company)
        connection = self._texml_connection_id()
        payload = {
            'From': self.caller_id.number, 'To': number,
            'AIAssistantId': self.assistant.sid, 'AIAssistantDynamicVariables': dynamic_variables,
        }
        # Only the dial route and ownership identify the accepted call.
        # Dynamic greeting variables can include the current UTC time.
        call_sid = self.env['connect.settings']._telnyx_call_once(
            [self._name, self.id, self.env.uid, self.env.company.id, connection, partner.id,
             self.assistant.id, self.assistant.sid, self.caller_id.number, number],
            lambda: self._submit_call(connection, payload))
        # A messaging assistant must already own the voice call when its
        # variables webhook arrives, even before the first progress event.
        common = dict(caller=self.caller_id.number, called=number, partner=partner.id)
        leg = channels._telnyx_bind_originate(number, dict(
            common, telnyx_origin_company_id=self.env.company.id, sid=call_sid,
            technical_direction='outbound-api'))
        if leg.call:
            if leg.call.telnyx_ai_assistant and leg.call.telnyx_ai_assistant != self.assistant:
                raise ValidationError('Conflicting assistant. Check the Telnyx call log.')
            leg.call.telnyx_ai_assistant = self.assistant
        else:
            call = calls.with_context(tracking_disable=True).create(dict(
                common, direction='outgoing', routing_company_id=self.env.company.id,
                status='initiated', telnyx_logged=True, telnyx_call_sid=call_sid,
                telnyx_ai_assistant=self.assistant.id))
            leg.write({'call': call.id, 'status': 'initiated'})
        self.env['connect.settings'].connect_notify(
            'Telnyx AI call started.', title='AI Assistant'
        )
        self.unlink()
        return {'type': 'ir.actions.act_window_close'}

    def _submit_call(self, connection, payload):
        # A full RPC retry can finish linking a confirmed call. A new request
        # for this wizard still has to pass the persistent dispatch guard.
        self.env['connect.telnyx.sms.dispatch']._reserve_wizard(self)
        response = self.env['connect.settings']._telnyx_api_request(
            'POST', 'texml/ai_calls/{}'.format(connection), payload=payload)
        number = payload['To']
        data = response.get('data', response) if isinstance(response, dict) else None
        call_sid = isinstance(data, dict) and (data.get('CallSid') or data.get('call_sid') or data.get('id'))
        if (not isinstance(call_sid, str) or not re.fullmatch(r'[A-Za-z0-9_:=+-]{1,512}', call_sid)
                or has_errors(response)
                or any(data.get(k, number) != number for k in ('to', 'To'))
                or any(data.get(k, self.caller_id.number) != self.caller_id.number for k in ('from', 'From'))):
            raise ValidationError('Call start was not confirmed. Check Telnyx before trying again.')
        return call_sid
