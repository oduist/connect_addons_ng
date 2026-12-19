"""A read-time projection keeps private and inaccessible facts outside CRM."""
from odoo import api, fields, models

from odoo.addons.connect_telnyx.models.ai_results import INTAKE
from odoo.addons.connect_telnyx.models.flow_graph import E164


READERS = 'connect.group_user,connect.group_admin'
OPTIONS = {'compute': '_compute_telnyx_intake', 'compute_sudo': False, 'groups': READERS}


class Lead(models.Model):
    _inherit = 'crm.lead'

    telnyx_intake_recording = fields.Many2one('connect.recording', string='Source recording', **OPTIONS)
    telnyx_topic = fields.Char('Topic', **OPTIONS)
    telnyx_product = fields.Char('Product or service', **OPTIONS)
    telnyx_quantity = fields.Integer('Units requested', **OPTIONS)
    telnyx_requested_date = fields.Date('Requested date', **OPTIONS)
    telnyx_outcome = fields.Char('Conversation outcome', **OPTIONS)
    telnyx_next_step = fields.Char('Agreed next step', **OPTIONS)

    @api.depends_context('uid', 'company')
    @api.depends('company_id', 'connect_calls.company_id', 'connect_calls.telnyx_ai_conversation_id',
                 'connect_calls.caller_user', 'connect_calls.answered_user', 'connect_calls.called_users',
                 'connect_calls.recording_ids.called_user', 'connect_calls.recording_ids.sid',
                 'connect_calls.recording_ids.source', 'connect_calls.recording_ids.telnyx_intake',
                 'connect_calls.recording_ids.telnyx_analysis_restricted')
    def _compute_telnyx_intake(self):
        calls = self.env['connect.call']
        recordings = self.env['connect.recording']
        visible = {}
        if self.ids and calls.has_access('read') and recordings.has_access('read'):
            eligible = calls.search([
                ('lead', 'in', self.ids), ('company_id', 'in', self.env.companies.ids),
                ('telnyx_ai_conversation_id', '!=', False),
            ], order='id desc')
            by_call = {}
            for rec in recordings.search([
                    ('call', 'in', eligible.ids), ('source', '=', 'telnyx-ai'),
                    ('telnyx_analysis_restricted', '=', False), ('telnyx_intake', '!=', False)]):
                if (rec.company_id == rec.call.company_id and rec.sid == rec.call.telnyx_ai_conversation_id
                        and rec.telnyx_intake):
                    by_call[rec.call.id] = rec
            for call in eligible:
                if call.id in by_call and call.lead.company_id == call.company_id:
                    visible.setdefault(call.lead.id, by_call[call.id])
        for lead in self:
            rec = visible.get(lead._origin.id)
            lead.telnyx_intake_recording = rec or False
            for key in INTAKE:
                lead['telnyx_' + key] = rec['telnyx_' + key] if rec else False


class Assistant(models.Model):
    _inherit = 'connect.telnyx.ai_assistant'

    def _execute_tool(self, tool_name, payload, call_control_id=None):
        result = super()._execute_tool(tool_name, payload, call_control_id=call_control_id)
        if tool_name != 'upsert_crm_lead' or not result.get('ok') or not result.get('lead_id'):
            return result
        call = self.env['connect.call']._telnyx_call_for_sid(call_control_id).sudo()
        if not call or call.lead or call.telnyx_ai_assistant != self or not call._telnyx_route_company():
            return result
        lead = self.env['crm.lead'].sudo().browse(result['lead_id']).exists()
        phone = call.caller if call.direction == 'incoming' else call.called
        if (lead and E164.fullmatch(phone or '') and lead.company_id == call._telnyx_route_company()
                and (not lead.partner_id.company_id or lead.partner_id.company_id == lead.company_id)
                and (not call.partner or not lead.partner_id or call.partner == lead.partner_id)
                and phone in (lead.phone_normalized, lead.mobile_normalized)):
            call.lead = lead
        return result
