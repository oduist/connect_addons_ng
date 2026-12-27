"""Verify the voice leg before dispatch and suppress duplicate local notes."""
from odoo.addons.connect import compat
from odoo import api, fields, models, tools
from odoo.addons.connect.models.call import CALL_END_STATUSES
from odoo.exceptions import AccessError, ValidationError

from .flow_graph import E164


_INTERNAL = object()
_NOTES = 'telnyx_ai_note_keys'
_PROTECTED = {_NOTES, 'telnyx_employee_session', 'telnyx_employee_audit',
              'telnyx_ai_ended_at', 'telnyx_keypad_data', 'telnyx_keypad_state', 'telnyx_keypad_charge_ref',
              'telnyx_keypad_employee_id', 'telnyx_keypad_deadline'}
_CUSTOMER = {'lookup_contact', 'add_contact_note', 'upsert_crm_lead', 'upsert_helpdesk_ticket'}
_MUTATIONS = (_CUSTOMER - {'lookup_contact'}) | {'register_call_request', 'request_service_photos'}


class Assistant(models.Model):
    _inherit = 'connect.telnyx.ai_assistant'

    def _voice_tool_call(self, sid):
        self.ensure_one()
        calls = self.env['connect.call'].sudo()
        if not sid or not self.active:
            return calls
        leg = self.env['connect.channel'].sudo().search([('sid', '=', sid)], limit=2)
        if (len(leg) != 1 or leg.status not in ('initiated', 'ringing', 'in-progress')
                or not leg.call or leg.call.telnyx_ai_assistant != self
                or leg.call._telnyx_ai_closed()
                or not self._messaging_call_allowed(leg.call)):
            return calls
        # A completed Dial still proves an answer even if the SIP endpoint
        # could not be mapped to an employee. The root can hang up later.
        if leg.call.direction == 'incoming' and (leg.call.answered_user or leg.call.channels.filtered(
                lambda child: child.parent_channel and child.status in ('in-progress', 'completed'))):
            return calls
        return leg.call

    def _local_voice_writes(self):
        return _MUTATIONS

    def _prepare_voice_tool(self, call, tool_name, payload):
        """Validate older assistant definitions that still accept an optional number."""
        self.ensure_one()
        if tool_name in _CUSTOMER:
            party = (call.caller if call.direction == 'incoming' else
                     call.called if call.direction == 'outgoing' else '')
            if not E164.fullmatch(party or '') or payload.get('phone') not in (None, '', party):
                return False
            payload['phone'] = party
        elif tool_name == 'register_call_request':
            payload.pop('phone', None)
        if tool_name in self._local_voice_writes():
            # A row lock alone leaves a competing request on its old snapshot.
            # Let Odoo retry this statement before any tool has been invoked.
            call.flush()
            self.env.cr.execute('UPDATE connect_call SET write_date=write_date WHERE id=%s', [call.id])
            if self.env.cr.rowcount != 1:
                return False
        return True


