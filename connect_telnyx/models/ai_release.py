"""Administrator-driven version selection, web-chat tests and traffic changes."""
from odoo import _ as translate
from odoo.addons.connect.compat import check_access
import json
import logging
import uuid

from odoo import api, fields, models, release, tools
from odoo.exceptions import AccessError, UserError, ValidationError
if release.version_info[0] >= 19:
    from odoo.models import Constraint

from .ai_results import IDENTIFIER
from .utils import complete_page, has_errors


_logger = logging.getLogger(__name__)
ADMIN = 'connect.group_admin'
VERSION = 'connect.telnyx.ai.version'
TEST = 'connect.telnyx.ai.test'
INTERNAL = object()
PENDING = ('pending', 'starting', 'running')
TERMINAL = ('passed', 'failed', 'error')
RUN_STATES = PENDING + TERMINAL
PROTECTED = {'test_sid', 'run_sid', 'state', 'evaluation', 'deployment', 'request_key',
             'version_stamp', 'history_only'}
SCENARIO = {'name', 'version_id', 'scenario', 'criterion', 'duration_limit'}


def _release_data(response):
    data = response.get('data', response) if isinstance(response, dict) else response
    if not isinstance(response, list) and has_errors(response):
        raise ValidationError('Telnyx reported a release error. Check the result in Telnyx.')
    return data


def identifier(value):
    if not isinstance(value, str) or not IDENTIFIER.fullmatch(value):
        raise ValidationError('Telnyx did not return a valid identifier.')
    return value


def admin(record):
    record.ensure_one()
    if not record.env.su and not record.env.user.has_group(ADMIN):
        raise AccessError('Only Connect administrators manage assistant tests.')
    check_access(record, 'write')
    settings = record.env['connect.settings']
    settings._telnyx_check_binding()
    return settings


def _single_version(payload):
    """A single approved configuration serves live messaging and sensitive voice routes."""
    features = payload.get('enabled_features') or []
    phone = payload.get('telephony_settings') or {}
    tools_list = payload.get('tools') or []
    if (not isinstance(features, list) or 'messaging' in features
            or not isinstance(phone, dict) or not isinstance(tools_list, list)):
        return True
    recording = phone.get('recording_settings') or {}
    if not isinstance(recording, dict) or recording.get('redaction'):
        return True
    for tool in tools_list:
        if not isinstance(tool, dict):
            return True
        # Older keypad versions use a webhook instead of a native transfer.
        # A traffic split would suppress their per-call employee choices.
        if tool.get('type') == 'webhook':
            webhook = tool.get('webhook')
            if isinstance(webhook, dict) and webhook.get('name') == 'request_employee':
                return True
        if tool.get('type') != 'transfer':
            continue
        transfer = tool.get('transfer')
        if not isinstance(transfer, dict):
            return True
        acceptance = transfer.get('warm_transfer_acceptance') or {}
        if not isinstance(acceptance, dict) or acceptance.get('enabled') or acceptance.get('require_acceptance'):
            return True
    return False


class Assistant(models.Model):
    _inherit = 'connect.telnyx.ai_assistant'

    def unlink(self):
        # Check before the parent can issue a remote DELETE.
        if self.env[TEST].sudo().search_count([('version_id.assistant_id', 'in', self.ids)], limit=1):
            raise UserError('Remove the associated version tests before deleting this assistant.')
        return super().unlink()

    def _version_catalog(self, fingerprint=None):
        settings = admin(self)
        sid = identifier(self.sid)
        response = settings._telnyx_api_request('GET', 'ai/assistants/%s/versions' % sid)
        versions = _release_data(response)
        if not isinstance(versions, list) or not complete_page(response, versions):
            raise ValidationError('Unexpected Telnyx version catalog.')
        catalog = {}
        for position, v in enumerate(versions, 1):
            if has_errors(v) or v.get('id') != sid:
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
                'catalog_position': position,
            }
            if fingerprint:
                catalog[key]['single_version'] = _single_version(v)
            if key == fingerprint:
                # The provider can edit an existing version. Never persist its raw tools.
                catalog[key]['stamp'] = tools.hmac(self.sudo().env, 'connect.telnyx.test.version', (
                    settings._telnyx_installation_key(),
                    json.dumps(v, sort_keys=True, separators=(',', ':'), allow_nan=False)))
        return catalog

    def _lock_release(self):
        self.ensure_one()
        check_access(self, 'write')
        self.flush_recordset()
        self.env.cr.execute('SELECT id FROM connect_telnyx_ai_assistant WHERE id=%s FOR UPDATE', [self.id])
        if not self.env.cr.fetchone():
            raise UserError('This assistant no longer exists.')
        self.invalidate_recordset()

    def _release_main(self, catalog, *, rollout=False):
        settings = admin(self)
        sid = identifier(self.sid)
        main = _release_data(settings._telnyx_api_request(
            'GET', 'ai/assistants/%s' % sid, params={'fetch_dynamic_variables_from_webhook': 'false'}))
        if (not isinstance(main, dict) or main.get('id') != sid
                or identifier(main.get('version_id')) not in catalog):
            raise ValidationError('The main version does not match the catalog. Refresh versions.')
        if rollout and _single_version(main):
            raise UserError('The deployed assistant requires a single version. Check messaging, transfers and redaction.')
        return main['version_id']

    def action_refresh_versions(self):
        catalog = self._version_catalog()
        if catalog:
            main = self._release_main(catalog)
            for key, data in catalog.items():
                data['is_main'] = key == main
        versions = self.env[VERSION].with_context(active_test=False, telnyx_release=INTERNAL)
        current = versions.search([('assistant_id', '=', self.id)])
        for row in current:
            data = catalog.pop(row.sid, None) if row.assistant_sid == self.sid else None
            if data:
                row.write(dict(data, active=True))
            elif row.active or row.is_main:
                row.write({'active': False, 'is_main': False})
        for key, values in catalog.items():
            versions.create(dict(values, assistant_id=self.id, assistant_sid=self.sid, sid=key))
        return {
            'type': 'ir.actions.act_window', 'name': 'Assistant Versions',
            'res_model': VERSION, 'view_mode': 'tree,form',
            'domain': [('assistant_id', '=', self.id)],
        }


