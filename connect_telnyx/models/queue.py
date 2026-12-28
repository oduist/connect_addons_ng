"""Persistent Telnyx queues. One TeXML response advances at most one step."""
from odoo.addons.connect.compat import check_access, group_rows
from datetime import timedelta
import random
from time import monotonic

from odoo import api, fields, models, tools
from odoo.exceptions import AccessError, UserError, ValidationError

from odoo.addons.connect.models.call import CALL_END_STATUSES
from .flow_graph import E164
from .ring_group import hangup
from .schedule import check_ranges, render_closed
from .texml_response import Gather, VoiceResponse
from .utils import callback_url, REGISTRATION_BUDGET, dial_outcome

ADMIN = 'connect.group_admin'
OPEN = ('waiting', 'ringing')


class QueueUser(models.Model):
    _inherit = 'connect.user'

    telnyx_reserved_call = fields.Many2one('connect.call', copy=False, readonly=True, groups=ADMIN, index=True)
    telnyx_reserved_until = fields.Datetime(copy=False, readonly=True, groups=ADMIN)

    def _queue_recipients(self, call):
        # Availability excludes the current call so another attempt can
        # reach its previous agents. The originating employee stays busy.
        origin = call.sudo().caller_pbx_user | call.sudo().channels.filtered(
            lambda leg: not leg.parent_channel).caller_pbx_user
        return (self - origin)._telnyx_eligible_for_call(call)

    def _set_queue_reservation(self, call_id=None, until=None):
        # A normal connect.user.write() also edits security groups. Runtime
        # reservations only touch these two columns, inside the dispatch transaction.
        check_access(self, 'write')
        columns = ['telnyx_reserved_call', 'telnyx_reserved_until']
        self.flush_recordset(columns)
        self.env.cr.execute("""
            UPDATE connect_user SET telnyx_reserved_call = %s, telnyx_reserved_until = %s
            WHERE id IN %s
        """, [call_id, until, tuple(self.ids)])
        self.invalidate_recordset(columns)
        self.modified(columns)


