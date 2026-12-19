"""Optional structured intake and voice quality, independent of free-text summaries."""
from datetime import date, timedelta
import json
import logging
import re
from urllib.parse import urljoin

from odoo import api, fields, models
from odoo.exceptions import AccessError, ValidationError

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
            template = result.get('id')
            if not template:
                raise ValidationError('Telnyx did not return an intake template ID.')
        if not group:
            result = self._unwrap(settings._telnyx_api_request('POST', 'ai/conversations/insight-groups', payload={
                'name': 'Odoo Connect Summary and Intake',
                'description': 'Summary and confirmed facts for opted-in assistants.',
                'webhook': urljoin(settings.get_param('api_url'), 'telnyx/webhook/assistant/insights'),
            }))
            group = result.get('id')
            if not group:
                raise ValidationError('Telnyx did not return an intake group ID.')
        for item in (settings.get_param('telnyx_ai_summary_insight_id'), template):
            settings._telnyx_api_request('POST', 'ai/conversations/insight-groups/%s/insights/%s/assign'
                                         % (group, item))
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
    telnyx_first_speech_ms = fields.Integer('First speech (ms)', aggregator='avg', readonly=True, copy=False)
    telnyx_latency_p50 = fields.Integer('Median response (ms)', aggregator='avg', readonly=True, copy=False)
    telnyx_latency_p95 = fields.Integer('P95 response (ms)', aggregator='avg', readonly=True, copy=False)
    telnyx_user_turns = fields.Integer('Caller turns', readonly=True, copy=False)
    telnyx_assistant_turns = fields.Integer('Assistant turns', readonly=True, copy=False)
    telnyx_silence_timeouts = fields.Integer('Silence timeouts', readonly=True, copy=False)
    telnyx_ai_errors = fields.Integer('AI errors', readonly=True, copy=False)
    telnyx_ai_loop = fields.Selection([('yes', 'Yes'), ('no', 'No'), ('unknown', 'Unknown')],
                                      string='Loop detected', readonly=True, copy=False)
    telnyx_ai_task = fields.Selection([('success', 'Succeeded'), ('failure', 'Failed'), ('unknown', 'Unknown')],
                                      string='Task result', readonly=True, copy=False)
    telnyx_ai_failures = fields.Char('Provider failures', readonly=True, copy=False)

    @api.model_create_multi
    def create(self, vals_list):
        if not self.env.su and any(QUALITY_FIELDS.intersection(vals) for vals in vals_list):
            raise AccessError('Only Telnyx synchronization can set quality measurements.')
        return super().create(vals_list)

    def write(self, vals):
        if not self.env.su and QUALITY_FIELDS.intersection(vals):
            raise AccessError('Only Telnyx synchronization can set quality measurements.')
        return super().write(vals)

    def _telnyx_read_quality(self):
        self.ensure_one()
        call = self.sudo()
        assistant = call.telnyx_ai_assistant
        conversation = call.telnyx_ai_conversation_id
        if (not assistant.collect_quality or call.telnyx_quality_at or not conversation
                or not IDENTIFIER.fullmatch(conversation)
                or (call.telnyx_quality_attempt and call.telnyx_quality_attempt >
                    fields.Datetime.now() - timedelta(minutes=15))):
            return False
        call.telnyx_quality_attempt = fields.Datetime.now()
        try:
            response = self.env['connect.settings']._telnyx_api_request(
                'GET', 'ai/conversations/%s/quality' % conversation, timeout=5)
        except ValidationError:
            _logger.info('No Telnyx quality record yet for call %s', call.id)
            return False
        data = response.get('data', response) if isinstance(response, dict) else None
        values = quality_values(data, conversation, assistant.sid)
        if not values:
            return False
        call.write(values)
        return True
