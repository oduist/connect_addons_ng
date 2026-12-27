"""One-way specialist routing, Telnyx dialogue workflows and model delegation."""
from odoo.addons.connect import compat
from collections import defaultdict
import re

from odoo import api, fields, models, release, tools
from odoo.exceptions import AccessError, UserError, ValidationError
if release.version_info[0] >= 19:
    from odoo.models import Constraint

from .ai_results import IDENTIFIER


ADMIN = 'connect.group_admin'
ASSISTANT = 'connect.telnyx.ai_assistant'
SPECIALIST = 'connect.telnyx.ai.specialist'
STEP = 'connect.telnyx.ai.step'
OPTIONS = {'specialist_ids', 'handoff_voice_mode', 'delegation_policy', 'delegation_model',
           'delegation_instructions', 'speak_delegation', 'dialogue_policy', 'dialogue_step_ids'}
KEY = re.compile(r'[a-zA-Z][a-zA-Z0-9_-]{0,47}')


class Call(models.Model):
    _inherit = 'connect.call'

    telnyx_ai_handoff = fields.Boolean('AI handoff', readonly=True, copy=False)
    telnyx_ai_handoff_key = fields.Char(groups=ADMIN, readonly=True, copy=False)

    def _telnyx_handoff_key(self, target):
        self.ensure_one()
        return tools.hmac(self.env, 'connect.telnyx.handoff', (
            self.id, self.telnyx_ai_conversation_id, self.telnyx_ai_assistant.sid, target.sid, target.version_id))

    def _telnyx_handoff_target(self, conversation):
        """A terminal specialist can finish an existing call, never claim a new one."""
        self.ensure_one()
        meta = conversation.get('metadata') or {}
        pair = meta.get('assistant_id')
        receptionist = self.telnyx_ai_assistant
        if (not self.telnyx_logged or not self._telnyx_ai_line_completed() or not self._telnyx_route_company()
                or not receptionist or receptionist.receptionist_mode != 'company'
                or self.telnyx_ai_conversation_id != conversation.get('id')
                or not self.telnyx_ai_conversation_id
                or meta.get('odoo_assistant_id') != str(receptionist.id)
                or meta.get('telnyx_conversation_channel') != 'phone_call'
                or not isinstance(pair, list) or len(pair) != 2 or pair[0] == pair[1]
                or pair[0] != receptionist.sid or not meta.get('assistant_version_id')):
            return False
        sid = meta.get('call_control_id')
        if not isinstance(sid, str) or not sid:
            return False
        channel = self.env['connect.channel'].search([('sid', '=', sid)], limit=2)
        if (len(channel) != 1 or channel.call != self or channel.status != 'completed'
                or not channel.telnyx_capture_verified):
            return False
        target = receptionist._selected_specialists().filtered(
            lambda row: row.sid == pair[1] and row.version_id == meta['assistant_version_id'])
        if (len(target) != 1
                or self.telnyx_ai_handoff and self.telnyx_ai_handoff_key != self._telnyx_handoff_key(target)):
            return False
        return target

    def _telnyx_speakers_match(self, messages, assistant, target):
        """Do not import a new speaker under a stale single-assistant summary."""
        self.ensure_one()
        root = assistant.sid
        started = transferred = False
        for message in messages:
            meta = message.get('metadata') or {}
            if not isinstance(meta, dict):
                return False
            speaker = meta.get('assistant_id')
            if not target:
                # Legacy exports may omit speaker metadata entirely.
                if message.get('role') == 'assistant' and speaker and speaker != root:
                    return False
                continue
            destination = meta.get('handoff_target_assistant_id')
            if destination and destination != target.sid:
                return False
            if speaker and speaker not in (root, target.sid):
                return False
            if message.get('role') != 'assistant':
                continue
            if speaker == root and not transferred:
                started = True
            elif (started and speaker == target.sid and not message.get('tool_calls')
                  and meta.get('assistant_version_id') == target.version_id):
                transferred = True
            else:
                return False
        return not target or transferred


