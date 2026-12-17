"""Personal queue presence without granting write access to the queue."""
from datetime import timedelta
import re
from time import monotonic

from psycopg2.extras import Json

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.addons.connect.models.call import CALL_END_STATUSES

from .queue import ADMIN
from .texml_response import VoiceResponse
from .utils import REGISTRATION_BUDGET

SIGNED_DOMAIN = object()
AGENT_CODE = re.compile(r'\*(71|72|73|74)\*([0-9]{1,15})')
ACTIONS = {'71': 'ready', '72': 'out', '73': 'paused', '74': 'ready'}


class QueueAgent(models.Model):
    _inherit = 'connect.user'

    telnyx_queue_presence = fields.Json(groups=ADMIN, copy=False, readonly=True)

    def _queue_presence(self, queue):
        self.ensure_one()
        entry = (self.telnyx_queue_presence or {}).get(str(queue.id))
        if entry and entry.get('owner') == self.user.id:
            return entry
        return {'state': 'out' if queue.require_login else 'ready', 'revision': 0,
                'reason': '', 'since': False}

    def _change_queue_presence(self, queue, state, reason, revision=None):
        self.ensure_one()
        queue.ensure_one()
        if (not self.active or not self.user.active or self.user.share
                or self not in queue._roster()):
            raise AccessError('You are not assigned to this queue.')
        if state not in ('ready', 'out', 'paused') or not isinstance(reason, str):
            raise ValidationError('Choose a queue status.')
        reason = ' '.join(reason.split()) if state == 'paused' else ''
        if state == 'paused' and not 1 <= len(reason) <= 100:
            raise ValidationError('Enter a pause reason of up to 100 characters.')
        current = self._queue_presence(queue)
        if revision is not None and revision != current['revision']:
            raise UserError('Your queue status changed in another window. Refresh and try again.')
        if state == 'paused' and current['state'] == 'out':
            raise UserError('Sign in before starting a pause.')
        if state == current['state'] and reason == current['reason']:
            return
        entry = {'state': state, 'reason': reason, 'owner': self.user.id,
                 'since': fields.Datetime.to_string(fields.Datetime.now()),
                 'revision': current['revision'] + 1}
        # As for reservations, do not edit res.groups on an availability change.
        # The employee row is the conflict boundary for two simultaneous tabs.
        self.check_access('write')
        columns = ['telnyx_queue_presence']
        self.flush_recordset(columns)
        self.env.cr.execute("""
            UPDATE connect_user SET telnyx_queue_presence = %s WHERE id = %s
        """, [Json({**(self.telnyx_queue_presence or {}), str(queue.id): entry}), self.id])
        self.invalidate_recordset(columns)
        self.modified(columns)

    def _queue_busy(self, now, call=None):
        reserved = self.filtered(lambda u: u.telnyx_reserved_call and u.telnyx_reserved_until
                                 and u.telnyx_reserved_until > now)
        if not self:
            return self
        domain = [
            '|', '&', ('status', '=', 'in-progress'), ('write_date', '>', now - timedelta(hours=4)),
            '&', ('status', 'in', ['ringing', 'initiated']), ('write_date', '>', now - timedelta(minutes=3)),
            '|', ('called_pbx_user', 'in', self.ids), ('caller_pbx_user', 'in', self.ids)]
        if call:
            domain.append(('call', '!=', call.id))
        busy = self.env['connect.channel'].search(domain).filtered(
            lambda leg: not leg.parent_channel or leg.parent_channel.status not in CALL_END_STATUSES)
        return reserved | busy.mapped('called_pbx_user') | busy.mapped('caller_pbx_user')

    def _queue_device_status(self):
        self.ensure_one()
        devices = {}
        deadline = monotonic() + REGISTRATION_BUDGET
        for kind in ('client', 'sip'):
            phones = self._telnyx_usernames(kind)
            if not phones:
                if self[f'telnyx_{kind}_enabled']:
                    devices[kind] = 'unconfigured'
                continue
            states = set()
            for username in phones:
                remaining = deadline - monotonic()
                if remaining <= 0:
                    states.add('unknown')
                    break
                try:
                    status = self._telnyx_registration_status(username, timeout=remaining)
                except ValidationError:
                    status = None
                if isinstance(status, dict):
                    if status.get('registered') is True or status.get('sip_registration_status') == 'registered':
                        states.add('online')
                        break
                    if status.get('registered') is False or status.get('sip_registration_status') in (
                            'not_registered', 'unregistered'):
                        states.add('offline')
                        continue
                states.add('unknown')
            devices[kind] = next(key for key in ('online', 'unknown', 'offline') if key in states)
        return devices


