"""Optional structured intake and voice quality, independent of free-text summaries."""
from odoo import _ as translate
from odoo.addons.connect.compat import check_access, filtered_access, has_access
from datetime import timedelta
import logging

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError

from .utils import callback_url, has_errors
from .ai_results import IDENTIFIER, INTAKE, INTAKE_SCHEMA, QUALITY_FIELDS, quality_values
from .analysis import INTERNAL

_logger = logging.getLogger(__name__)
ADMIN = 'connect.group_admin'


class Settings(models.Model):
    _inherit = 'connect.settings'

    telnyx_intake_insight_id = fields.Char(groups=ADMIN, copy=False, readonly=True)
    telnyx_intake_group_id = fields.Char(groups=ADMIN, copy=False, readonly=True)


class Assistant(models.Model):
    _inherit = 'connect.telnyx.ai_assistant'

    structured_intake = fields.Boolean('Structured intake', groups=ADMIN, copy=False,
        help='Ask Telnyx to extract confirmed details after a call. Additional AI charges may apply.')
    collect_quality = fields.Boolean('Collect voice AI quality', groups=ADMIN, copy=False,
        help='Fetch the quality report for completed calls during conversation synchronization.')

    def _ensure_intake_group(self):
        self.ensure_one()
        settings = self.env['connect.settings'].sudo()
        group = settings.get_param('telnyx_intake_group_id')
        template = settings.get_param('telnyx_intake_insight_id')
        if group and template:
            return group
        self._ensure_summary_group()
        if not template:
            result = self._unwrap(settings._telnyx_api_request('POST', 'ai/conversations/insights', payload={
                'name': 'Odoo Connect Intake',
                'instructions': 'Extract only confirmed facts from this call. Omit unknown values. '
                                'Never include credentials, card numbers or medical details.',
                'json_schema': INTAKE_SCHEMA,
            }))
            template = self._created_resource_id(result)
        if not group:
            result = self._unwrap(settings._telnyx_api_request('POST', 'ai/conversations/insight-groups', payload={
                'name': 'Odoo Connect Summary and Intake',
                'description': 'Summary and confirmed facts for opted-in assistants.',
                'webhook': callback_url(settings.get_param('api_url'), 'telnyx/webhook/assistant/insights'),
            }))
            group = self._created_resource_id(result)
        for item in (settings.get_param('telnyx_ai_summary_insight_id'), template):
            self._unwrap(settings._telnyx_api_request(
                'POST', 'ai/conversations/insight-groups/%s/insights/%s/assign' % (group, item)))
        settings.set_param('telnyx_intake_insight_id', template)
        settings.set_param('telnyx_intake_group_id', group)
        return group


class AIRecording(models.Model):
    _inherit = 'connect.recording'

    telnyx_intake = fields.Json(readonly=True, copy=False)
    telnyx_topic = fields.Char('Topic', compute='_intake_fields')
    telnyx_product = fields.Char('Product or service', compute='_intake_fields')
    telnyx_quantity = fields.Integer('Units requested', compute='_intake_fields')
    telnyx_requested_date = fields.Date('Requested date', compute='_intake_fields')
    telnyx_outcome = fields.Char('Conversation outcome', compute='_intake_fields')
    telnyx_next_step = fields.Char('Agreed next step', compute='_intake_fields')

    @api.depends('telnyx_intake')
    def _intake_fields(self):
        for rec in self:
            for key in INTAKE:
                rec['telnyx_' + key] = (rec.telnyx_intake or {}).get(key) or False

    def _apply_telnyx_intake(self, intake):
        self.ensure_one()
        if intake and self.telnyx_intake != intake:
            self.with_context(telnyx_analysis_internal=INTERNAL).write({'telnyx_intake': intake})