class QueueCall(models.Model):
    _inherit = 'connect.call'

    telnyx_queue_id = fields.Many2one('connect.telnyx.queue', index=True, copy=False,
                                     groups=ADMIN, readonly=True, string='Telnyx queue')
    telnyx_queue_step = fields.Json(groups=ADMIN, copy=False, readonly=True)
    telnyx_queue_state = fields.Selection([
        ('waiting', 'Waiting'), ('ringing', 'Ringing'), ('answered', 'Answered'),
        ('timeout', 'Timed out'), ('overflow', 'Overflow'), ('ended', 'Ended before answer'),
        ('callback', 'Callback requested'),
    ], groups=ADMIN, copy=False, readonly=True, string='Queue outcome')
    telnyx_queue_start = fields.Datetime(groups=ADMIN, copy=False, readonly=True)
    telnyx_queue_deadline = fields.Datetime(groups=ADMIN, copy=False, readonly=True, index=True)
    telnyx_queue_agent = fields.Many2one('connect.user', groups=ADMIN, copy=False, readonly=True)
    telnyx_queue_seconds = fields.Integer(groups=ADMIN, copy=False, readonly=True,
                                          string='Queue wait (seconds)')

    telnyx_parallel_flow = fields.Selection([('offered', 'Offered'), ('registered', 'Registered')],
                                            copy=False, readonly=True, groups=ADMIN)
    telnyx_registration_due = fields.Datetime(copy=False, readonly=True, index='btree_not_null', groups=ADMIN)

    telnyx_queue_last_active = fields.Datetime(groups=ADMIN, copy=False, readonly=True)

    telnyx_registration_snapshot = fields.Json(copy=False, readonly=True, groups=ADMIN)

    def _telnyx_prepare_offer(self, sid, phones, *, sequential=False):
        """Carry the parent policy and wait for sibling events across phone offers."""
        if self and (sequential or len(phones) > 1) and not self.telnyx_parallel_flow:
            self.telnyx_parallel_flow = 'offered'
        return self.channels.filtered(lambda leg: leg.sid == sid)[:1]

    def _telnyx_confirm_dial_answer(self):
        # A failed sibling can be the only known child when Dial already
        # confirmed the bridge. Do not invent a winner or change any leg.
        if self.status not in CALL_END_STATUSES or self.status == 'completed':
            return
        parent = ((self.telnyx_queue_step or {}).get('parent')
                  if self.telnyx_queue_state == 'answered' else None)
        groups = {step['answered_parent'] for step in (self.telnyx_group_steps or {}).values()
                  if step.get('answered_parent')}
        if (parent or groups) and self.channels.filtered(
                lambda leg: (leg.id == parent or leg.sid in groups) and leg.status in CALL_END_STATUSES):
            self.status = 'completed'

    def register_call(self, channel, params):
        call = channel.call.sudo()
        if call.telnyx_registration_snapshot:
            # The grace period already elapsed. Only notify newly reported
            # missed recipients, without replaying the customer's history.
            if call.status != 'completed' and not call.answered_user:
                call._telnyx_register_timeout(channel, params)
            return
        step = call.telnyx_queue_step or {}
        groups = call.telnyx_group_steps or {}
        group_id = next((key for key, value in groups.items() if value.get('answered_parent')), None)
        if not group_id:
            group_id = next((key for key, value in groups.items() if not value.get('finished')), None)
        if group_id:
            step = groups[group_id]
        offered = group_id or (call.telnyx_queue_state in ('ringing', 'ended', 'answered') and step.get('agents'))
        if offered or call.telnyx_parallel_flow:
            if step.get('registered') or call.telnyx_parallel_flow == 'registered':
                return
            winner = step.get('answer_sid')
            # A winning child can be known before Dial, or Dial can omit its SID.
            # In both orders register once, only after the answering leg completes.
            if winner and not call.channels.filtered(lambda leg: leg.sid == winner and leg.status == 'completed'):
                return
            if not winner and not call.answered_user and call.channels.filtered(
                    lambda leg: not leg.parent_channel and leg.status == 'completed'):
                if not call.telnyx_registration_due:
                    call.telnyx_registration_due = fields.Datetime.now() + timedelta(minutes=2)
                return
            if not winner and not call.answered_user:
                # A failed parent can arrive before the first missed child.
                # Keep its note and notify only new recipients on later events.
                call.telnyx_registration_due = False
                return call._telnyx_register_timeout(channel, params)
            if group_id:
                call.telnyx_group_steps = {**groups, group_id: dict(step, registered=True)}
            elif offered:
                call.telnyx_queue_step = dict(step, registered=True)
            if call.telnyx_parallel_flow:
                call.telnyx_parallel_flow = 'registered'
        if call.telnyx_registration_due:
            call.telnyx_registration_due = False
        return super().register_call(channel, params)

    def _telnyx_register_timeout(self, channel, params):
        self.ensure_one()
        prior = self.telnyx_registration_snapshot
        partners = self.called_users.partner_id.ids
        if prior:
            if not set(partners).difference(prior['partners']):
                return
            channel = channel.with_context(telnyx_late_missed=True,
                                           telnyx_prior_missed_partners=tuple(prior['partners']))
        super(QueueCall, self).register_call(channel, params)
        self.telnyx_registration_snapshot = {'partners': partners}

    def _match_call_records(self):
        # Core has just aggregated the legs. Registration and the CRM and
        # Helpdesk rules must see the confirmed outcome before they run.
        if self.env.su:
            self._telnyx_confirm_dial_answer()
        return super()._match_call_records()

    @api.model
    def _expire_telnyx_queues(self):
        for call in self.sudo().search([
                ('telnyx_registration_due', '<=', fields.Datetime.now())], limit=200):
            call.telnyx_registration_due = False
            if (call.channels and all(leg.status in CALL_END_STATUSES for leg in call.channels)
                    and not (call.telnyx_queue_step or {}).get('answer_sid')
                    and not any(step.get('answer_sid') for step in (call.telnyx_group_steps or {}).values())):
                if call.telnyx_parallel_flow:
                    call.telnyx_parallel_flow = 'registered'
                call._telnyx_register_timeout(call.channels[:1], {})
        for call in self.sudo().search([
                ('telnyx_queue_state', 'in', OPEN),
                ('telnyx_queue_deadline', '<', fields.Datetime.now() - timedelta(seconds=30))
        ], limit=200):
            call._finish_queue('timeout')

    def _release_queue_agents(self):
        agents = self.env['connect.user'].with_context(active_test=False).search([
            ('telnyx_reserved_call', 'in', self.ids)])
        if agents:
            agents._set_queue_reservation()

    def _finish_queue(self, state, agent=None):
        self.ensure_one()
        if self.telnyx_queue_state not in OPEN:
            return
        self._release_queue_agents()
        end = min(fields.Datetime.now(), self.telnyx_queue_deadline)
        self.write({
            'telnyx_queue_last_active': end, 'telnyx_queue_state': state,
            'telnyx_queue_agent': agent.id if agent else False,
            'telnyx_queue_seconds': max(0, int((end - self.telnyx_queue_start).total_seconds())),
        })

    def _queue_channel_update(self, channel):
        self.ensure_one()
        step = self.telnyx_queue_step or {}
        state = self.telnyx_queue_state
        if not step or channel.call != self or state in ('timeout', 'overflow'):
            return
        if channel.id == step['parent'] and channel.status in CALL_END_STATUSES:
            self._finish_queue('ended')
            return
        if (channel.parent_channel.id != step['parent']
                or channel.status not in ('in-progress', 'completed')
                or channel.called_pbx_user.id not in step['agents']
                or (step.get('answer_sid') and step['answer_sid'] != channel.sid)):
            return
        if state == 'ringing':
            self._finish_queue('answered', channel.called_pbx_user)
        elif state in ('ended', 'answered') and not self.telnyx_queue_agent:
            # The parent or Dial action can finish before the winning leg
            # arrives. Reconcile only the last offer, without a new dispatch
            # or lease change. An ended call needs a confirmed completion.
            if state == 'ended' and channel.status != 'completed':
                return
            self.write({'telnyx_queue_state': 'answered',
                        'telnyx_queue_agent': channel.called_pbx_user.id})
        if not step.get('answer_sid') and self.telnyx_queue_agent == channel.called_pbx_user:
            self.telnyx_queue_step = dict(step, answer_sid=channel.sid)
        if (channel.status == 'completed' and self.telnyx_queue_agent == channel.called_pbx_user
                and channel.write_date and (not self.telnyx_queue_last_active
                                            or channel.write_date > self.telnyx_queue_last_active)):
            self.telnyx_queue_last_active = channel.write_date


