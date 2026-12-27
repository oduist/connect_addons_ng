"""A read-time projection keeps private and inaccessible facts outside CRM."""
from odoo.addons.connect.compat import sanitized_phone, check_access, has_access
from odoo import api, fields, models
from odoo.exceptions import AccessError

from odoo.addons.connect_telnyx.models.ai_results import INTAKE
from odoo.addons.connect_telnyx.models.flow_graph import E164


VOICE_UPSERT = object()
READERS = 'connect.group_user,connect.group_admin'
OPTIONS = {'compute': '_compute_telnyx_intake', 'compute_sudo': False, 'groups': READERS}
FOLLOWUP = {'compute': '_compute_intake_followup', 'compute_sudo': False, 'groups': READERS}


def _followup_dependencies(model):
    relations = model.env['connect.call']._telnyx_followup_relations()
    return ['telnyx_intake_recording', 'connect_calls.routing_company_id'] + [
        'connect_calls.%s.%s' % (relation, field)
        for relation in relations.values() for field in ('company_id', 'user_id', 'state')]


class Lead(models.Model):
    _inherit = 'crm.lead'

    telnyx_intake_recording = fields.Many2one('connect.recording', string='Source recording', **OPTIONS)
    telnyx_topic = fields.Char('Topic', **OPTIONS)
    telnyx_product = fields.Char('Product or service', **OPTIONS)
    telnyx_quantity = fields.Integer('Units requested', **OPTIONS)
    telnyx_requested_date = fields.Date('Requested date', **OPTIONS)
    telnyx_outcome = fields.Char('Conversation outcome', **OPTIONS)
    telnyx_next_step = fields.Char('Agreed next step', **OPTIONS)
    telnyx_intake_callback = fields.Char('Callback', **FOLLOWUP)
    telnyx_intake_booking = fields.Char('Appointment', **FOLLOWUP)

    @api.depends('phone', 'mobile', 'country_id', 'partner_id.country_id', 'company_id.country_id')
    def _get_phone_normalized(self):
        super()._get_phone_normalized()
        if self.env['connect.settings'].sudo().get_param('disable_phone_format'):
            return
        for lead in self:
            country = lead.country_id or lead.partner_id.country_id or lead.company_id.country_id
            if country:
                # Never reinterpret an invalid local number in the company's country.
                for name in ('phone', 'mobile'):
                    if lead[name] and not lead[name].startswith('+'):
                        lead[name + '_normalized'] = sanitized_phone(lead, lead[name], country)

    def _inverse_phone(self):
        # A caller can match the mobile of a contact with a different main phone.
        if self.env.context.get('telnyx_voice_upsert') is not VOICE_UPSERT:
            return super()._inverse_phone()

    @api.depends_context('uid', 'company', 'allowed_company_ids')
    @api.depends('company_id', 'connect_calls.company_id', 'connect_calls.telnyx_ai_conversation_id',
                 'connect_calls.caller_user', 'connect_calls.answered_user', 'connect_calls.called_users',
                 'connect_calls.partner.company_id', 'connect_calls.telnyx_ai_fallback_company',
                 'connect_calls.recording_ids.partner.company_id',
                 'connect_calls.recording_ids.called_user', 'connect_calls.recording_ids.sid',
                 'connect_calls.recording_ids.source', 'connect_calls.recording_ids.telnyx_intake',
                 'connect_calls.recording_ids.telnyx_analysis_restricted')
    def _compute_telnyx_intake(self):
        visible = self._visible_intake()
        for lead in self:
            rec = visible.get(lead._origin.id)
            lead.telnyx_intake_recording = rec or False
            for key in INTAKE:
                lead['telnyx_' + key] = rec['telnyx_' + key] if rec else False

    def _visible_intake(self):
        calls = self.env['connect.call']
        recordings = self.env['connect.recording']
        visible = {}
        if self.ids and has_access(calls, 'read') and has_access(recordings, 'read'):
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
        return visible

    @api.depends_context('uid', 'company', 'allowed_company_ids', 'lang')
    @api.depends(_followup_dependencies)
    def _compute_intake_followup(self):
        calls = self.mapped('telnyx_intake_recording.call')
        relations = calls._telnyx_followup_relations()
        for key in ('callback', 'booking'):
            rows = calls._telnyx_followup_documents(relations[key]) if key in relations else {}
            for lead in self:
                doc = rows.get(lead.telnyx_intake_recording.call.id)
                lead['telnyx_intake_' + key] = (
                    doc._fields['state'].convert_to_export(doc.state, doc) if doc else False)

    def _open_intake_document(self, key):
        self.ensure_one()
        check_access(self, 'read')
        if not self.fields_get(['telnyx_intake_recording'], attributes=['type']):
            raise AccessError('No accessible document for this intake.')
        rec = self._visible_intake().get(self.id)
        relation = self.env['connect.call']._telnyx_followup_relations().get(key)
        doc = rec and relation and rec.call._telnyx_followup_documents(relation).get(rec.call.id)
        if not doc:
            raise AccessError('No accessible document for this intake.')
        return {'type': 'ir.actions.act_window', 'res_model': doc._name, 'res_id': doc.id,
                'views': [(False, 'form')], 'target': 'current'}

    def action_telnyx_intake_callback(self):
        return self._open_intake_document('callback')

    def action_telnyx_intake_booking(self):
        return self._open_intake_document('booking')


class Assistant(models.Model):
    _inherit = 'connect.telnyx.ai_assistant'

    def _execute_tool(self, tool_name, payload, call_control_id=None):
        # The generic CRM lookup takes the newest match and may post a note
        # immediately. Resolve ambiguity before giving it a voice request.
        if tool_name == 'upsert_crm_lead' and self._crm_tool_available():
            self = self.with_context(telnyx_voice_upsert=VOICE_UPSERT)
            call = self.env['connect.call'].sudo()._telnyx_call_for_sid(call_control_id)
            company = call._telnyx_route_company()
            if call and company and call.telnyx_ai_assistant == self:
                if call.direction == 'incoming' and (
                        (call.telnyx_call_sid and call.telnyx_call_sid != call_control_id)
                        or call.channels.filtered(
                            lambda child: child.parent_channel and child.status in ('in-progress', 'completed'))):
                    return {'ok': False, 'error': 'call_not_found'}
                phone = call.caller if call.direction == 'incoming' else call.called
                if not E164.fullmatch(phone or '') or payload.get('phone') not in (None, '', phone):
                    return {'ok': False, 'error': 'call_not_found'}
                source = self.sudo().with_context({}, allowed_company_ids=[company.id])
                partner, count = source._strict_partner_match(phone, company)
                leads = source.env['crm.lead'].search([
                    ('company_id', '=', company.id), ('active', '=', True),
                    '|', ('stage_id', '=', False), ('stage_id.is_won', '=', False),
                    '|', ('partner_id', '=', False), ('partner_id.company_id', 'in', [False, company.id]),
                    '|', ('phone_normalized', 'in', [phone, phone[1:]]),
                         ('mobile_normalized', 'in', [phone, phone[1:]]),
                ], limit=2)
                if (count > 1 or len(leads) > 1 or (call.lead and call.lead != leads)
                        or (partner and call.partner and partner != call.partner)
                        or (leads.partner_id and (partner or call.partner)
                            and leads.partner_id != (partner or call.partner))):
                    return {'ok': False, 'error': 'company_record_required'}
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
                and (lead.phone_normalized in (phone, phone[1:]) or lead.mobile_normalized in (phone, phone[1:]))):
            call.lead = lead
        return result