class AIReport(models.Model):
    _inherit = 'connect.call'

    telnyx_quality_at = fields.Datetime('Quality received', readonly=True, copy=False, index='btree_not_null')
    telnyx_quality_attempt = fields.Datetime(readonly=True, copy=False, groups=ADMIN)
    telnyx_quality_present = fields.Json(readonly=True, copy=False)
    telnyx_ai_version = fields.Char('Assistant version', readonly=True, copy=False)
    telnyx_ai_end_reason = fields.Char('AI end reason', readonly=True, copy=False)
    telnyx_first_speech_ms = fields.Integer('First speech (ms)', group_operator='avg', readonly=True, copy=False)
    telnyx_latency_p50 = fields.Integer('Median response (ms)', group_operator='avg', readonly=True, copy=False)
    telnyx_latency_p95 = fields.Integer('P95 response (ms)', group_operator='avg', readonly=True, copy=False)
    telnyx_user_turns = fields.Integer('Caller turns', readonly=True, copy=False)
    telnyx_assistant_turns = fields.Integer('Assistant turns', readonly=True, copy=False)
    telnyx_silence_timeouts = fields.Integer('Silence timeouts', readonly=True, copy=False)
    telnyx_ai_errors = fields.Integer('AI errors', readonly=True, copy=False)
    telnyx_ai_loop = fields.Selection([('yes', 'Yes'), ('no', 'No'), ('unknown', 'Unknown')],
                                      string='Loop detected', readonly=True, copy=False)
    telnyx_ai_task = fields.Selection([('success', 'Succeeded'), ('failure', 'Failed'), ('unknown', 'Unknown')],
                                      string='Task result', readonly=True, copy=False)
    telnyx_ai_failures = fields.Char('Provider failures', readonly=True, copy=False)
    telnyx_quality_assistant = fields.Char('Assistant', compute='_quality_labels')
    telnyx_quality_ending = fields.Char('Call ending', compute='_quality_labels')
    telnyx_report_callback_ids = fields.One2many(
        'connect.telnyx.callback', 'source_call_id', readonly=True, copy=False, groups=ADMIN)
    telnyx_quality_callback = fields.Selection(
        [('open', 'Open'), ('closed', 'Closed')], string='Callback',
        compute='_quality_callback_state', compute_sudo=False, groups='connect.group_user',
        help='Current status of a callback you can access from this call. A blank is inconclusive.')

    telnyx_first_speech_ms_missing = fields.Boolean(compute='_compute_missing_metrics')
    telnyx_latency_p50_missing = fields.Boolean(compute='_compute_missing_metrics')
    telnyx_latency_p95_missing = fields.Boolean(compute='_compute_missing_metrics')
    telnyx_ai_errors_missing = fields.Boolean(compute='_compute_missing_metrics')
    telnyx_silence_timeouts_missing = fields.Boolean(compute='_compute_missing_metrics')
    telnyx_user_turns_missing = fields.Boolean(compute='_compute_missing_metrics')
    telnyx_assistant_turns_missing = fields.Boolean(compute='_compute_missing_metrics')

    @api.depends('telnyx_quality_present')
    def _compute_missing_metrics(self):
        for row in self:
            row.telnyx_first_speech_ms_missing = 'telnyx_first_speech_ms' not in (row.telnyx_quality_present or [])
            row.telnyx_latency_p50_missing = 'telnyx_latency_p50' not in (row.telnyx_quality_present or [])
            row.telnyx_latency_p95_missing = 'telnyx_latency_p95' not in (row.telnyx_quality_present or [])
            row.telnyx_ai_errors_missing = 'telnyx_ai_errors' not in (row.telnyx_quality_present or [])
            row.telnyx_silence_timeouts_missing = 'telnyx_silence_timeouts' not in (row.telnyx_quality_present or [])
            row.telnyx_user_turns_missing = 'telnyx_user_turns' not in (row.telnyx_quality_present or [])
            row.telnyx_assistant_turns_missing = 'telnyx_assistant_turns' not in (row.telnyx_quality_present or [])

    @api.model
    def _telnyx_followup_relations(self):
        return {'callback': 'telnyx_report_callback_ids'}

    def _telnyx_followup_documents(self, relation, *, require_quality=False):
        """Resolve the protected source link, then check both records as the reader."""
        calls = filtered_access(self, 'read')
        if require_quality:
            calls = calls.filtered('telnyx_quality_at')
        if not calls:
            return {}
        candidates = calls.sudo().mapped(relation)
        readable = filtered_access(candidates.with_env(self.env), 'read')
        matches = {}
        for document in readable:
            call = document.sudo().source_call_id
            if (call in calls and document.company_id in self.env.companies
                    and document.company_id == call._telnyx_route_company()):
                matches[call.id] = document
        return matches

    def _quality_documents(self, relation):
        return self._telnyx_followup_documents(relation, require_quality=True)

    def _open_quality_document(self, relation):
        self.ensure_one()
        document = self._quality_documents(relation).get(self.id)
        if not document:
            raise AccessError('No accessible document for this report.')
        return {'type': 'ir.actions.act_window', 'res_model': document._name,
                'res_id': document.id, 'views': [(False, 'form')], 'target': 'current'}

    @api.depends_context('uid', 'company', 'allowed_company_ids')
    @api.depends('telnyx_quality_at', 'routing_company_id', 'telnyx_report_callback_ids.user_id',
                 'telnyx_report_callback_ids.company_id', 'telnyx_report_callback_ids.state')
    def _quality_callback_state(self):
        rows = self._quality_documents('telnyx_report_callback_ids')
        for call in self:
            call.telnyx_quality_callback = rows[call.id].state if call.id in rows else False

    def action_telnyx_quality_callback(self):
        return self._open_quality_document('telnyx_report_callback_ids')

    @api.depends('telnyx_ai_assistant.name', 'telnyx_ai_end_reason', 'telnyx_quality_at', 'telnyx_ai_handoff')
    @api.depends_context('lang', 'uid')
    def _quality_labels(self):
        labels = {
            'error': translate('Error'), 'timeout': translate('Timeout'),
            'transfer': translate('Transferred'), 'assistant_hangup': translate('Assistant hung up'),
            'user_hangup': translate('Caller hung up'), 'other': translate('Other'),
        }
        for call in self:
            agent = call.telnyx_ai_assistant
            call.telnyx_quality_assistant = (agent.display_name if agent and has_access(agent, 'read')
                                              else translate('Unlinked') if call.telnyx_quality_at else False)
            if call.telnyx_ai_handoff:
                call.telnyx_quality_assistant = translate(
                    'AI handoff · %s', call.telnyx_quality_assistant or translate('Unlinked'))
            call.telnyx_quality_ending = labels.get(call.telnyx_ai_end_reason, call.telnyx_ai_end_reason)

    @api.model_create_multi
    def create(self, vals_list):
        if not self.env.su and (any(QUALITY_FIELDS.intersection(vals) for vals in vals_list)
                                or any('default_' + key in self.env.context for key in QUALITY_FIELDS)):
            raise AccessError('Only Telnyx synchronization can set quality measurements.')
        return super().create(vals_list)

    def write(self, vals):
        if not self.env.su and QUALITY_FIELDS.intersection(vals):
            raise AccessError('Only Telnyx synchronization can set quality measurements.')
        return super().write(vals)

    def action_telnyx_load_quality(self):
        """Recover one verified report, including calls made by a retired test assistant."""
        self.ensure_one()
        if not (self.env.su or self.env.user.has_group(ADMIN)):
            raise AccessError('Only Connect administrators can retrieve a historical AI report.')
        check_access(self, 'write')
        call = self.with_context({}, allowed_company_ids=self.env.companies.ids).sudo()
        call.flush_recordset()
        call.env.cr.execute('SELECT id FROM connect_call WHERE id = %s FOR UPDATE', [call.id])
        call.invalidate_recordset()
        if call.telnyx_quality_at:
            return {'type': 'ir.actions.client', 'tag': 'reload'}
        conversation = call.telnyx_ai_conversation_id
        assistant = call.telnyx_ai_assistant
        if (not call.telnyx_logged or not call._telnyx_ai_line_completed()
                or not conversation or not IDENTIFIER.fullmatch(conversation)
                or assistant and not assistant.collect_quality):
            raise UserError('Select a completed Telnyx conversation and check its quality settings.')
        settings = call.env['connect.settings']
        settings._telnyx_check_binding()
        path = 'ai/conversations/' + conversation
        problem = 'Could not verify the conversation, call channel, assistant and version for this report.'

        def read(endpoint):
            try:
                body = settings._telnyx_api_request('GET', endpoint, timeout=6)
            except UserError:
                raise UserError('Telnyx did not return this report. Check availability and permissions.') from None
            data = body.get('data', body) if isinstance(body, dict) else None
            if not isinstance(data, dict) or has_errors(body):
                raise UserError(problem)
            return data

        remote = read(path)
        meta = remote.get('metadata')
        if remote.get('id') != conversation or not isinstance(meta, dict):
            raise UserError(problem)
        sid = meta.get('call_control_id')
        agent = meta.get('assistant_id')
        version = meta.get('assistant_version_id')
        if isinstance(agent, list) or call.telnyx_ai_handoff:
            target = call._telnyx_handoff_target(remote)
            if not target:
                raise UserError(problem)
            if not call.telnyx_ai_handoff:
                raise UserError('Synchronize this AI handoff before retrieving its quality report.')
            agent = target.sid
        elif assistant and assistant.sid != agent:
            raise UserError(problem)
        if (not isinstance(sid, str) or not 1 <= len(sid) <= 512
                or not all(isinstance(v, str) and IDENTIFIER.fullmatch(v) for v in (agent, version))
                or call._telnyx_find_ai_call(remote) != call):
            raise UserError(problem)
        channels = call.env['connect.channel'].search([('sid', '=', sid)], limit=2)
        if len(channels) != 1 or channels.call != call or channels.status != 'completed':
            raise UserError(problem)
        report = read(path + '/quality')
        values = quality_values(report, conversation, agent)
        if not values or report.get('assistant_version_id') != version:
            raise UserError(problem)
        call.write(values)
        return {'type': 'ir.actions.client', 'tag': 'reload'}

    def _telnyx_read_quality(self, remote=None):
        self.ensure_one()
        call = self.sudo()
        assistant = call.telnyx_ai_assistant
        conversation = call.telnyx_ai_conversation_id
        if (not call._telnyx_ai_line_completed() or not assistant.collect_quality or call.telnyx_quality_at or not conversation
                or not IDENTIFIER.fullmatch(conversation)
                or (call.telnyx_quality_attempt and call.telnyx_quality_attempt >
                    fields.Datetime.now() - timedelta(minutes=15))):
            return False
        target = False
        if call.telnyx_ai_handoff or isinstance(((remote or {}).get('metadata') or {}).get('assistant_id'), list):
            target = remote and call._telnyx_handoff_target(remote)
            if not target or not call.telnyx_ai_handoff:
                return False
        call.telnyx_quality_attempt = fields.Datetime.now()
        try:
            response = self.env['connect.settings']._telnyx_api_request(
                'GET', 'ai/conversations/%s/quality' % conversation, timeout=5)
        except UserError:
            _logger.info('No Telnyx quality record yet for call %s', call.id)
            return False
        data = response.get('data', response) if isinstance(response, dict) else None
        if not isinstance(data, dict) or has_errors(response):
            return False
        values = quality_values(data, conversation, target.sid if target else assistant.sid)
        metadata = (remote or {}).get('metadata') or {}
        expected = target.version_id if target else metadata.get('assistant_version_id')
        if not values or (expected is not None and data.get('assistant_version_id') != expected):
            return False
        call.write(values)
        return True
