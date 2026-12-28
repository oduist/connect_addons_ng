"""Version-aware release review and non-live tool tests."""
from odoo.addons.connect import compat
from collections import Counter
from uuid import uuid4

from odoo import api, fields, models
from odoo.exceptions import AccessError, ValidationError

from ..api.changes import digest, merge, parse_object
from ..api.client import ProviderError
from .conversation import display
from .settings import ADMIN, notice

ACTIONS = [
    ('publish', 'Publish changes'), ('merge', 'Merge into target'),
    ('rebase', 'Pull from another branch'), ('restore', 'Restore a version'), ('traffic', 'Allocate traffic'),
]


class TestRun(models.Model):
    _name = 'connect.elevenlabs_test_run'
    _description = 'ElevenLabs test invocation'
    _order = 'id desc'
    _rec_name = 'invocation_id'

    agent = fields.Many2one('connect.elevenlabs_agent', index=True, required=True, ondelete='cascade')
    invocation_id = fields.Char(readonly=True, index=True, copy=False)
    invocation_name = fields.Char(readonly=True, copy=False, string='Invocation name')
    branch_uid = fields.Char(readonly=True, copy=False)
    review_token = fields.Char(required=True, readonly=True, index=True)
    test_ids_text = fields.Char(required=True, readonly=True)
    test_digest = fields.Char(readonly=True)
    state = fields.Selection([
        ('pending', 'Pending'), ('passed', 'Passed'), ('failed', 'Failed'),
        ('cancelled', 'Cancelled'), ('unknown', 'Check provider'),
    ], required=True, default='pending', readonly=True)
    details = fields.Text(readonly=True)
    cost = fields.Integer(string='Credits', readonly=True)

    @api.model_create_multi
    def create(self, vals_list):
        if not self.env.su:
            raise AccessError('Start a test from the agent.')
        return super().create(vals_list)

    def write(self, vals):
        if not self.env.su:
            raise AccessError('Test results come from ElevenLabs.')
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _unlink_reviewed_run(self):
        if any(rec.agent.review_token and rec.agent.review_token == rec.review_token for rec in self):
            raise ValidationError('Keep all results of the current review, including failed attempts.')

    def _apply_result(self, data):
        self.ensure_one()
        if data.get('id') != self.invocation_id or (data.get('agent_id') and data['agent_id'] != self.agent.agent_uid):
            raise ValidationError('Unexpected test invocation.')
        if self.branch_uid and data.get('branch_id') and data['branch_id'] != self.branch_uid:
            raise ValidationError('The test belongs to a different branch.')
        runs = data.get('test_runs') or []
        statuses = {row.get('status') for row in runs}
        if data.get('cancelled') or 'cancelled' in statuses:
            state = 'cancelled'
        elif 'failed' in statuses:
            state = 'failed'
        elif (statuses == {'passed'} and
              Counter(item.get('test_id') for item in runs) == Counter(self.test_ids_text.split(','))):
            state = 'passed'
        else:
            state = 'pending'
        self.sudo().write({
            'state': state,
            'cost': sum(item.get('credits_used') or 0 for item in runs),
            'details': display([{k: item.get(k) for k in (
                'test_id', 'test_name', 'status', 'condition_result', 'triggered_guardrails', 'credits_used',
            )} for item in runs]),
        })

    def action_refresh(self):
        client = self.env['connect.settings']._elevenlabs_api()
        for rec in self:
            if not rec.invocation_id or rec.state != 'pending':
                raise ValidationError('Refresh only a pending test with an invocation ID.')
            rec._apply_result(client.request('get_test_invocation_route', {'test_invocation_id': rec.invocation_id}))
        return True

    def action_find_invocation(self):
        self.ensure_one()
        client = self.agent._release_client()
        if self.state != 'unknown' or self.invocation_id or not self.invocation_name:
            raise ValidationError('Only a missing invocation can be recovered.')
        query = {'agent_id': self.agent.agent_uid, 'search': self.invocation_name}
        if self.branch_uid:
            query['branch_id'] = self.branch_uid
        matches = [item for item in client.pages('list_test_invocations_route', 'results', query=query)
                   if item.get('name') == self.invocation_name and item.get('agent_id') == self.agent.agent_uid]
        if len(matches) != 1 or not matches[0].get('id'):
            raise ValidationError('No unique matching test found. Check the invocation list in ElevenLabs.')
        uid = matches[0]['id']
        data = client.request('get_test_invocation_route', {'test_invocation_id': uid})
        if (data.get('name') != self.invocation_name or data.get('agent_id') != self.agent.agent_uid or
                (self.branch_uid and self.branch_uid != data.get('branch_id'))):
            raise ValidationError('Unexpected invocation name, agent or branch.')
        self.sudo().invocation_id = uid
        self._apply_result(data)
        return notice('Recovered the existing invocation.')

    def action_close_unknown(self):
        self.ensure_one()
        self.env['connect.settings']._check_elevenlabs_admin()
        if self.state != 'unknown':
            raise ValidationError('Only an unresolved test can be closed here.')
        self.sudo().write({'state': 'cancelled', 'details': 'Closed locally after provider reconciliation.'})
        return notice('Closed locally. A new successful run is required before publication.')

    def action_cancel(self):
        self.ensure_one()
        client = self.env['connect.settings']._elevenlabs_api()
        if self.state != 'pending':
            raise ValidationError('Only pending tests can be cancelled.')
        client.request('cancel_test_invocation_route', {'test_invocation_id': self.invocation_id})
        self.sudo().state = 'cancelled'
        return notice('Test cancellation requested.')


