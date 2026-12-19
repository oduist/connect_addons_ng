"""Administrator-driven version selection, web-chat tests and traffic changes."""
import uuid

from odoo import api, fields, models, release
from odoo.exceptions import AccessError, UserError, ValidationError
if release.version_info[0] >= 19:
    from odoo.models import Constraint

from .ai_results import IDENTIFIER


ADMIN = 'connect.group_admin'
VERSION = 'connect.telnyx.ai.version'
TEST = 'connect.telnyx.ai.test'
INTERNAL = object()
PENDING = ('pending', 'starting', 'running')
TERMINAL = ('passed', 'failed', 'error')
RUN_STATES = PENDING + TERMINAL
PROTECTED = {'test_sid', 'run_sid', 'state', 'evaluation', 'deployment', 'request_key'}
SCENARIO = {'name', 'version_id', 'scenario', 'criterion', 'duration_limit'}


def identifier(value):
    if not isinstance(value, str) or not IDENTIFIER.fullmatch(value):
        raise ValidationError('Telnyx did not return a valid identifier.')
    return value


def admin(record):
    record.ensure_one()
    if not record.env.su and not record.env.user.has_group(ADMIN):
        raise AccessError('Only Connect administrators manage assistant tests.')
    record.check_access('write')
    settings = record.env['connect.settings']
    settings._telnyx_check_binding()
    return settings


class Assistant(models.Model):
    _inherit = 'connect.telnyx.ai_assistant'

    def unlink(self):
        # Check before the parent can issue a remote DELETE.
        if self.env[TEST].sudo().search_count([('version_id.assistant_id', 'in', self.ids)], limit=1):
            raise UserError('Remove the associated version tests before deleting this assistant.')
        return super().unlink()

    def _version_catalog(self):
        settings = admin(self)
        sid = identifier(self.sid)
        response = settings._telnyx_api_request('GET', 'ai/assistants/%s/versions' % sid)
        versions = self._unwrap(response)
        if not isinstance(versions, list):
            raise ValidationError('Unexpected Telnyx version catalog.')
        catalog = {}
        for v in versions:
            if not isinstance(v, dict) or v.get('id') != sid:
                raise ValidationError('Unexpected assistant in the version catalog.')
            key = identifier(v.get('version_id'))
            if key in catalog:
                raise ValidationError('Telnyx returned a duplicate assistant version.')
            voice = v.get('voice_settings') or {}
            if not isinstance(voice, dict) or not all(isinstance(item or '', str) for item in
                    (v.get('version_name'), v.get('model'), voice.get('voice'))):
                raise ValidationError('Unexpected version metadata.')
            catalog[key] = {
                'name': (v.get('version_name') or key)[:150],
                'model_name': (v.get('model') or '')[:150],
                'voice': (voice.get('voice') or '')[:150],
            }
        return catalog

    def action_refresh_versions(self):
        catalog = self._version_catalog()
        versions = self.env[VERSION].with_context(active_test=False, telnyx_release=INTERNAL)
        current = versions.search([('assistant_id', '=', self.id)])
        for row in current:
            data = catalog.pop(row.sid, None) if row.assistant_sid == self.sid else None
            if data:
                row.write(dict(data, active=True))
            elif row.active:
                row.active = False
        for key, values in catalog.items():
            versions.create(dict(values, assistant_id=self.id, assistant_sid=self.sid, sid=key))
        return {
            'type': 'ir.actions.act_window', 'name': 'Assistant Versions',
            'res_model': VERSION, 'view_mode': 'list,form',
            'domain': [('assistant_id', '=', self.id)],
        }