class Specialist(models.Model):
    _name = SPECIALIST
    _description = 'Reviewed Telnyx specialist'
    _order = 'name, id'

    name = fields.Char('Area of expertise', required=True, size=100)
    sid = fields.Char('Assistant ID', required=True, copy=False)
    version_id = fields.Char('Reviewed version', readonly=True, copy=False)
    verified_at = fields.Datetime('Verified at', readonly=True, copy=False)
    verified_by = fields.Many2one('res.users', readonly=True, copy=False)

    if release.version_info[0] >= 19:
        _single_target = Constraint('UNIQUE(sid)', 'This assistant is already listed.')
    else:
        _sql_constraints = [('single_target', 'UNIQUE(sid)', 'This assistant is already listed.')]

    @api.model_create_multi
    def create(self, vals_list):
        return super().create([dict(vals, version_id=False, verified_at=False, verified_by=False)
                               for vals in vals_list])

    def _check_unused(self):
        if (compat.search_count(self.env[ASSISTANT].sudo().with_context(active_test=False),
                [('specialist_ids', 'in', self.ids)], limit=1)
                or compat.search_count(self.env[STEP].sudo(), [('specialist_id', 'in', self.ids)], limit=1)):
            raise UserError('Detach the specialist from all assistants and workflow steps first.')

    def write(self, vals):
        if set(vals) - {'name', 'sid'}:
            raise AccessError('Use Verify to approve the current specialist version.')
        if vals:
            self._check_unused()
            vals = dict(vals, version_id=False, verified_at=False, verified_by=False)
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _protect_connected_targets(self):
        self._check_unused()

    @api.constrains('name', 'sid')
    def _check_target(self):
        for rec in self:
            if (not IDENTIFIER.fullmatch(rec.sid or '') or not rec.name.strip()
                    or not rec.name.isprintable()):
                raise ValidationError('Enter a specialist name and a valid assistant ID.')

    def _remote_version(self):
        self.ensure_one()
        if compat.search_count(self.env[ASSISTANT].sudo().with_context(active_test=False), [('sid', '=', self.sid)], limit=1):
            raise ValidationError('Use a separate Telnyx specialist without Odoo tools.')
        settings = self.env['connect.settings']
        settings._telnyx_check_binding()
        path = 'ai/assistants/%s' % self.sid
        result = settings._telnyx_api_request(
            'GET', path, params={'fetch_dynamic_variables_from_webhook': 'false'}, timeout=8)
        target = self.env[ASSISTANT]._unwrap(result)
        if (not isinstance(target, dict) or target.get('id') != self.sid
                or not isinstance(target.get('version_id'), str)
                or not IDENTIFIER.fullmatch(target['version_id'])):
            raise ValidationError('Telnyx did not return this specialist and a stable version.')
        blockers = self._specialist_blockers(target)
        if blockers:
            raise ValidationError(
                'Use a separate informational specialist. Review these settings in Telnyx before verifying again.\n'
                + '\n'.join('• ' + item for item in blockers))
        if settings._telnyx_api_request('GET', path + '/canary-deploys', allow_missing=True, timeout=8) is not None:
            raise ValidationError('Use a single reviewed version without traffic experiments.')
        return target['version_id']

    @staticmethod
    def _specialist_blockers(target):
        """Report categories only. No credential, URL or untrusted provider text belongs in the message."""
        nested = ('websocket_settings', 'post_conversation_settings', 'telephony_settings',
                  'delegation_settings', 'insight_settings', 'observability_settings', 'fallback_config')
        if any(target.get(key) is not None and not isinstance(target[key], dict) for key in nested):
            raise ValidationError('Unexpected specialist configuration.')
        phone = target.get('telephony_settings') or {}
        recording = phone.get('recording_settings')
        tools = target.get('tools')
        blockers = []
        if not isinstance(tools, list) or any(
                not isinstance(tool, dict) or tool.get('type') not in ('hangup', 'retrieval') for tool in tools):
            blockers.append('Tools other than hangup and public retrieval')
        if target.get('dynamic_variables_webhook_url'):
            blockers.append('Dynamic variables webhook')
        if recording is not None and (not isinstance(recording, dict) or recording.get('enabled')):
            blockers.append('Call recording')
        if (target.get('insight_settings') or {}).get('insight_group_id'):
            blockers.append('Conversation insights')
        if (target.get('observability_settings') or {}).get('status', 'disabled') != 'disabled':
            blockers.append('External observability')
        if any(phone.get(key) for key in ('send_conversation_message_events', 'send_message_history_updates',
                                           'conversation_ended_full_history')):
            blockers.append('Message or conversation history callbacks')
        if phone.get('fallback_destination'):
            blockers.append('Automatic call fallback')
        if target.get('external_llm') or (target.get('fallback_config') or {}).get('external_llm'):
            blockers.append('External language model')
        if any(target.get(key) for key in ('mcp_servers', 'a2a_agents', 'integrations', 'related_mission_ids')):
            blockers.append('External agents or integrations')
        if target.get('conversation_flow'):
            blockers.append('Conversation workflow')
        if (target.get('websocket_settings') or {}).get('enabled'):
            blockers.append('WebSocket connection')
        if (target.get('post_conversation_settings') or {}).get('enabled'):
            blockers.append('Post-conversation actions')
        if (target.get('delegation_settings') or {}).get('enabled'):
            blockers.append('Background delegation')
        return blockers

    def action_verify(self):
        self.ensure_one()
        compat.check_access(self, 'write')
        return super().write({'version_id': self._remote_version(),
                              'verified_at': fields.Datetime.now(), 'verified_by': self.env.uid})