class AIVersion(models.Model):
    _name = VERSION
    _description = 'Telnyx assistant version'
    _order = 'assistant_id, catalog_position, id desc'

    assistant_id = fields.Many2one('connect.telnyx.ai_assistant', required=True, index=True, ondelete='cascade')
    assistant_sid = fields.Char(required=True, readonly=True)
    sid = fields.Char('Version ID', required=True, readonly=True)
    name = fields.Char(required=True, readonly=True)
    model_name = fields.Char('Model', readonly=True)
    voice = fields.Char(readonly=True)
    catalog_position = fields.Integer(readonly=True)
    is_main = fields.Boolean('Main version', readonly=True)
    active = fields.Boolean(default=True)
    test_ids = fields.One2many(TEST, 'version_id', readonly=True)

    if release.version_info[0] >= 19:
        _single_version = Constraint('UNIQUE(assistant_id, assistant_sid, sid)', 'This version already exists.')
    else:
        _sql_constraints = [('single_version', 'UNIQUE(assistant_id, assistant_sid, sid)', 'This version already exists.')]

    def name_get(self):
        return [(row.id, row.display_name) for row in self]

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

    def action_compare_quality(self):
        self.ensure_one()
        check_access(self, 'read')
        if not self.env.su and not self.env.user.has_group(ADMIN):
            raise AccessError('Only Connect administrators compare assistant versions.')
        main = self.search([('assistant_id', '=', self.assistant_id.id),
                            ('assistant_sid', '=', self.assistant_sid),
                            ('active', '=', True), ('is_main', '=', True)], limit=2)
        if self.assistant_id.sid != self.assistant_sid or len(main) != 1:
            raise UserError('Refresh the version catalog before comparing quality.')
        action = self.env['ir.actions.actions']._for_xml_id('connect_telnyx.action_telnyx_quality')
        action.update({
            'name': translate('Call quality · %s', self.assistant_id.name),
            'domain': [('telnyx_quality_at', '!=', False), ('telnyx_ai_assistant', '=', self.assistant_id.id),
                       ('telnyx_ai_handoff', '=', False),
                       ('telnyx_ai_version', 'in', (main | self).mapped('sid'))],
            'context': {'search_default_version': 1},
        })
        return action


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
    state = fields.Selection([('draft', 'Draft'), ('review', 'Check in Telnyx'),
                              ('unverified', 'Closed without a result')] + [(s, s.capitalize()) for s in RUN_STATES],
                             default='draft', required=True, readonly=True, copy=False)
    version_stamp = fields.Char(readonly=True, copy=False)
    history_only = fields.Boolean('Recovered from history', readonly=True, copy=False)
    rollout_eligible = fields.Boolean(compute='_compute_rollout_eligible')
    evaluation = fields.Text(readonly=True, copy=False)
    traffic = fields.Integer('Candidate traffic (%)', default=5)
    deployment = fields.Json(readonly=True, copy=False)

    @api.depends('state', 'run_sid', 'version_stamp', 'history_only', 'deployment')
    def _compute_rollout_eligible(self):
        for row in self:
            row.rollout_eligible = bool(row.state == 'passed' and row.run_sid and row.version_stamp
                                        and not row.history_only and not row.deployment)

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
            if (row.state != 'draft' or row.test_sid or row.run_sid or row.evaluation
                    or row.deployment or row.history_only or row.version_stamp):
                raise AccessError('Test results come from Telnyx.')
            row.with_context(telnyx_release=INTERNAL).request_key = uuid.uuid4().hex
        return rows

    def write(self, vals):
        if self.env.context.get('telnyx_release') is not INTERNAL:
            if (PROTECTED.intersection(vals) or (SCENARIO.intersection(vals) and any(r.state != 'draft' for r in self))
                    or ('traffic' in vals and any(self.mapped('deployment')))):
                raise AccessError('Duplicate the test to change a published scenario or its target.')
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _check_in_use(self):
        if any(row.deployment or row.state == 'review' or row.state in PENDING for row in self):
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
        if (has_errors(data) or data.get('test_id') != self.test_sid
                or data.get('status') not in RUN_STATES
                or data.get('destination_version_id', self.version_id.sid) != self.version_id.sid
                or (self.run_sid and self.run_sid != data.get('run_id'))):
            raise ValidationError('Unexpected Telnyx test result.')
        details = data.get('detail_status', [])
        if details is None:
            details = []
        if (not isinstance(details, list) or len(details) > 1
                or any(has_errors(d) or d.get('name') != 'Expected outcome'
                       or d.get('status') not in RUN_STATES
                       or (data['status'] == 'passed' and d['status'] != 'passed') for d in details)):
            raise ValidationError('The provider returned an unexpected or conflicting test criterion.')
        lines = ['Expected outcome — %s' % d['status'] for d in details]
        self.with_context(telnyx_release=INTERNAL).write({
            'run_sid': identifier(data.get('run_id')), 'state': data['status'],
            'evaluation': '\n'.join(lines)[:2000],
        })

    def _checked_version(self):
        version = self.version_id
        if not version.active:
            raise UserError('This version is no longer available. Refresh the assistant versions.')
        catalog = self.assistant_id._version_catalog(fingerprint=version.sid)
        stamp = catalog.get(version.sid, {}).get('stamp')
        if not stamp or self.version_stamp and stamp != self.version_stamp:
            raise UserError('The selected version is missing or changed. Refresh versions and run a new test.')
        return catalog, stamp

    def _template_payload(self):
        return {
            'name': self.name, 'instructions': self.scenario, 'telnyx_conversation_channel': 'web_chat',
            'destination': self.version_id.assistant_sid, 'max_duration_seconds': self.duration_limit,
            'description': 'Odoo test ' + self.request_key,
            'rubric': [{'name': 'Expected outcome', 'criteria': self.criterion}],
        }

    def _check_template(self, response):
        template = _release_data(response)
        if (not isinstance(template, dict)
                or (self.test_sid and template.get('test_id') != self.test_sid)
                or any(template.get(k) != v for k, v in self._template_payload().items())):
            raise ValidationError('The remote test does not match the approved web chat scenario.')
        return identifier(template.get('test_id'))

    def action_run(self):
        settings = self._lock()
        if self.run_sid or self.state != 'draft':
            raise UserError('This test was already started. Duplicate it to run it again.')
        _, stamp = self._checked_version()
        self.with_context(telnyx_release=INTERNAL).write({'version_stamp': stamp, 'state': 'review'})
        registry, uid, company = self.env.registry, self.env.uid, self.env.company.id
        local_id, key = self.id, self.request_key
        installation = settings._telnyx_installation_key()

        @self.env.cr.postcommit.add
        def start():
            # Separate commits keep the test ID available after an uncertain run.
            context = {'allowed_company_ids': [company]}
            try:
                with registry.cursor() as cr:
                    row = api.Environment(cr, uid, context)[TEST].browse(local_id)
                    sid = row._create_committed_template(key, installation)
                if sid:
                    with registry.cursor() as cr:
                        row = api.Environment(cr, uid, context)[TEST].browse(local_id)
                        row._run_committed_template(key, installation, sid)
            except Exception:
                # A provider exception may contain a scenario or conversation.
                _logger.warning('Review Telnyx assistant test %d before any further action', local_id)

        return True

    def _dispatch_settings(self, key, installation, sid=False):
        settings = self._lock()
        if (self.state != 'review' or not self.version_stamp or self.run_sid
                or self.request_key != key or self.test_sid != sid
                or settings._telnyx_installation_key() != installation):
            return False
        return settings

    def _create_committed_template(self, key, installation):
        settings = self._dispatch_settings(key, installation)
        if settings is False:
            return False
        template = settings._telnyx_api_request(
            'POST', 'ai/assistants/tests', payload=self._template_payload(), idempotency_key='test-' + key)
        sid = self._check_template(template)
        self.with_context(telnyx_release=INTERNAL).test_sid = sid
        return sid

    def _run_committed_template(self, key, installation, sid):
        settings = self._dispatch_settings(key, installation, identifier(sid))
        if settings is False:
            return
        path = 'ai/assistants/tests/%s' % sid
        self._check_template(settings._telnyx_api_request('GET', path))
        self._checked_version()
        result = settings._telnyx_api_request(
            'POST', path + '/runs', payload={'destination_version_id': self.version_id.sid},
            idempotency_key='run-' + key)
        self._record_run(_release_data(result))

    def action_check_run_history(self):
        settings = self._lock()
        if self.state != 'review' or not self.test_sid or self.run_sid:
            raise UserError('Select an unconfirmed run with a verified test ID.')
        path = 'ai/assistants/tests/%s' % identifier(self.test_sid)
        self._check_template(settings._telnyx_api_request('GET', path))
        response = settings._telnyx_api_request('GET', path + '/runs')
        meta = response.get('meta') if isinstance(response, dict) else None
        rows = _release_data(response)
        if (not isinstance(meta, dict) or any(type(meta.get(name)) is not int or meta[name] != 1
                for name in ('page_number', 'total_pages', 'total_results'))
                or not isinstance(rows, list) or len(rows) != 1):
            raise UserError('No unique run was found. Review the test in Telnyx before closing this check.')
        # History cannot prove which version was supplied with the lost POST.
        self._record_run(rows[0])
        self.with_context(telnyx_release=INTERNAL).history_only = True
        return True

    def action_close_review(self):
        self._lock()
        if self.state != 'review' or self.run_sid:
            raise UserError('Only unconfirmed runs can be closed without a result.')
        self.with_context(telnyx_release=INTERNAL).state = 'unverified'
        return True

    def action_refresh_run(self):
        settings = self._lock()
        if not self.run_sid:
            raise UserError('Run the test first.')
        result = settings._telnyx_api_request(
            'GET', 'ai/assistants/tests/%s/runs/%s' % (identifier(self.test_sid), identifier(self.run_sid)))
        result = _release_data(result)
        if self.state in TERMINAL and (not isinstance(result, dict) or result.get('status') != self.state):
            raise ValidationError('The provider returned a different final status. Check the Telnyx portal.')
        self._record_run(result)
        return True

    def action_compare_quality(self):
        self.ensure_one()
        check_access(self, 'read')
        return self.version_id.action_compare_quality()

    def _traffic_path(self):
        return 'ai/assistants/%s/canary-deploys' % identifier(self.version_id.assistant_sid)

    def _expected_rules(self):
        return [{'match': [], 'serve': {'rollout': [{'version_id': self.version_id.sid, 'weight': self.traffic}]}}]

    def _owned_deployment(self, response):
        data = _release_data(response)
        if (not isinstance(data, dict) or data.get('assistant_id') != self.version_id.assistant_sid
                or data.get('rules') != self._expected_rules() or not data.get('updated_at')):
            raise UserError('Traffic settings differ from this test. Review the Telnyx portal.')
        return {'assistant': data['assistant_id'], 'rules': data['rules'], 'updated_at': data['updated_at']}

    def action_start_rollout(self):
        settings = self._lock()
        if not self.rollout_eligible:
            raise UserError('A passed, directly confirmed version test and no active rollout are required.')
        self.assistant_id._lock_release()
        if (self.assistant_id._redaction() or self.assistant_id.require_transfer_acceptance
                or self.assistant_id._messaging_profile().state in ('prepared', 'active')):
            raise UserError('Messaging, strict acceptance and protected recordings require a single version.')
        catalog, _stamp = self._checked_version()
        main = self.assistant_id._release_main(catalog, rollout=True)
        if catalog[main]['single_version'] or catalog[self.version_id.sid]['single_version']:
            raise UserError('The main or candidate version requires a single-version route.')
        if self.version_id.sid == main:
            raise UserError('Select a candidate version different from the current main version.')
        if self.assistant_id.version_id and main != self.assistant_id.version_id:
            raise UserError('The main version has changed. Check and sync the assistant first.')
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
        self.assistant_id._lock_release()
        path = self._traffic_path()
        current = settings._telnyx_api_request('GET', path, allow_missing=True)
        if current is None:
            # A previous DELETE may have succeeded before its response was lost.
            # Confirm account ownership before accepting a missing deployment.
            if not settings.sudo().get_param('telnyx_account_sid'):
                raise UserError('Review the Telnyx account before closing this rollout.')
            settings._telnyx_identity()
        else:
            if self._owned_deployment(current) != self.deployment:
                raise UserError('The rollout was changed outside this test. Review the Telnyx portal.')
            _release_data(settings._telnyx_api_request('DELETE', path))
        self.with_context(telnyx_release=INTERNAL).write({'deployment': False, 'request_key': uuid.uuid4().hex})
        return True