class Queue(models.Model):
    _name = 'connect.telnyx.queue'
    _description = 'Telnyx Queue'
    _order = 'name, id'

    name = fields.Char(required=True)
    exten = fields.Many2one('connect.telnyx.exten', readonly=True, copy=False, ondelete='set null')
    ring_group = fields.Many2one('connect.telnyx.ring_group', ondelete='restrict', groups=ADMIN,
                                 help='First roster in the dialing order. Its recording setting is used.')
    extra_groups = fields.Many2many('connect.telnyx.ring_group', string='Additional groups',
                                    groups=ADMIN)
    direct_agents = fields.Many2many('connect.user', 'connect_telnyx_queue_agents_rel',
                                     'queue_id', 'employee_id', string='Individual agents', groups=ADMIN)
    require_login = fields.Boolean(string='Require sign-in')
    agent_codes = fields.Boolean(string='Enable agent dial codes')
    record_calls = fields.Boolean(string='Record queue calls',
                                  help='Also effective when no primary ring group is set.')
    paused = fields.Many2many('connect.user', string='Paused agents', groups=ADMIN)
    strategy = fields.Selection([
        ('all', 'Ring everyone'), ('ordered', 'In order'), ('rotate', 'Round robin'),
        ('idle', 'Longest idle'), ('fewest', 'Fewest answered'), ('random', 'Random'),
    ], required=True, default='ordered')
    capacity = fields.Integer(string='Maximum waiting', required=True, default=10)
    timeout = fields.Integer(string='Maximum wait (seconds)', required=True, default=60)
    ring_time = fields.Integer(string='Ring time (seconds)', required=True, default=12)
    retry = fields.Integer(string='Retry interval (seconds)', required=True, default=5)
    playlist = fields.Many2one('connect.telnyx.playlist', ondelete='restrict', groups=ADMIN)
    callback_employee = fields.Many2one(
        'connect.user', string='Callback owner', groups=ADMIN, ondelete='restrict',
        help='Choose a queue member to offer callers a return call on the first waiting turn.')
    callback_candidates = fields.Many2many('connect.user', compute='_compute_callback_candidates', groups=ADMIN)
    callback_minutes = fields.Integer('Call back within (minutes)', groups=ADMIN, default=30)
    callback_prompt = fields.Text(
        groups=ADMIN, default='For a callback within {minutes} minutes, press 1. Otherwise please hold.',
        help='Offer key 1. Use {minutes} for the configured deadline.')
    callback_confirmation = fields.Text(groups=ADMIN, default='Your callback has been requested. Goodbye.')
    overflow_exten = fields.Many2one('connect.telnyx.exten', ondelete='restrict', groups=ADMIN)
    timeout_exten = fields.Many2one('connect.telnyx.exten', ondelete='restrict', groups=ADMIN)
    schedule_id = fields.Many2one('connect.schedule', string='Working Schedule', ondelete='restrict')
    month_from = fields.Integer(default=1, required=True)
    month_to = fields.Integer(default=12, required=True)
    day_from = fields.Integer(default=1, required=True)
    day_to = fields.Integer(default=31, required=True)
    closed_exten = fields.Many2one('connect.telnyx.exten', ondelete='restrict', groups=ADMIN)
    closed_message = fields.Text(groups=ADMIN)
    revision = fields.Integer(copy=False, readonly=True, groups=ADMIN, group_operator=False)
    last_offered = fields.Many2one('connect.user', copy=False, readonly=True, groups=ADMIN)

    @api.constrains('ring_group', 'extra_groups', 'direct_agents')
    def _check_roster(self):
        for queue in self:
            if not (queue.ring_group or queue.extra_groups or queue.direct_agents):
                raise ValidationError('Assign at least one group or individual agent.')

    def _roster(self):
        self.ensure_one()
        groups = self.ring_group | self.extra_groups
        return groups.mapped('members.employee') | self.direct_agents

    @api.depends('ring_group.members.employee', 'extra_groups.members.employee', 'direct_agents')
    def _compute_callback_candidates(self):
        for queue in self:
            queue.callback_candidates = queue._roster().filtered(
                lambda agent: agent.active and agent.user.active and not agent.user.share
                and (agent.user.sudo().has_group('connect.group_user') or agent.user.sudo().has_group(ADMIN)))

    @api.constrains('callback_employee', 'callback_minutes', 'callback_prompt', 'callback_confirmation',
                    'ring_group', 'extra_groups', 'direct_agents')
    def _check_callback(self):
        for queue in self.filtered('callback_employee'):
            if queue.callback_employee not in queue.callback_candidates:
                raise ValidationError('Choose an active Connect user from this queue.')
            if not 1 <= queue.callback_minutes <= 1440:
                raise ValidationError('Choose a callback window between 1 and 1440 minutes.')
            if any(not 1 <= len((text or '').strip()) <= 160
                   for text in (queue.callback_prompt, queue.callback_confirmation)):
                raise ValidationError('Use a short prompt and confirmation, each up to 160 characters.')

    def action_open_callbacks(self):
        self._check_dispatch_access()
        action = self.env['ir.actions.actions']._for_xml_id('connect_telnyx.action_telnyx_callbacks')
        return dict(action, domain=[('queue_id', '=', self.id)])

    def _callback_offer(self, call):
        """Bind the spoken terms and intended recipient to this signed incoming call."""
        owner = self.callback_employee
        if (not owner or not call._telnyx_signed_event() or call.direction != 'incoming'
                or not E164.fullmatch(call.caller or '') or not call._telnyx_route_company()
                or owner not in self._roster() or not owner._telnyx_eligible_for_call(call)
                or not (owner.user.has_group('connect.group_user') or owner.user.has_group(ADMIN))):
            return False
        return tools.hmac(self.sudo().env, 'connect.telnyx.queue.callback', (
            self.id, owner.id, owner.user.id, call.id, call.caller, call._telnyx_route_company().id,
            self.callback_minutes, self.callback_prompt, self.callback_confirmation))

    def _accept_callback(self, call, step):
        if (not step.get('callback') or call.telnyx_queue_state != 'waiting'
                or call.telnyx_queue_deadline <= fields.Datetime.now()
                or step['callback'] != self._callback_offer(call)):
            return False
        # A previous commitment must never generate a second promise.
        _, created = self.env['connect.telnyx.callback']._from_queue(self, call)
        if not created:
            return False
        call._finish_queue('callback')
        return self._confirm_callback()

    def _confirm_callback(self):
        response = VoiceResponse()
        response.say(self.callback_confirmation)
        response.hangup()
        return response

    @api.constrains('capacity', 'timeout', 'ring_time', 'retry', 'month_from', 'month_to',
                    'day_from', 'day_to', 'overflow_exten', 'timeout_exten', 'closed_exten', 'exten')
    def _check_queue(self):
        check_ranges(self)
        for queue in self:
            if not (1 <= queue.capacity <= 100 and 5 <= queue.timeout <= 1800
                    and 5 <= queue.ring_time <= 120 and 1 <= queue.retry <= 60):
                raise ValidationError('Use 1–100 callers, 5–1800 seconds total, '
                                      '5–120 seconds ringing and 1–60 seconds between attempts.')
            for exten in queue.overflow_exten | queue.timeout_exten | queue.closed_exten:
                if not exten._stored_dst() or exten._stored_dst()._name == self._name:
                    raise ValidationError('Choose a configured destination outside queues.')

    def create_extension(self):
        self.ensure_one()
        check_access(self, 'write')
        return self.env['connect.telnyx.exten'].create_extension(self, self._name)

    def _waiting(self, now):
        return self.env['connect.call'].search([
            ('telnyx_queue_id', '=', self.id), ('telnyx_queue_state', 'in', OPEN),
            ('telnyx_queue_deadline', '>', now)], order='telnyx_queue_start, id')

    def _advance_revision(self):
        # Serialize admission and dispatch under Odoo's transaction retry.
        self.revision += 1
        self.flush_recordset(['revision'])

    def _ready_agents(self, now, call=None):
        users = self._roster() - self.paused
        if call:
            users = users._queue_recipients(call)
        users = users.filtered(lambda u: u.active and u.user.active and not u.user.share
                               and not u._telnyx_dnd_active()
                               and u._queue_presence(self)['state'] == 'ready')
        return users - users._queue_busy(now, call)

    def _candidates(self, call, users):
        if self.strategy == 'all' or not users:
            return users
        tried = call.telnyx_queue_step.get('tried', [])
        if self.strategy == 'rotate' and self.last_offered:
            order = self._roster().ids
            if self.last_offered.id in order:
                pos = order.index(self.last_offered.id) + 1
                users = self.env['connect.user'].browse(order[pos:] + order[:pos]) & users
        elif self.strategy in ('idle', 'fewest'):
            rows = group_rows(self.env['connect.call'], [
                ('telnyx_queue_id', '=', self.id), ('telnyx_queue_state', '=', 'answered'),
                ('telnyx_queue_agent', 'in', users.ids)], ['telnyx_queue_agent'],
                ['__count', 'telnyx_queue_last_active:max'])
            scores = {agent.id: (count if self.strategy == 'fewest' else last)
                      for agent, count, last in rows}
            users = users.sorted(key=lambda u: (u.id in scores, scores.get(u.id)))
        elif self.strategy == 'random':
            users = users.browse(random.sample(users.ids, len(users)))
        # Registration is checked later. An untried but offline agent must
        # not prevent another round through the reachable agents.
        return users.sorted(key=lambda user: user.id in tried)

    def _check_dispatch_access(self):
        self.ensure_one()
        if not (self.env.su or self.env.user.has_group(ADMIN)):
            raise AccessError('Only a Connect administrator can dispatch waiting calls.')
        check_access(self, 'write')

    def action_dispatch_board(self):
        self._check_dispatch_access()
        return {'type': 'ir.actions.client', 'tag': 'connect_telnyx.dispatch_board',
                'name': self.name, 'params': {'queue_id': self.id}}

    def _dispatch_agents(self, now):
        # Check occupancy across all calls without disclosing any hidden calls.
        eligible = self.sudo()._ready_agents(now)
        return self.env['connect.user'].search([
            ('id', 'in', eligible.ids), ('user.company_ids', 'in', self.env.companies.ids)])

    @staticmethod
    def _can_offer(call, now):
        step = call.telnyx_queue_step or {}
        if (call.telnyx_queue_state != 'waiting' or not step or step.get('offer')
                or call.telnyx_queue_deadline < now + timedelta(seconds=5)):
            return False
        parent = call.channels.filtered(lambda leg: leg.id == step.get('parent'))
        return bool(parent and parent.status not in CALL_END_STATUSES
                    and not call._telnyx_dial_ended(parent.sid))

    def dispatch_board(self):
        self._check_dispatch_access()
        now = fields.Datetime.now()
        # The administrator's normal company and call rules still apply.
        waiting = self._waiting(now)
        agents = self._dispatch_agents(now) if waiting else self.env['connect.user']
        rows = []
        for call in waiting:
            step = call.telnyx_queue_step or {}
            candidates = agents._queue_recipients(call) if self._can_offer(call, now) else agents.browse()
            rows.append({
                'id': call.id, 'index': step.get('index'), 'caller': call.caller or '',
                'state': 'requested' if step.get('offer') else call.telnyx_queue_state,
                'wait': max(0, int((now - call.telnyx_queue_start).total_seconds())),
                'remaining': max(0, int((call.telnyx_queue_deadline - now).total_seconds())),
                'agents': [{'id': a.id, 'name': a.display_name} for a in candidates],
            })
        return {'name': self.name, 'rows': rows, 'interval': self.retry}

    def offer_waiting_call(self, call_id, index, agent_id):
        """One targeted offer on the next Redirect, never an unsolicited outbound call."""
        self._check_dispatch_access()
        if any(type(key) is not int for key in (call_id, index, agent_id)):
            raise ValidationError('Select a waiting caller and a free agent.')
        call = self.env['connect.call'].search([
            ('id', '=', call_id), ('telnyx_queue_id', '=', self.id)], limit=1)
        if not call:
            raise AccessError('This call is not available in the selected queue.')
        check_access(call, 'write')
        now = fields.Datetime.now()
        if not self._can_offer(call, now) or call.telnyx_queue_step['index'] != index:
            raise UserError('This offer is no longer available. Refresh the waiting list.')
        agent = self._dispatch_agents(now).filtered(lambda a: a.id == agent_id)._queue_recipients(call)
        if not agent:
            raise UserError('Select an available agent in the same company.')
        self._advance_revision()
        # A spoken callback offer keeps the caller longer than a plain waiting turn.
        grace = 25 if call.telnyx_queue_step.get('callback') else 5
        until = min(call.telnyx_queue_deadline, now + timedelta(seconds=self.retry + grace))
        agent.sudo()._set_queue_reservation(call.id, until)
        call.telnyx_queue_step = dict(call.telnyx_queue_step, offer=agent.id)
        return True

    def _route_exit(self, call, state, request):
        call._finish_queue(state)
        target = self.overflow_exten if state == 'overflow' else self.timeout_exten
        call.telnyx_queue_step = dict(
            call.telnyx_queue_step, exit_event=self._exit_event(state, target, request),
            flow_exit=(call.telnyx_flow_cursor or {}).get('queue') == self.id)
        branch = call._flow_queue_exit(self, state, request)
        if branch is not None:
            return branch
        return self._render_exit(target, request) if target else hangup()

    def _replay_exit(self, call, state, request):
        target = self.overflow_exten if state == 'overflow' else self.timeout_exten
        if (call.telnyx_queue_state != state or request.get('CallStatus') in CALL_END_STATUSES
                or call._telnyx_dial_ended(request.get('CallSid'))
                or (call.telnyx_queue_step or {}).get('exit_event') != self._exit_event(state, target, request)):
            return hangup()
        if call.telnyx_queue_step.get('flow_exit'):
            return call._flow_queue_exit(self, state, request, replay=True)
        return self._render_exit(target, request) if target else hangup()

    def _exit_event(self, state, target, request):
        # Replay only the same exit without retaining keypad input.
        return tools.hmac(self.sudo().env, 'connect.telnyx.queue.exit', (
            self.id, state, target.id, request.get('CallSid'), str(request.get('step', '')),
            request.get('DialCallStatus'), request.get('DialCallSid') or request.get('DialCallSidLegacy'),
            request.get('Digits')))

    def _render_exit(self, target, request):
        clean = {k: v for k, v in request.items() if not k.startswith('Dial') and k != 'step'}
        return target.render(request=clean)

    def _response(self, call, *, replay=False):
        step = call.telnyx_queue_step
        base = self.env['connect.settings'].get_param('api_url')
        path = f'telnyx/webhook/{self._name}/call_action/{self.id}?step={step["index"]}'
        response = VoiceResponse()
        if step['agents']:
            adapter = self.env['connect.telnyx.callflow']
            users = self.env['connect.user'].browse(step['agents']).exists()._queue_recipients(call)
            if replay:
                now = fields.Datetime.now()
                users = users.filtered(lambda u: u.telnyx_reserved_call == call
                                       and u.telnyx_reserved_until and u.telnyx_reserved_until > now)
                users &= self._ready_agents(now, call)
            uris = adapter._get_ring_uris(users, step['caller'], allowed_flows=step.get('flows'),
                                          company=call._telnyx_route_company(),
                                          extension=step.get('extension', ''))
            if 'phones' in step:
                # A single SIP flow can include several independent phones.
                allowed = set(step['phones'])
                uris = [uri for uri in uris if self._phone_key(uri) in allowed]
            if uris:
                parent = self.env['connect.channel'].sudo().browse(step['parent'])
                response.append(adapter._build_dial(
                    base, step['caller'], uris, path, timeout=step['seconds'],
                    extension=step.get('extension', ''),
                    record_calls=self.record_calls or self.ring_group.record_calls,
                    parent=call._telnyx_prepare_offer(parent.sid, uris)))
                return response
            return hangup()
        seconds = step['seconds']
        if step.get('callback') and step['callback'] == self._callback_offer(call):
            # A silent Gather falls through to Redirect. Both paths use the
            # same cursor, so a replay cannot submit an earlier choice.
            url = callback_url(base, path)
            gather = response.append(Gather(input='dtmf', numDigits=1, timeout=min(5, seconds),
                                            action=url, method='POST'))
            gather.say(self.callback_prompt.replace('{minutes}', str(self.callback_minutes)))
            response.redirect(url, method='POST')
            return response
        if self.playlist.lines:
            lines = self.playlist.lines
            sound = lines[step['track'] % len(lines)].sound
            if sound.wav_seconds and sound.wav_seconds <= seconds:
                sound._play(response)
                seconds -= int(sound.wav_seconds)
        if seconds:
            response.pause(length=seconds)
        response.redirect(callback_url(base, path), method='POST')
        return response

    def _phone_key(self, uri):
        return tools.hmac(self.sudo().env, 'connect.telnyx.queue.phone', uri)

    def _dispatch(self, call, request, wait=False):
        now = fields.Datetime.now()
        remaining = int((call.telnyx_queue_deadline - now).total_seconds())
        if remaining <= 0:
            return self._route_exit(call, 'timeout', request)
        step = dict(call.telnyx_queue_step)
        step.pop('callback', None)
        step.pop('phones', None)
        requested = step.pop('offer', None)
        target = self.env['connect.user']
        if requested:
            agent = target.browse(requested).exists()
            if (agent and agent.telnyx_reserved_call == call and agent.telnyx_reserved_until
                    and agent.telnyx_reserved_until > now):
                target = agent
            call._release_queue_agents()
        step.update(index=step['index'] + 1, seconds=min(remaining, self.retry), agents=[])
        if not wait and remaining >= 5:
            first = self._waiting(now).filtered(lambda c: c.telnyx_queue_state == 'waiting')[:1]
            if first == call or target:
                # A deliberate second offer may target a previously tried
                # agent. The automatic rotation still prefers fresh agents.
                ready = self._ready_agents(now, call)
                target &= ready
                users = target | self._candidates(call, ready) if first == call else target
                adapter = self.env['connect.telnyx.callflow']
                agents = self.env['connect.user']
                deadline = monotonic() + REGISTRATION_BUDGET
                company = call._telnyx_route_company()
                flows = []
                phones = []
                for user in users:
                    uris = adapter._get_ring_uris(user, step['caller'], check_registration=True,
                                                 deadline=deadline, selected_flows=flows, company=company,
                                                 extension=step.get('extension', ''))
                    if uris:
                        phones.extend(self._phone_key(uri) for uri in uris)
                        agents |= user
                        if user == target or self.strategy != 'all':
                            break
                if agents:
                    if self.strategy == 'rotate' and agents != target:
                        self.last_offered = agents[0]
                    seconds = min(remaining, self.ring_time)
                    agents._set_queue_reservation(call.id, now + timedelta(seconds=seconds + 5))
                    tried = step.get('tried', [])
                    step.update(agents=agents.ids, seconds=seconds, flows=flows, phones=phones,
                                tried=([] if agents[0].id in tried else tried) + agents.ids)
        if not step['agents']:
            step['track'] += 1
            if remaining >= 10 and not step.get('callback_offered'):
                token = self._callback_offer(call)
                if token:
                    step.update(callback=token, callback_offered=True)
        call.write({'telnyx_queue_step': step,
                    'telnyx_queue_state': 'ringing' if step['agents'] else 'waiting'})
        return self._response(call)

    @api.private
    def render(self, request=None, params=None):
        self.ensure_one()
        check_access(self, 'write')
        request = request or {}
        call = self.env['connect.call']._telnyx_call_for_sid(request.get('CallSid'))
        if not call or call._telnyx_dial_ended(request.get('CallSid')):
            return hangup()
        if call.telnyx_queue_id:
            if call.telnyx_queue_id == self and call.telnyx_queue_state == 'overflow':
                return self._replay_exit(call, 'overflow', request)
            if (call.telnyx_queue_id == self and call.telnyx_queue_state in OPEN
                    and call.telnyx_queue_deadline > fields.Datetime.now()
                    and call.telnyx_queue_step['parent'] in call.channels.filtered(
                        lambda c: c.sid == request['CallSid']).ids):
                return self._response(call, replay=True)
            return hangup()
        closed = render_closed(self, request, params)
        if closed is not None:
            return closed
        caller = self.env['connect.user']._telnyx_caller(request)
        extension = self.env['connect.user']._telnyx_caller_extension(request)
        if not caller or '@' in caller:
            caller = self.env['connect.telnyx.outgoing_callerid'].search(
                [('is_default', '=', True)], limit=1).number
        parent = call.channels.filtered(lambda c: c.sid == request['CallSid'] and not c.parent_channel)
        if not caller or not parent:
            return hangup()
        self._advance_revision()
        now = fields.Datetime.now()
        full = len(self._waiting(now)) >= self.capacity
        call.write({'telnyx_queue_id': self.id, 'telnyx_queue_start': now,
                    'telnyx_queue_deadline': now + timedelta(seconds=self.timeout),
                    'telnyx_queue_state': 'waiting',
                    'telnyx_queue_step': {'parent': parent.id, 'caller': caller, 'extension': extension, 'index': -1,
                                          'agents': [], 'track': -1}})
        if full:
            return self._route_exit(call, 'overflow', request)
        return self._dispatch(call, request)

    @api.model
    @api.private
    def on_call_action(self, record_id, request):
        if not (self.env.su or self.env.user.has_group('connect.group_webhook')
                or self.env.user.has_group(ADMIN)):
            raise AccessError('Only Telnyx routing can advance the queue.')
        queue = self.sudo().browse(record_id).exists()
        call = self.env['connect.call']._telnyx_call_for_sid(request.get('CallSid'))
        if not queue or not call or call.telnyx_queue_id != queue:
            return hangup()
        step = call.telnyx_queue_step or {}
        if not step:
            return hangup()
        parent = self.env['connect.channel'].sudo().browse(step['parent']).exists()
        if not parent or parent.sid != request.get('CallSid'):
            return hangup()
        key = str(request.get('step', ''))
        if (step['agents'] and key == str(step['index'])
                and request.get('DialCallStatus') == 'completed'
                and call.telnyx_queue_state in ('ringing', 'ended')):
            # A completed parent is normal after a successful bridge. The
            # action identifies the winner even when its own event is late.
            if request.get('DialCallSid'):
                call.telnyx_queue_step = dict(step, answer_sid=request['DialCallSid'])
            if call.telnyx_queue_state == 'ended':
                call.telnyx_queue_state = 'answered'
            else:
                call._finish_queue('answered')
            call._telnyx_confirm_dial_answer()
            if request.get('DialCallSid'):
                winner = call.channels.filtered(lambda leg: leg.sid == request['DialCallSid'])
                if len(winner) == 1:
                    call._queue_channel_update(winner)
            return hangup()
        if call.telnyx_queue_state == 'timeout':
            return queue._replay_exit(call, 'timeout', request)
        if (call.telnyx_queue_state == 'callback' and step.get('callback') and key == str(step['index'])
                and request.get('Digits') == '1' and request.get('CallStatus') not in CALL_END_STATUSES
                and not call._telnyx_dial_ended(parent.sid)):
            # The first confirmation was lost. The request itself is already saved.
            return queue._confirm_callback()
        if call.telnyx_queue_state not in OPEN:
            return hangup()
        if (request.get('CallStatus') in CALL_END_STATUSES
                or call._telnyx_dial_ended(parent.sid)):
            call._finish_queue('ended')
            return hangup()
        if key != str(step['index']):
            if (step['index'] > 0 and key == str(step['index'] - 1)
                    and call.telnyx_queue_deadline > fields.Datetime.now()):
                return queue._response(call, replay=True)
            return hangup()
        ringing = bool(step['agents'])
        if ringing and not dial_outcome(request):
            call._finish_queue('ended')
            return hangup()
        queue._advance_revision()
        if ringing:
            call._release_queue_agents()
        elif request.get('Digits') == '1' and not request.get('DialCallStatus'):
            response = queue._accept_callback(call, step)
            if response:
                return response
        return queue._dispatch(call, request, wait=ringing)
