"""Named groups share the Telnyx phone and schedule adapters."""
import time

from odoo.addons.connect.compat import check_access
from odoo import api, fields, models
from odoo.exceptions import AccessError, ValidationError

from .schedule import check_ranges, render_closed
from .texml_response import VoiceResponse
from .utils import dial_outcome


def hangup():
    response = VoiceResponse()
    response.hangup()
    return response


class RingGroup(models.Model):
    _name = 'connect.telnyx.ring_group'
    _description = 'Telnyx Ring Group'
    _order = 'name, id'

    name = fields.Char(required=True)
    exten = fields.Many2one('connect.telnyx.exten', readonly=True, copy=False, ondelete='set null')
    members = fields.One2many('connect.telnyx.ring_group.member', 'group_id', copy=True,
                              groups='connect.group_admin')
    my_timeout = fields.Integer(string='My Ring Time (seconds)', compute='_compute_my_timeout')
    strategy = fields.Selection([('all', 'Ring everyone'), ('ordered', 'In order')],
                                required=True, default='all')
    timeout = fields.Integer(string='Group Timeout (seconds)', default=30, required=True)
    record_calls = fields.Boolean()
    fallback_exten = fields.Many2one('connect.telnyx.exten', string='If Unanswered', ondelete='restrict',
                                    groups='connect.group_admin')
    schedule_id = fields.Many2one('connect.schedule', string='Working Schedule', ondelete='restrict')
    month_from = fields.Integer(default=1, required=True)
    month_to = fields.Integer(default=12, required=True)
    day_from = fields.Integer(default=1, required=True)
    day_to = fields.Integer(default=31, required=True)
    closed_exten = fields.Many2one('connect.telnyx.exten', string='Closed Extension', ondelete='restrict',
                                  groups='connect.group_admin')
    closed_message = fields.Text(groups='connect.group_admin')

    @api.depends_context('uid')
    @api.depends('members.employee', 'members.timeout')
    def _compute_my_timeout(self):
        lines = self.env['connect.telnyx.ring_group.member'].search([
            ('group_id', 'in', self.ids), ('employee.user', '=', self.env.uid)])
        times = {line.group_id.id: line.timeout for line in lines}
        for group in self:
            group.my_timeout = times.get(group.id, 0)

    @api.constrains('timeout', 'month_from', 'month_to', 'day_from', 'day_to',
                    'closed_exten', 'fallback_exten', 'exten')
    def _check_settings(self):
        check_ranges(self)
        for group in self:
            if not 5 <= group.timeout <= 120:
                raise ValidationError('The group timeout must be 5 to 120 seconds.')
            for exten in group.closed_exten | group.fallback_exten:
                if not exten._stored_dst() or exten._stored_dst() == group:
                    raise ValidationError('Choose a configured extension outside this group.')

    def create_extension(self):
        self.ensure_one()
        check_access(self, 'write')
        return self.env['connect.telnyx.exten'].create_extension(self, self._name)

    def _save_step(self, call, step):
        if call:
            call.telnyx_group_steps = {**(call.telnyx_group_steps or {}), str(self.id): step}

    @api.private
    def render(self, request=None, params=None):
        self.ensure_one()
        check_access(self, 'write')
        request = request or {}
        path = self.env.context.get('telnyx_group_path', ())
        if self.id in path or len(path) >= 32:
            return hangup()
        closed = render_closed(self, request, params)
        if closed is not None:
            return closed
        call = self.env['connect.call']._telnyx_call_for_sid(request.get('CallSid'))
        current = (call.telnyx_group_steps or {}).get(str(self.id))
        if current:
            if call._telnyx_dial_ended(request.get('CallSid')):
                return hangup()
            if current.get('finished'):
                if (current.get('queue_fallback') == self._fallback_event(request)
                        and (call.telnyx_queue_id or request.get('attempt') is None)):
                    return self._fallback(request)
                return hangup()
            return self._ring(request, call, current, replay=True)
        parent = call.sudo().channels.filtered(lambda line: line.sid == request.get('CallSid'))[:1]
        step = {'capture_policy': parent.telnyx_capture_policy or self.env['connect.settings'].sudo().get_param(
                    'telnyx_recording_policy') or 'legacy',
                'order': self.members.ids, 'parallel': self.strategy == 'all',
                'deadline': int(time.time()) + self.timeout, 'index': 0}
        if call and call.telnyx_queue_state in ('timeout', 'overflow'):
            step['after_queue'] = (call.telnyx_queue_step or {}).get('parent')
        return self._ring(request, call, step)

    def _ring(self, request, call, step, replay=False):
        step = dict(step)
        caller = self.env['connect.user']._telnyx_caller(request)
        origin = self.env['connect.user'].get_user_by_telnyx_uri(caller)
        extension = self.env['connect.user']._telnyx_caller_extension(request)
        if not caller or '@' in caller:
            caller = self.env['connect.telnyx.outgoing_callerid'].sudo().search(
                [('is_default', '=', True)], limit=1).number
        adapter = self.env['connect.telnyx.callflow']
        remaining = step['deadline'] - int(time.time())
        ordered = step['order']
        index = step['index']
        members = {member.id: member for member in self.members}
        while caller and remaining >= 5 and index < len(ordered):
            batch = ordered if step['parallel'] else [ordered[index]]
            selected = [members[key] for key in batch if key in members]
            users = self.env['connect.user'].browse([line.employee.id for line in selected])
            users = (users - origin)._queue_recipients(call)
            uris = adapter._get_ring_uris(users, caller, company=call._telnyx_route_company(), extension=extension)
            if uris:
                timeout = remaining if step['parallel'] else min(remaining, selected[0].timeout)
                if not replay:
                    step['index'] = index
                    self._save_step(call, step)
                api_url = self.env['connect.settings'].sudo().get_param('api_url')
                response = VoiceResponse()
                response.append(adapter._build_dial(
                    api_url, caller, uris,
                    f'telnyx/webhook/{self._name}/call_action/{self.id}?step={index}',
                    timeout=timeout, extension=extension,
                    record_calls=self.record_calls, capture_policy=step.get('capture_policy'),
                    parent=call._telnyx_prepare_offer(
                        request.get('CallSid'), uris, sequential=not step['parallel'] and len(ordered) > 1)))
                return response
            if replay or step['parallel']:
                break
            index += 1
        if replay:
            return hangup()
        finished = {'finished': True}
        if self.fallback_exten and 'previous' in step:
            finished['fallback_event'] = self._fallback_event(request)
        elif self.fallback_exten and (step.get('after_queue') or request.get('attempt') is None):
            # No Dial was emitted. A retry arrives through the queue exit or
            # the original route, not the group's Dial action. Keep the
            # destination, but never let a menu lead back here in a loop.
            finished['queue_fallback'] = self._fallback_event(request)
        self._save_step(call, finished)
        return self._fallback(request)

    def _fallback_event(self, request):
        return {
            'parent': request.get('CallSid'), 'step': str(request.get('step', '')),
            'status': request.get('DialCallStatus'), 'extension': self.fallback_exten.id,
            'child': request.get('DialCallSid') or request.get('DialCallSidLegacy'),
        }

    def _fallback(self, request):
        if self.fallback_exten:
            path = self.env.context.get('telnyx_group_path', ())
            return self.fallback_exten.with_context(
                telnyx_group_path=path + (self.id,)).render(request=request)
        return hangup()

    @api.model
    @api.private
    def on_call_action(self, record_id, request):
        if not (self.env.su or self.env.user.has_group('connect.group_webhook')
                or self.env.user.has_group('connect.group_admin')):
            raise AccessError('Only Telnyx routing can advance a group call.')
        group = self.sudo().browse(record_id).exists()
        call = self.env['connect.call']._telnyx_call_for_sid(request.get('CallSid'))
        step = (call.telnyx_group_steps or {}).get(str(record_id))
        if not group or not step:
            return hangup()
        if step.get('finished'):
            if (step.get('fallback_event') == group._fallback_event(request) and dial_outcome(request)
                    and not call._telnyx_dial_ended(request.get('CallSid'))):
                return group._fallback(request)
            return hangup()
        key = str(request.get('step', ''))
        if key != str(step['index']) and ('previous' not in step or key != str(step['previous'])):
            return hangup()
        if key == str(step['index']) and request.get('DialCallStatus') == 'completed':
            group._save_step(call, {'finished': True, 'registered': step.get('registered', False),
                                    'answered_parent': request['CallSid'],
                                    'answer_sid': request.get('DialCallSid')})
            call._telnyx_confirm_dial_answer()
            return hangup()
        if not dial_outcome(request) or call._telnyx_dial_ended(request.get('CallSid')):
            group._save_step(call, {'finished': True})
            return hangup()
        if key != str(step['index']):
            return group._ring(request, call, step, replay=True)
        following = len(step['order']) if step['parallel'] else step['index'] + 1
        return group._ring(request, call, dict(step, previous=step['index'], index=following))


class RingGroupMember(models.Model):
    _name = 'connect.telnyx.ring_group.member'
    _description = 'Telnyx Ring Group Member'
    _order = 'sequence, id'

    group_id = fields.Many2one('connect.telnyx.ring_group', required=True, ondelete='cascade')
    employee = fields.Many2one('connect.user', required=True, ondelete='cascade')
    sequence = fields.Integer(default=10)
    timeout = fields.Integer(string='Ring Time (seconds)', default=15, required=True)

    @api.constrains('group_id', 'employee', 'timeout')
    def _check_member(self):
        for line in self:
            if not 5 <= line.timeout <= 120:
                raise ValidationError('The employee timeout must be 5 to 120 seconds.')
            if self.search_count([('group_id', '=', line.group_id.id),
                                  ('employee', '=', line.employee.id)]) > 1:
                raise ValidationError('Add each employee to the group only once.')