class DialogueStep(models.Model):
    _name = STEP
    _description = 'Telnyx conversation workflow step'
    _order = 'sequence, id'
    _rec_name = 'key'

    assistant_id = fields.Many2one(ASSISTANT, required=True, ondelete='cascade', index=True)
    sequence = fields.Integer(default=10)
    key = fields.Char('Step key', required=True, size=48)
    parent_key = fields.Char('From step', size=48)
    kind = fields.Selection([('prompt', 'Prompt'), ('speak', 'Say exactly'), ('specialist', 'Specialist')],
                            default='prompt', required=True)
    condition = fields.Text('When to enter')
    instructions = fields.Text('Instructions or message')
    specialist_id = fields.Many2one(SPECIALIST, ondelete='restrict')


class Assistant(models.Model):
    _inherit = ASSISTANT

    specialist_ids = fields.Many2many(SPECIALIST, 'connect_telnyx_specialist_rel', 'assistant_id',
                                      'specialist_id', string='Available specialists', groups=ADMIN, copy=False)
    handoff_voice_mode = fields.Selection([('unified', 'Keep the original voice'), ('distinct', 'Specialist voice')],
                                           string='On handoff', default='unified', required=True, groups=ADMIN)
    dialogue_policy = fields.Selection([('keep', 'Keep the Telnyx workflow'), ('steps', 'Use Odoo steps'),
                                        ('clear', 'Clear the Telnyx workflow')],
                                       string='Conversation workflow', default='keep', required=True, groups=ADMIN,
                                       copy=False)
    dialogue_step_ids = fields.One2many(STEP, 'assistant_id', string='Steps', groups=ADMIN, copy=False)
    delegation_policy = fields.Selection([('keep', 'Keep provider settings'), ('enabled', 'Delegate to a model'),
                                          ('disabled', 'Disable delegation')],
                                         string='Task delegation', default='keep', required=True, groups=ADMIN)
    delegation_model = fields.Char('Background model', groups=ADMIN)
    delegation_instructions = fields.Text('Background instructions', groups=ADMIN)
    speak_delegation = fields.Boolean('Speak results to caller', default=True, groups=ADMIN)

    @api.model
    def _telnyx_remote_fields(self):
        return super()._telnyx_remote_fields() | OPTIONS

    def _selected_specialists(self):
        self.ensure_one()
        if self.dialogue_policy == 'steps':
            return self.dialogue_step_ids.filtered(lambda r: r.kind == 'specialist').mapped('specialist_id')
        return self.specialist_ids

    @api.constrains('specialist_ids', 'receptionist_mode', 'sid', 'delegation_policy', 'delegation_model',
                    'dialogue_policy', 'dialogue_step_ids')
    def _check_dialogue(self):
        for row in self.sudo():
            if row.delegation_policy == 'enabled' and not (row.delegation_model or '').strip():
                raise ValidationError('Select a Telnyx-supported background model for delegation.')
            targets = row._selected_specialists()
            if targets:
                if row.receptionist_mode != 'company':
                    raise ValidationError('Only a company receptionist can hand off conversations to specialists.')
                if any(not target.version_id or target.sid == row.sid for target in targets):
                    raise ValidationError('Verify each specialist and avoid handing off to the same assistant.')
                if len({s.name.casefold().strip() for s in targets}) != len(targets):
                    raise ValidationError('Give each specialist a distinct area of expertise.')
            if row.dialogue_policy == 'steps':
                row._conversation_flow()

    def _conversation_flow(self):
        """Compile a rooted tree. Each prompt branch has one distinct customer intent."""
        self.ensure_one()
        steps = self.dialogue_step_ids
        by_key, children, roots = {}, defaultdict(list), []
        for step in steps:
            if not KEY.fullmatch(step.key or '') or step.key in by_key:
                raise ValidationError('Give each step a unique key beginning with a letter. '
                                      'Use letters, digits, underscores and hyphens.')
            by_key[step.key] = step
            if step.parent_key:
                children[step.parent_key].append(step)
            else:
                roots.append(step)
        if len(roots) != 1 or roots[0].kind == 'specialist' or roots[0].condition:
            raise ValidationError('Start with exactly one prompt or scripted message without a parent or condition.')
        nodes, edges, visited = [], [], set()
        queue = [roots[0]]
        while queue:
            step = queue.pop()
            if step.key in visited:
                raise ValidationError('Loop in the conversation workflow.')
            visited.add(step.key)
            outgoing = children[step.key]
            if step.kind == 'specialist':
                if outgoing or not step.specialist_id:
                    raise ValidationError('Select a verified specialist at the end of a branch.')
                continue
            content = (step.instructions or '').strip()
            if not content:
                raise ValidationError('Provide instructions or a message for step %s.' % step.key)
            node = {'id': step.key, 'name': step.key, 'type': step.kind}
            if step.kind == 'speak':
                if len(outgoing) != 1:
                    raise ValidationError('A scripted message requires exactly one unconditional next step.')
                node['message'] = content
            else:
                node.update(instructions=content, instructions_mode='append')
            nodes.append(node)
            seen = set()
            for child in outgoing:
                condition = (child.condition or '').strip()
                if step.kind == 'prompt':
                    if not condition or condition.casefold() in seen:
                        raise ValidationError('Each branch from a prompt needs its own entry condition.')
                    seen.add(condition.casefold())
                    test = {'type': 'llm', 'prompt': condition}
                else:
                    if condition:
                        raise ValidationError('A scripted message advances without a condition.')
                    test = {'type': 'default'}
                if child.kind == 'specialist':
                    endpoint = {'type': 'assistant', 'assistant_id': child.specialist_id.sid,
                                'voice_mode': self.handoff_voice_mode}
                else:
                    endpoint = {'type': 'node', 'node_id': child.key}
                edges.append({'id': 'e_' + child.key, 'start_node_id': step.key,
                              'condition': test, 'target': endpoint})
            queue.extend(reversed(outgoing))
        if len(visited) != len(steps):
            raise ValidationError('A step is unreachable. Check parent keys and remove loops.')
        return {'start_node_id': roots[0].key, 'nodes': nodes, 'edges': edges}

    def _effective_instructions(self):
        policy = super()._effective_instructions()
        if self.sudo()._selected_specialists():
            policy += (
                '\nOffer a single assistant handoff only for the selected specialist’s topic. '
                'Ask permission before sharing the conversation. If the caller declines or a handoff fails, '
                'offer a human callback. Do not retry or describe a handoff as a completed task.')
        return policy

    def _tool_payload(self):
        tools = super()._tool_payload()
        row = self.sudo()
        if row.dialogue_policy != 'steps' and row.specialist_ids:
            tools.append({'type': 'handoff', 'handoff': {
                'voice_mode': row.handoff_voice_mode,
                'ai_assistants': [{'name': s.name, 'id': s.sid} for s in row.specialist_ids],
            }})
        return tools

    def _remote_payload(self):
        self._check_dialogue()
        payload = super()._remote_payload()
        row = self.sudo()
        if row.dialogue_policy == 'steps':
            payload['conversation_flow'] = row._conversation_flow()
        elif row.dialogue_policy == 'clear' and self.sid:
            payload['conversation_flow'] = None
        if row.delegation_policy == 'enabled':
            config = {'enabled': True, 'mode': 'telnyx', 'model': row.delegation_model.strip(),
                      'speak_results': row.speak_delegation}
            if row.delegation_instructions:
                config['instructions'] = row.delegation_instructions
            payload['delegation_settings'] = config
        elif row.delegation_policy == 'disabled':
            payload['delegation_settings'] = {'enabled': False}
        return payload

    def _before_assistant_sync(self):
        super()._before_assistant_sync()
        self._check_dialogue()
        for target in self.sudo()._selected_specialists():
            if target._remote_version() != target.version_id:
                raise UserError('The specialist %s changed in Telnyx. Review and verify it again.' % target.name)