class AIVersion(models.Model):
    _name = VERSION
    _description = 'Telnyx assistant version'
    _order = 'sid desc'

    assistant_id = fields.Many2one('connect.telnyx.ai_assistant', required=True, index=True, ondelete='cascade')
    assistant_sid = fields.Char(required=True, readonly=True)
    sid = fields.Char('Version ID', required=True, readonly=True)
    name = fields.Char(required=True, readonly=True)
    model_name = fields.Char('Model', readonly=True)
    voice = fields.Char(readonly=True)
    active = fields.Boolean(default=True)
    test_ids = fields.One2many(TEST, 'version_id', readonly=True)

    if release.version_info[0] >= 19:
        _single_version = Constraint('UNIQUE(assistant_id, assistant_sid, sid)', 'This version already exists.')
    else:
        _sql_constraints = [('single_version', 'UNIQUE(assistant_id, assistant_sid, sid)', 'This version already exists.')]

    @api.depends('name', 'assistant_id.name', 'sid')
    def _compute_display_name(self):
        for rec in self:
            rec.display_name = '%s · %s' % (rec.assistant_id.name, rec.sid)

    @api.model_create_multi
    def create(self, vals_list):
        if self.env.context.get('telnyx_release') is not INTERNAL:
            raise AccessError('Refresh versions on the assistant to import the catalog.')
        return super().create(vals_list)

    def write(self, vals):
        if self.env.context.get('telnyx_release') is not INTERNAL:
            raise AccessError('Version metadata is maintained by Telnyx.')
        return super().write(vals)

    def action_new_test(self):
        admin(self)
        return {'type': 'ir.actions.act_window', 'name': 'Test assistant version',
                'res_model': TEST, 'view_mode': 'form', 'context': {'default_version_id': self.id}}