class AgentQuality(models.Model):
    _inherit = 'connect.elevenlabs_agent'

    branch_inventory = fields.Text(groups=ADMIN, readonly=True, copy=False)
    target_branch = fields.Char(groups=ADMIN, copy=False, string='Target branch ID')
    source_branch = fields.Char(groups=ADMIN, copy=False, string='Pull from branch ID')
    new_branch = fields.Char(groups=ADMIN, copy=False, string='New branch name')
    restore_version = fields.Char(groups=ADMIN, copy=False, string='Version to compare or restore')
    traffic_percentage = fields.Integer(groups=ADMIN, copy=False, string='Selected branch share (%)')
    release_action = fields.Selection(ACTIONS[1:], groups=ADMIN, default='merge', copy=False)
    release_review = fields.Text(groups=ADMIN, readonly=True, copy=False)
    review_kind = fields.Selection(ACTIONS, groups=ADMIN, readonly=True, copy=False)
    required_tests = fields.Char(groups=ADMIN, copy=False, string='Required test IDs',
                                 help='Comma-separated IDs. All selected tests must pass for this exact review.')
    test_runs = fields.One2many('connect.elevenlabs_test_run', 'agent', groups=ADMIN, copy=False)
    test_type = fields.Selection([('llm', 'Response'), ('tool', 'Tool call'), ('simulation', 'Simulation')],
                                 default='llm', groups=ADMIN, copy=False)
    test_name = fields.Char(groups=ADMIN, copy=False)
    test_message = fields.Text(groups=ADMIN, copy=False, string='User message or simulation scenario')
    test_success = fields.Text(groups=ADMIN, copy=False, string='Success condition')
    expected_tool = fields.Many2one('connect.elevenlabs_agent_tool', groups=ADMIN, copy=False)
    test_options = fields.Text(groups=ADMIN, copy=False, string='Additional test options (JSON)')

    connect_matches_review_kind = fields.Boolean(compute='_compute_connect_matches_review_kind', groups='connect.group_admin')

    @api.depends('release_action', 'review_kind')
    def _compute_connect_matches_review_kind(self):
        for rec in self:
            rec.connect_matches_review_kind = rec.review_kind == rec.release_action

    def _release_client(self):
        self.ensure_one()
        self.env['connect.settings']._check_elevenlabs_admin()
        compat.check_access(self, 'write')
        if self.company_id not in self.env.companies:
            raise AccessError('Select the company that owns this agent.')
        if not self.agent_uid:
            raise ValidationError('Publish an initial agent without traffic before adding versions or tests.')
        return self.env['connect.settings']._elevenlabs_api()

    def _branches(self, client):
        items = []
        page = 1
        while True:
            result = client.request('get_branches_route', {'agent_id': self.agent_uid},
                                    query={'limit': 100, 'page': page, 'include_commit_status': True})
            items += result['results']
            if len(items) >= result['meta']['total']:
                return items
            if not result['results'] or result['meta']['page'] != page:
                raise ValidationError('Incomplete ElevenLabs branch inventory.')
            page += 1

    def action_branches(self):
        client = self._release_client()
        path = {'agent_id': self.agent_uid}
        branches = self._branches(client)
        # An agent that was never loaded has no selected branch to describe.
        current = client.request('get_branch_route', dict(path, branch_id=self.branch_id)) if self.branch_id else {}
        self.branch_inventory = display({
            'branches': [{k: entry.get(k) for k in (
                'id', 'name', 'current_live_percentage', 'draft_exists', 'protection_status', 'is_archived',
            )} for entry in branches],
            'versions': current.get('most_recent_versions'),
        })
        return True

    def action_create_branch(self):
        client = self._release_client()
        if not self.new_branch or not self.version_id:
            raise ValidationError('Enter a branch name and load a versioned agent.')
        result = client.request('create_branch_route', {'agent_id': self.agent_uid}, body={
            'name': self.new_branch, 'description': 'Odoo Connect', 'parent_version_id': self.version_id,
        })
        self.target_branch = result['created_branch_id']
        self.new_branch = False
        return notice('Branch created. Select Switch branch to load it.')

    def action_switch_branch(self):
        client = self._release_client()
        if not self.target_branch:
            raise ValidationError('Enter the target branch ID.')
        data = client.request('get_agent_route', {'agent_id': self.agent_uid}, query={'branch_id': self.target_branch})
        if data.get('branch_id') != self.target_branch or data.get('agent_id') != self.agent_uid:
            raise ValidationError('The selected branch was not returned.')
        self._load_agent(data)
        self.write({'release_review': False, 'target_branch': self.main_branch_id, 'include_delivery': False})
        return notice('Branch loaded.')

    @staticmethod
    def _override(config):
        result = {key: config[key] for key in ('conversation_config', 'platform_settings', 'workflow') if key in config}
        if 'workflow' in result and not (result['workflow'] or {}).get('nodes'):
            if (result['workflow'] or {}).get('edges'):
                raise ValidationError('The workflow has edges without nodes.')
            # The request schema permits omitted nodes but rejects an empty map.
            result['workflow'] = {k: v for k, v in (result['workflow'] or {}).items() if k != 'nodes'}
        return result

    def action_save_remote_draft(self):
        client = self._release_client()
        remote, local, delta, report, conflicts, token = self._proposal(client)
        if not self.branch_id or conflicts or self.review_token != token or self.review_kind != 'publish':
            raise ValidationError('Review the branch configuration without conflicts before saving the draft.')
        if 'procedures' in delta:
            raise ValidationError('ElevenLabs drafts cannot contain procedures. Publish them or remove them first.')
        self._check_config(delta, remote)
        candidate = merge(remote, delta)
        body = self._override(candidate)
        body.update(name=candidate['name'], tags=candidate.get('tags') or [])
        body.setdefault('workflow', {})
        client.request('create_agent_draft_route', {'agent_id': self.agent_uid},
                       query={'branch_id': self.branch_id}, body=body)
        return notice('Draft saved on the remote branch. Traffic is unchanged.')

    def _release_plan(self, client, action):
        """Rebuild the candidate on the server immediately before any write."""
        if action == 'publish':
            remote, local, delta, report, conflicts, token = self._proposal(client)
            if conflicts:
                raise ValidationError('Resolve the pending conflicts first.')
            self._check_config(delta, remote)
            return token, merge(remote, delta), {}, report
        if not self.branch_id or not self.version_id:
            raise ValidationError('This operation requires a versioned branch.')
        if not self.baseline or self._local_config() != self.baseline['local'] or self.include_delivery:
            raise ValidationError('Publish or set aside local edits first.')
        remote = self._remote(client)
        if remote.get('version_id') != self.version_id:
            raise ValidationError('The branch tip changed. Load the remote configuration.')
        path = {'agent_id': self.agent_uid}
        query = {}
        if action == 'restore':
            candidate = client.request('get_agent_route', path, query={'version_id': self.restore_version})
            if candidate.get('version_id') != self.restore_version or candidate.get('agent_id') != self.agent_uid:
                raise ValidationError('Invalid restore version.')
            operation = 'revert_branch_route'
            path['branch_id'] = self.branch_id
            body = {'version_id': self.restore_version, 'expected_tip_version_id': self.version_id}
        elif action in ('merge', 'rebase'):
            other = self.target_branch if action == 'merge' else self.source_branch
            if not other or self.branch_id == other:
                raise ValidationError('Select a different branch.')
            if action == 'merge':
                query = {'target_branch_id': other}
                path['source_branch_id'] = self.branch_id
            else:
                query = {'source_branch_id': other}
                path['branch_id'] = self.branch_id
            candidate = client.request(action + '_preview_route', path, query=query)
            if candidate.get('conflicts') or candidate.get('merge_error') or candidate.get('source_identical_to_target'):
                raise ValidationError('No safe merge available. Resolve conflicts or compare the branches first.')
            # For a rebase, the API calls the branch being rebased "source"
            # in the preview and "branch" in the write request.
            if (candidate.get('agent_id') != self.agent_uid or not candidate.get('target_tip_version_id')
                    or candidate.get('source_tip_version_id') != self.version_id):
                raise ValidationError('Reload the branch before comparing versions.')
            if action == 'merge':
                operation = 'merge_branch_into_target'
                body = {'source_tip_id': self.version_id, 'target_tip_id': candidate['target_tip_version_id'],
                        'force': False}
            else:
                operation = 'rebase_branch_route'
                body = {'branch_tip_id': self.version_id, 'source_tip_id': candidate['target_tip_version_id']}
        elif action == 'traffic':
            if (not self.main_branch_id or self.main_branch_id == self.branch_id
                    or not 0 <= self.traffic_percentage <= 100):
                raise ValidationError('Select a non-main branch and a traffic percentage between 0 and 100.')
            current = {row['id']: row['current_live_percentage'] for row in self._branches(client)
                       if row.get('current_live_percentage')}
            if current.keys() - {self.branch_id, self.main_branch_id}:
                raise ValidationError('Other branches have live traffic. Preserve the existing split in ElevenLabs.')
            operation = 'create_agent_deployment_route'
            candidate = remote
            body = {'deployment_request': {'requests': [
                {'branch_id': branch, 'deployment_strategy': {'type': 'percentage', 'traffic_percentage': percentage}}
                for branch, percentage in [(self.branch_id, self.traffic_percentage),
                                           (self.main_branch_id, 100 - self.traffic_percentage)]
            ]}}
        else:
            raise ValidationError('Unknown release action.')
        request = {'operation': operation, 'path': path, 'query': query, 'body': body}
        token = digest([request, self.version_id, self._override(candidate), current if action == 'traffic' else None])
        diff = {k: {'from': remote.get(k), 'to': candidate.get(k)}
                for k in ('name', 'tags', 'conversation_config', 'platform_settings', 'workflow', 'procedures')
                if remote.get(k) != candidate.get(k)}
        return token, candidate, request, display({'request': request, 'differences': diff})

    def action_preview_release(self):
        client = self._release_client()
        token, candidate, request, report = self._release_plan(client, self.release_action)
        self.write({'review_token': token, 'review_kind': self.release_action, 'release_review': report})
        return notice('Review the version action before applying it.')

    def action_apply_release(self):
        client = self._release_client()
        token, candidate, request, report = self._release_plan(client, self.release_action)
        self._check_release(token)
        client.request(**request)
        self.write({'review_token': False, 'review_kind': False, 'release_review': False})
        if self.release_action in ('restore', 'rebase'):
            privacy = (candidate.get('platform_settings') or {}).get('privacy') or {}
            self.write({'baseline': False, 'version_id': False,
                        'published_zero_retention': privacy.get('zero_retention_mode', self.published_zero_retention)})
        return notice('Version action submitted. Reload the affected branch before editing.')

    def _test_ids(self):
        return list(dict.fromkeys(t.strip() for t in (self.required_tests or '').split(',') if t.strip()))

    def action_create_test(self):
        client = self._release_client()
        if not self.test_name or not self.test_message:
            raise ValidationError('Provide a test name and an example message or scenario.')
        body = parse_object(self.test_options)
        body.update(name=self.test_name, type=self.test_type)
        if self.test_type == 'simulation':
            if not self.test_success:
                raise ValidationError('Provide a success condition.')
            body.update(simulation_scenario=self.test_message, success_conditions=[self.test_success],
                        tool_mock_config={'mocking_strategy': 'all', 'fallback_strategy': 'raise_error'})
        else:
            if (not isinstance(body.setdefault('chat_history', []), list)
                    or not isinstance(body.get('tool_call_parameters') or {}, dict)):
                raise ValidationError('Use a list for chat_history and a JSON object for tool_call_parameters.')
            body['chat_history'].append({
                'role': 'user', 'message': self.test_message, 'time_in_call_secs': 0})
            if self.test_type == 'tool':
                tool = self.expected_tool
                if not tool or (not tool.tool_id and tool.tool_type != 'system'):
                    raise ValidationError('Select a linked or system tool.')
                body['tool_call_parameters'] = dict(body.get('tool_call_parameters') or {}, referenced_tool={
                    'id': tool.tool_id or tool.name, 'type': tool.remote_type or tool.tool_type})
            elif not self.test_success:
                raise ValidationError('Provide a success condition.')
            else:
                body.update(success_condition=self.test_success)
        self.env['connect.settings']._elevenlabs_check_conflict(self)
        uid = client.request('create_agent_response_test_route', body=body)['id']
        self.env['connect.settings']._elevenlabs_owned('test', uid, add=True)
        self.required_tests = ', '.join(self._test_ids() + [uid])
        return notice('Test created and added to the required suite.')

    def _test_definitions(self, client):
        definitions = []
        for uid in self._test_ids():
            config = client.request('get_agent_response_test_route', {'test_id': uid})
            if config.get('type') not in ('llm', 'tool', 'simulation') or config.get('id') != uid:
                raise ValidationError('Invalid agent test.')
            if config.get('type') == 'simulation':
                policy = config.get('tool_mock_config') or {}
                if (policy.get('mocking_strategy') != 'all' or
                        policy.get('fallback_strategy', 'raise_error') != 'raise_error'):
                    raise ValidationError('Mock all simulated tools and disable live fallbacks before testing.')
            definitions.append({k: v for k, v in config.items() if k != 'access_info'})
        return digest(definitions)

    def action_run_tests(self):
        client = self._release_client()
        # New calls reference this agent. FOR UPDATE would block them until ElevenLabs answers.
        self.env.cr.execute('SELECT id FROM connect_elevenlabs_agent WHERE id=%s FOR NO KEY UPDATE', (self.id,))
        ids = self._test_ids()
        if not ids or not self.review_token:
            raise ValidationError('Select required tests and review the intended publication or version action.')
        token, candidate, request, report = self._release_plan(client, self.review_kind)
        if self.review_token != token:
            raise ValidationError('Review the current changes again before testing.')
        runs = self.env['connect.elevenlabs_test_run'].sudo()
        if runs.search_count([('agent', '=', self.id), ('state', 'in', ('pending', 'unknown')),
                              ('review_token', '=', token)]):
            raise ValidationError('Check the existing invocation before starting another run.')
        definitions = self._test_definitions(client)
        body = {'name': 'Connect ' + token[:12] + ' ' + uuid4().hex, 'tests': [{'test_id': uid} for uid in ids],
                'agent_config_override': self._override(candidate)}
        if self.branch_id:
            body['branch_id'] = self.branch_id
        run = runs.create({'agent': self.id, 'review_token': token, 'test_ids_text': ','.join(ids),
                           'invocation_name': body['name'], 'branch_uid': self.branch_id,
                           'test_digest': definitions})
        try:
            result = client.request('run_agent_test_suite_route', {'agent_id': self.agent_uid}, body=body)
        except ProviderError as error:
            if not error.uncertain:
                raise
            run.write({'state': 'unknown', 'details': str(error)})
            return notice(str(error), 'warning')
        if not isinstance(result, dict) or not result.get('id'):
            run.write({'state': 'unknown', 'details': 'Missing invocation ID. Look up the existing invocation.'})
            return notice('Check the test invocation before running another test.', 'warning')
        run.invocation_id = result['id']
        run._apply_result(result)
        return notice('Test invocation recorded. Refresh to check pending tests.')

    def _check_release(self, token):
        super()._check_release(token)
        # Remote tests need an existing agent. A detached draft keeps its test
        # IDs and creates a new agent without traffic first.
        if not self.agent_uid or not self._test_ids():
            return
        run = self.env['connect.elevenlabs_test_run'].search([
            ('agent', '=', self.id), ('review_token', '=', token)], order='id desc', limit=1)
        if (not run or run.state != 'passed' or run.test_ids_text != ','.join(self._test_ids()) or
                run.test_digest != self._test_definitions(self._release_client())):
            raise ValidationError('The current review requires a successful run of all mandatory tests.')