class QueueCommand(models.Model):
    _inherit = 'connect.call'

    telnyx_queue_command = fields.Char(groups=ADMIN, copy=False, readonly=True)


class AgentDesk(models.Model):
    _inherit = 'connect.telnyx.queue'

    @api.model
    def _my_agent(self):
        if not (self.env.user.has_group('connect.group_user') or self.env.user.has_group(ADMIN)):
            raise AccessError('Only Connect employees can use the queue desk.')
        return self.env['connect.user'].sudo().search([
            ('user', '=', self.env.uid), ('user.active', '=', True), ('user.share', '=', False)
        ], limit=1)

    @api.model
    def my_queues(self, check_devices=False):
        agent = self._my_agent()
        if not agent:
            return {'queues': [], 'devices': {}}
        # Apply the user's queue rules before looking at private rosters.
        # Administrators can read all queues but participate only in their own.
        queues = self.search([]).sudo().filtered(lambda q: agent in q._roster())
        now = fields.Datetime.now()
        result = {'queues': [], 'busy': agent in agent._queue_busy(now),
                  'dnd': agent._telnyx_dnd_active()}
        if check_devices:
            result['devices'] = agent._queue_device_status() if queues else {}
        for queue in queues:
            presence = agent._queue_presence(queue)
            waiting = queue._waiting(now)
            result['queues'].append({
                'id': queue.id, 'name': queue.name, 'number': queue.exten.number or '',
                'state': presence['state'], 'reason': presence['reason'],
                'since': presence['since'], 'revision': presence['revision'],
                'admin_paused': agent in queue.paused,
                'waiting': len(waiting), 'capacity': queue.capacity,
                'codes': bool(queue.agent_codes and re.fullmatch(r'[0-9]{1,15}', queue.exten.number or '')
                              and queue.env['connect.settings'].get_param('telnyx_verify_requests')),
            })
        return result

    @api.model
    def set_my_queue_status(self, queue_id, state, revision, reason=''):
        agent = self._my_agent()
        if not agent or type(queue_id) is not int or type(revision) is not int:
            raise AccessError('Select one of your queues.')
        queue = self.search([('id', '=', queue_id)], limit=1)
        if not queue:
            raise AccessError('Select one of your queues.')
        agent._change_queue_presence(queue.sudo(), state, reason, revision)
        return self.my_queues()

    @api.model
    def _agent_dial_code(self, code, subdomain, request):
        match = AGENT_CODE.fullmatch(code)
        if not match:
            return None
        queue = self.sudo().search([
            ('exten.number', '=', match[2]), ('agent_codes', '=', True)], limit=1)
        if not queue:
            return None
        response = VoiceResponse()
        message = 'Queue command unavailable.'
        if (self.env.context.get('telnyx_signed_domain') is SIGNED_DOMAIN
                and self.env.uid == self.env.ref('connect.user_connect_webhook').id
                and request.get('Direction') == 'inbound' and not request.get('ParentCallSid')):
            caller = self.env['connect.user']._telnyx_caller(request)
            agent = self.env['connect.user'].sudo().get_user_by_telnyx_uri(caller)
            call = self.env['connect.call']._telnyx_call_for_sid(request.get('CallSid'))
            if (agent and agent.user.active and not agent.user.share
                    and agent.telnyx_domain.subdomain == subdomain and agent in queue._roster()
                    and call and call.caller_pbx_user == agent):
                if call.telnyx_queue_command:
                    message = call.telnyx_queue_command
                else:
                    state = ACTIONS[match[1]]
                    if state == 'paused' and agent._queue_presence(queue)['state'] == 'out':
                        message = 'Sign in before starting a pause.'
                    else:
                        agent._change_queue_presence(queue, state, 'Break')
                        message = {'ready': 'Signed in.', 'out': 'Signed out.',
                                   'paused': 'Paused.'}[state]
                        if state == 'ready' and agent in queue.paused:
                            message += ' An administrator has paused your offers.'
                    call.telnyx_queue_command = message
        response.say(message)
        response.hangup()
        return response.to_xml()