class AITest(models.Model):
    _name = TEST
    _description = 'Telnyx assistant test'
    _order = 'id desc'

    name = fields.Char(required=True, size=255)
    version_id = fields.Many2one(VERSION, required=True, ondelete='restrict', index=True)
    assistant_id = fields.Many2one(related='version_id.assistant_id')
    scenario = fields.Text(required=True, help='Instructions for the simulated customer. Use fictional data.')
    criterion = fields.Text(required=True, help='What must the assistant accomplish for this test to pass?')
    duration_limit = fields.Integer('Time limit (seconds)', default=90, required=True)
    request_key = fields.Char(default=lambda self: uuid.uuid4().hex, readonly=True, copy=False)
    test_sid = fields.Char('Telnyx test ID', readonly=True, copy=False)
    run_sid = fields.Char('Telnyx run ID', readonly=True, copy=False)
    state = fields.Selection([('draft', 'Draft')] + [(s, s.capitalize()) for s in RUN_STATES],
                             default='draft', required=True, readonly=True, copy=False)
    evaluation = fields.Text(readonly=True, copy=False)
    traffic = fields.Integer('Candidate traffic (%)', default=5)
    deployment = fields.Json(readonly=True, copy=False)

    @api.constrains('name', 'scenario', 'criterion', 'duration_limit', 'traffic')
    def _check_scenario(self):
        for row in self:
            if not (row.name.strip() and 1 <= len(row.scenario.strip()) <= 5000
                    and 1 <= len(row.criterion.strip()) <= 1000 and 1 <= row.duration_limit <= 600
                    and 1 <= row.traffic <= 99):
                raise ValidationError('Enter a scenario, a criterion, 1–600 seconds and 1–99% traffic.')

    @api.model_create_multi
    def create(self, vals_list):
        rows = super().create(vals_list)
        for row in rows:
            if row.state != 'draft' or row.test_sid or row.run_sid or row.evaluation or row.deployment:
                raise AccessError('Test results come from Telnyx.')
            row.with_context(telnyx_release=INTERNAL).request_key = uuid.uuid4().hex
        return rows

    def write(self, vals):
        if self.env.context.get('telnyx_release') is not INTERNAL:
            if (PROTECTED.intersection(vals) or (SCENARIO.intersection(vals) and any(self.mapped('test_sid')))
                    or ('traffic' in vals and any(self.mapped('deployment')))):
                raise AccessError('Duplicate the test to change a published scenario or its target.')
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _check_in_use(self):
        if any(row.deployment or row.state in PENDING for row in self):
            raise UserError('Keep this test while its run or rollout is active.')

    def _lock(self):
        settings = admin(self)
        self.flush_recordset()
        self.env.cr.execute('SELECT id FROM connect_telnyx_ai_test WHERE id=%s FOR UPDATE', [self.id])
        if not self.env.cr.fetchone():
            raise UserError('This test no longer exists.')
        self.invalidate_recordset()
        if self.version_id.assistant_sid != self.assistant_id.sid:
            raise ValidationError('The linked assistant has changed. Refresh its versions.')
        return settings

    def _record_run(self, data):
        if (not isinstance(data, dict) or data.get('test_id') != self.test_sid
                or data.get('status') not in RUN_STATES
                or (self.run_sid and self.run_sid != data.get('run_id'))):
            raise ValidationError('Unexpected Telnyx test result.')
        details = data.get('detail_status') or []
        lines = ['%s — %s' % (d.get('name', ''), d['status']) for d in details
                 if isinstance(d, dict) and d.get('status') in RUN_STATES]
        self.with_context(telnyx_release=INTERNAL).write({
            'run_sid': identifier(data.get('run_id')), 'state': data['status'],
            'evaluation': '\n'.join(lines)[:2000],
        })

    def action_run(self):
        settings = self._lock()
        version = self.version_id
        if self.run_sid or self.state != 'draft':
            raise UserError('This test was already started. Duplicate it to run it again.')
        if not version.active or version.sid not in self.assistant_id._version_catalog():
            raise UserError('This version is no longer available. Refresh the assistant versions.')
        template = settings._telnyx_api_request('POST', 'ai/assistants/tests', payload={
            'name': self.name, 'instructions': self.scenario, 'telnyx_conversation_channel': 'web_chat',
            'destination': version.assistant_sid, 'max_duration_seconds': self.duration_limit,
            'rubric': [{'name': 'Expected outcome', 'criteria': self.criterion}],
        }, idempotency_key='test-' + self.request_key)
        template = self.assistant_id._unwrap(template)
        if (not isinstance(template, dict) or template.get('destination') != version.assistant_sid
                or template.get('telnyx_conversation_channel') != 'web_chat'):
            raise ValidationError('Unexpected target for the Telnyx test.')
        self.with_context(telnyx_release=INTERNAL).test_sid = identifier(template.get('test_id'))
        run = settings._telnyx_api_request('POST', 'ai/assistants/tests/%s/runs' % self.test_sid,
            payload={'destination_version_id': version.sid}, idempotency_key='run-' + self.request_key)
        self._record_run(self.assistant_id._unwrap(run))
        return True

    def action_refresh_run(self):
        settings = self._lock()
        if not self.run_sid:
            raise UserError('Run the test first.')
        result = settings._telnyx_api_request(
            'GET', 'ai/assistants/tests/%s/runs/%s' % (identifier(self.test_sid), identifier(self.run_sid)))
        result = self.assistant_id._unwrap(result)
        if self.state in TERMINAL and (not isinstance(result, dict) or result.get('status') != self.state):
            raise ValidationError('The provider returned a different final status. Check the Telnyx portal.')
        self._record_run(result)
        return True

    def _traffic_path(self):
        return 'ai/assistants/%s/canary-deploys' % identifier(self.version_id.assistant_sid)

    def _expected_rules(self):
        return [{'match': [], 'serve': {'rollout': [{'version_id': self.version_id.sid, 'weight': self.traffic}]}}]

    def _owned_deployment(self, response):
        data = self.assistant_id._unwrap(response)
        if (not isinstance(data, dict) or data.get('assistant_id') != self.version_id.assistant_sid
                or data.get('rules') != self._expected_rules() or not data.get('updated_at')):
            raise UserError('Traffic settings differ from this test. Review the Telnyx portal.')
        return {'assistant': data['assistant_id'], 'rules': data['rules'], 'updated_at': data['updated_at']}

    def action_start_rollout(self):
        settings = self._lock()
        if self.deployment or self.state != 'passed' or not self.run_sid:
            raise UserError('A passed test and no active rollout are required.')
        if self.version_id.sid == self.assistant_id.version_id:
            raise UserError('Select a candidate version different from the current main version.')
        if not self.version_id.active or self.version_id.sid not in self.assistant_id._version_catalog():
            raise UserError('Refresh available versions before routing calls.')
        path = self._traffic_path()
        if settings._telnyx_api_request('GET', path, allow_missing=True) is not None:
            raise UserError('This assistant already has traffic rules. Manage them in the Telnyx portal.')
        response = settings._telnyx_api_request('POST', path, payload={'rules': self._expected_rules()},
                                                idempotency_key='rollout-' + self.request_key)
        self.with_context(telnyx_release=INTERNAL).deployment = self._owned_deployment(response)
        return True

    def action_stop_rollout(self):
        settings = self._lock()
        if not self.deployment:
            raise UserError('This test has no active rollout.')
        path = self._traffic_path()
        current = self._owned_deployment(settings._telnyx_api_request('GET', path))
        if current != self.deployment:
            raise UserError('The rollout was changed outside this test. Review the Telnyx portal.')
        settings._telnyx_api_request('DELETE', path)
        self.with_context(telnyx_release=INTERNAL).write({'deployment': False, 'request_key': uuid.uuid4().hex})
        return True