class Call(models.Model):
    _inherit = 'connect.call'

    telnyx_ai_note_keys = compat.Json(copy=False, readonly=True, groups='base.group_no_one')
    telnyx_ai_ended_at = fields.Datetime(copy=False, readonly=True, groups='base.group_no_one')

    def _telnyx_ai_line_active(self):
        """A failed Dial can determine the aggregate status while the caller continues with AI."""
        self.ensure_one()
        if self.status not in CALL_END_STATUSES:
            return True
        if self.status == 'completed' or not self.telnyx_call_sid or self.answered_user:
            return False
        root = self.channels.filtered(lambda leg: leg.sid == self.telnyx_call_sid)
        return bool(len(root) == 1 and not root.parent_channel and not root.parent_sid
                    and root.status in ('initiated', 'ringing', 'in-progress')
                    and self.channels.filtered(lambda leg: leg.parent_channel == root and leg.status == self.status))

    def _telnyx_ai_line_completed(self):
        """A failed Dial stays the aggregate status after the caller finishes with AI."""
        self.ensure_one()
        if self.status not in CALL_END_STATUSES or not self.telnyx_call_sid:
            return self.status == 'completed'
        root = self.channels.filtered(lambda leg: leg.sid == self.telnyx_call_sid)
        return self.status == 'completed' or bool(
            len(root) == 1 and not root.parent_channel and not root.parent_sid and root.status == 'completed')

    def _telnyx_ai_closed(self):
        # A redirect can replace the assistant without ending the customer
        # leg or delivering conversation_ended. Fail closed during the switch.
        self.ensure_one()
        return bool(self.telnyx_ai_ended_at or self.telnyx_keypad_state in (
            'joining', 'unknown', 'connected', 'ended'))

    @api.model_create_multi
    def create(self, vals_list):
        if (any('default_' + key in self.env.context for key in _PROTECTED)
                or any(_PROTECTED.intersection(vals) for vals in vals_list)):
            raise AccessError('Voice tool history is managed by Connect.')
        return super().create(vals_list)

    def write(self, vals):
        if _PROTECTED.intersection(vals) and self.env.context.get('telnyx_tool_internal') is not _INTERNAL:
            raise AccessError('Voice tool history is managed by Connect.')
        return super().write(vals)

    def _store_voice_state(self, **vals):
        if not vals.keys() <= _PROTECTED:
            raise ValueError('Unexpected voice tool field.')
        self.with_context(telnyx_tool_internal=_INTERNAL).write(vals)

    @api.model
    def _on_telnyx_call_status(self, params, **kwargs):
        # The analysis arrives minutes after the assistant left. It describes
        # the conversation, never the phone line, which can still be connected.
        if params.get('CallStatus') == 'analyzed':
            return self.sudo()._on_telnyx_ai_lifecycle(params, None)
        return super()._on_telnyx_call_status(params, **kwargs)

    @api.model
    def _on_telnyx_ai_lifecycle(self, params, error_data):
        """TeXML assistant callbacks describe a conversation on an existing leg."""
        sid = params.get('CallSid')
        conversation = params.get('ConversationId')
        ending = params['CallStatus'] == 'conversation_ended'
        if (not isinstance(sid, str) or not 0 < len(sid) <= 256
                or (not conversation and not ending)
                or (conversation and (not isinstance(conversation, str) or len(conversation) > 256))):
            return False
        leg = self.env['connect.channel'].sudo().search([('sid', '=', sid)], limit=2)
        if len(leg) != 1 or not leg.call or leg.parent_sid or leg.parent_channel:
            return False
        call = leg.call
        if ((call.telnyx_call_sid and call.telnyx_call_sid != sid)
                or (conversation and not call._telnyx_accepts_conversation(conversation))):
            return False
        # A late creation event may supply a missing ID, but must never
        # reopen the assistant or reset the telephone line's duration.
        vals = {}
        if conversation and not call.telnyx_ai_conversation_id:
            vals['telnyx_ai_conversation_id'] = conversation
        closed = ending and not call.telnyx_ai_ended_at
        if closed:
            vals['telnyx_ai_ended_at'] = fields.Datetime.now()
            if error_data:
                vals.update(has_error=True, **error_data)
        if vals:
            vals['telnyx_ai_last_sync_at'] = fields.Datetime.now()
            call.with_context(telnyx_tool_internal=_INTERNAL).write(vals)
            self.env['connect.settings'].connect_reload_view('connect.call')
            if closed and error_data:
                self._notify_telnyx_error(leg, error_data)
        return call.id

    def _post_voice_note(self, tool, target, body):
        """The target and its permissions have already been resolved on this request."""
        if self:
            call = self.sudo()
            key = tools.hmac(call.env, 'connect.telnyx.tool.note', (
                call.id, call.telnyx_ai_assistant.id, tool, target._name, target.id, str(body)))
            keys = call.telnyx_ai_note_keys or []
            if key in keys:
                return
            if len(keys) >= 32:
                raise ValidationError('Too many updates on this call.')
            call.with_context(telnyx_tool_internal=_INTERNAL).write({_NOTES: keys + [key]})
        target.sudo().message_post(body=body, subtype_xmlid='mail.mt_note')
