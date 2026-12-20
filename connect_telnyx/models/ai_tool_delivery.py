"""Verify the voice leg before dispatch and suppress duplicate local notes."""
from odoo import api, fields, models, tools
from odoo.exceptions import AccessError, ValidationError

from .flow_graph import E164


_INTERNAL = object()
_NOTES = 'telnyx_ai_note_keys'
_CUSTOMER = {'lookup_contact', 'add_contact_note', 'upsert_crm_lead', 'upsert_helpdesk_ticket'}
_MUTATIONS = (_CUSTOMER - {'lookup_contact'}) | {'register_call_request'}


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
                or not self._messaging_call_allowed(leg.call)):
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
            call.flush_recordset()
            self.env.cr.execute('UPDATE connect_call SET write_date=write_date WHERE id=%s', [call.id])
            if self.env.cr.rowcount != 1:
                return False
        return True


class Call(models.Model):
    _inherit = 'connect.call'

    telnyx_ai_note_keys = fields.Json(copy=False, readonly=True, groups='base.group_no_one')

    @api.model_create_multi
    def create(self, vals_list):
        if 'default_' + _NOTES in self.env.context or any(_NOTES in vals for vals in vals_list):
            raise AccessError('Voice tool history is managed by Connect.')
        return super().create(vals_list)

    def write(self, vals):
        if _NOTES in vals and self.env.context.get('telnyx_tool_internal') is not _INTERNAL:
            raise AccessError('Voice tool history is managed by Connect.')
        return super().write(vals)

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
