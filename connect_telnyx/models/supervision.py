"""One employee-approved supervisor leg on an assigned live route (ADR-093)."""
from odoo.addons.connect import compat
from datetime import timedelta
import re
import secrets
from urllib.parse import quote

from odoo import api, fields, models, tools
from odoo.exceptions import AccessError, UserError, ValidationError


from .utils import has_errors

ADMIN = 'connect.group_admin'
SUPERVISOR = 'connect.group_reporting'
PRIVATE = 'base.group_no_one'
SIGNAL = 'connect_telnyx.supervision'
MODES = [('monitor', 'Listen'), ('whisper', 'Coach'), ('barge', 'Join')]
OPEN = ('asking', 'joining', 'active', 'unknown', 'ending')
FINAL = ('completed', 'failed', 'canceled', 'busy', 'no-answer')
LEG = re.compile(r'[a-zA-Z0-9_:=+-]{1,512}')


def _supervisor(employee):
    return bool(employee and employee.active and employee.user.active and not employee.user.share
                and employee.user.sudo().has_group(SUPERVISOR) and employee.telnyx_client_enabled
                and not employee.telnyx_practice and employee.telnyx_client_username)


def _validate_supervisors(routes):
    for employee in routes.sudo().mapped('supervisors'):
        if not _supervisor(employee):
            raise ValidationError('Select an active Connect Supervisor with a live Telnyx web phone.')


class SupervisedGroup(models.Model):
    _inherit = 'connect.telnyx.ring_group'

    supervisors = fields.Many2many('connect.user', 'tnx_group_supervisor_rel', 'group_id', 'employee_id',
                                   groups=ADMIN, copy=False, string='Supervisors')

    @api.constrains('supervisors')
    def _check_supervisors(self):
        _validate_supervisors(self)


class SupervisedQueue(models.Model):
    _inherit = 'connect.telnyx.queue'

    supervisors = fields.Many2many('connect.user', 'tnx_queue_supervisor_rel', 'queue_id', 'employee_id',
                                   groups=ADMIN, copy=False, string='Supervisors')

    @api.constrains('supervisors')
    def _check_supervisors(self):
        _validate_supervisors(self)


class Supervision(models.Model):
    _name = 'connect.telnyx.supervision'
    _description = 'Telnyx supervision request'
    _order = 'id desc'
    _rec_name = 'operator_id'

    company_id = fields.Many2one('res.company', required=True, index=True, ondelete='restrict')
    supervisor_id = fields.Many2one('res.users', required=True, index=True, ondelete='restrict')
    operator_id = fields.Many2one('res.users', required=True, ondelete='restrict', string='Employee')
    route_name = fields.Char(required=True)
    mode = fields.Selection(MODES, required=True)
    state = fields.Selection([
        ('asking', 'Awaiting employee'), ('joining', 'Calling supervisor'), ('active', 'Connected'),
        ('unknown', 'Connection unconfirmed'), ('ending', 'Stop requested'),
        ('declined', 'Declined'), ('expired', 'Expired'), ('canceled', 'Canceled'),
        ('ended', 'Disconnected'), ('unverified', 'End not verified'),
    ], required=True, index=True)
    decision_at = fields.Datetime(string='Employee response')
    connected_at = fields.Datetime()
    stop_at = fields.Datetime(string='Stop requested')
    stopped_by = fields.Many2one('res.users', ondelete='set null')
    ended_at = fields.Datetime()
    deadline = fields.Datetime(required=True)
    channel_id = fields.Many2one('connect.channel', ondelete='set null', index=True, groups=PRIVATE)
    supervisor_phone = fields.Many2one('connect.user', ondelete='set null', groups=PRIVATE)
    origin = fields.Char(groups=PRIVATE)
    binding = fields.Char(groups=PRIVATE)
    account_ref = fields.Char(groups=PRIVATE)
    reference = fields.Char(groups=PRIVATE, index=True)
    remote_sid = fields.Char(groups=PRIVATE)
    next_check = fields.Datetime(groups=PRIVATE)

    @api.model_create_multi
    def create(self, vals_list):
        if not self.env.su:
            raise AccessError('Use the live supervision controls.')
        return super().create(vals_list)

    def write(self, vals):
        if not self.env.su:
            raise AccessError('Supervision records are maintained by call controls.')
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _keep_history(self):
        raise AccessError('Keep supervision history for review.')

    @api.model
    def _my_phone(self):
        if self.env.user.share or not self.env.user.has_group(SUPERVISOR):
            raise AccessError('The Connect Supervisor role is required.')
        phone = self.env['connect.user'].sudo().search([('user', '=', self.env.uid)], limit=2)
        if len(phone) != 1 or not _supervisor(phone):
            raise AccessError('Enable your Telnyx web phone before supervising a call.')
        return phone

    @api.model
    def _check_transfer(self, channel):
        if compat.search_count(self.sudo(), [('channel_id', '=', channel.id), ('state', 'in', OPEN)], limit=1):
            raise UserError('Stop supervision before transferring the call.')

    @api.model
    def _scope(self, leg, phone):
        """Check the winning offer as well as today's membership."""
        if not leg or not _supervisor(phone):
            return False
        agent, call = leg.called_pbx_user, leg.call
        company = call.routing_company_id
        if (not company or company not in phone.user.company_ids or not agent or agent == phone
                or agent.user == phone.user or not agent.active or not agent.user.active or agent.user.share
                or company not in agent.user.company_ids or not agent.user.has_group('connect.group_user')
                or not leg._active_operator() or leg.telnyx_forward_status or leg.telnyx_hosted
                or call.status != 'in-progress' or call.telnyx_consult_source
                or leg.parent_channel.parent_channel or not leg.parent_channel.telnyx_capture_verified
                or (call.answered_user and call.answered_user != agent.user)
                or (call.answered_pbx_user and call.answered_pbx_user != agent)
                or leg.telnyx_consult_stage in ('dialing', 'waiting', 'joining', 'connected', 'uncertain')):
            return False
        # The shared ledger normally records the winner only at completion.
        # Never choose between two connected legs, even for the same employee.
        if call.channels.filtered(lambda line: line.parent_channel and line.status == 'in-progress') != leg:
            return False
        reader = leg.with_user(agent.user).with_context(allowed_company_ids=[company.id])
        if reader._telnyx_browser_leg({'channel_sid': leg.sid}) != leg:
            return False
        queue = call.telnyx_queue_id
        if queue and call.telnyx_queue_state not in ('timeout', 'overflow'):
            step = call.telnyx_queue_step or {}
            if (call.telnyx_queue_state != 'answered' or call.telnyx_queue_agent != agent
                    or step.get('parent') != leg.parent_channel.id or agent.id not in step.get('agents', [])
                    or (step.get('answer_sid') and step['answer_sid'] != leg.sid)
                    or phone not in queue.supervisors or agent not in queue._roster()):
                return False
            return queue
        steps = [(key, step) for key, step in (call.telnyx_group_steps or {}).items() if not step.get('finished')]
        if len(steps) != 1:
            return False
        key, step = steps[0]
        # Only a new group offer issued after the queue exit can take over.
        if queue and (step.get('after_queue') != leg.parent_channel.id
                      or (call.telnyx_queue_step or {}).get('parent') != leg.parent_channel.id):
            return False
        if not key.isdecimal():
            return False
        group = leg.env['connect.telnyx.ring_group'].browse(int(key)).exists()
        if not group or phone not in group.supervisors:
            return False
        order, index = step.get('order', []), step.get('index', 0)
        offered = order if step.get('parallel') else order[index:index + 1]
        return group if any(line.id in offered and line.employee == agent for line in group.members) else False

    @api.model
    def _configuration(self, phone):
        settings = phone.env['connect.settings']
        if not settings.get_param('telnyx_verify_requests') or settings._telnyx_binding_state() != 'ready':
            return False
        account = settings.get_param('telnyx_account_sid')
        app = phone.env['connect.telnyx.texml'].search([
            ('code_type', '=', 'model_method'), ('model', '=', 'connect.telnyx.number'),
            ('method', '=', 'route_call'), ('sid', '!=', False)], limit=1)
        cid = phone.telnyx_outgoing_callerid.number
        if not app or not account or not re.fullmatch(r'\+[1-9][0-9]{6,14}', cid or ''):
            return False
        return account, app.sid, cid

    @api.model
    def _available(self, phone):
        lines = self.env['connect.channel'].sudo().search([
            ('call.routing_company_id', 'in', self.env.companies.ids),
            ('status', '=', 'in-progress'), ('parent_channel', '!=', False),
            ('telnyx_capture_verified', '=', True), ('called_pbx_user', '!=', False),
            ('telnyx_forward_status', '=', False)], order='id desc', limit=200)
        for leg in lines:
            scope = self._scope(leg, phone)
            if scope:
                key = tools.hmac(leg.env, 'connect.telnyx.supervision.request',
                                 (phone.id, leg.id, leg.sid, scope._name, scope.id, leg.called_user.id,
                                  leg.call.routing_company_id.id))
                yield key, leg, scope

    def _lock(self):
        self.ensure_one()
        self.flush()
        self.env.cr.execute('SELECT id FROM connect_telnyx_supervision WHERE id=%s FOR UPDATE', [self.id])
        compat.invalidate_recordset(self)

    def _notify(self):
        for partner in (self.supervisor_id | self.operator_id).partner_id:
            self.env['bus.bus']._sendone(partner, SIGNAL, {})

    def _snapshot(self):
        if not self or self.state not in OPEN:
            return False
        return {'id': self.id, 'employee': self.operator_id.name, 'supervisor': self.supervisor_id.name,
                'mode': self.mode, 'state': self.state, 'route': self.route_name}

    @api.model
    def supervision_board(self):
        phone = self._my_phone()
        pending = self.sudo().search([('supervisor_id', '=', self.env.uid),
                                     ('company_id', 'in', self.env.companies.ids), ('state', 'in', OPEN)], limit=1)
        if pending:
            pending._refresh()
        configured = bool(self._configuration(phone))
        return {'configured': configured, 'current': pending._snapshot(),
                'employees': [] if not configured or pending.state in OPEN else [
                    {'key': key, 'name': leg.called_user.name, 'route': scope.name}
                    for key, leg, scope in self._available(phone)]}

    @api.model
    def request_supervision(self, key, mode):
        phone = self._my_phone()
        if not isinstance(mode, str) or mode not in dict(MODES) or not self._configuration(phone):
            raise UserError('Check the mode, account, signed webhooks and supervisor caller ID.')
        match = next(((leg, route) for token, leg, route in self._available(phone) if token == key), None)
        if not match:
            raise AccessError('Select a live call on an assigned queue or ring group.')
        leg, route = match
        phone.flush()
        self.env.cr.execute('SELECT id FROM connect_user WHERE id=%s FOR UPDATE', [phone.id])
        leg._consult_lock()
        service = self.sudo().with_context({})
        if self._scope(leg, phone) != route or compat.search_count(service, [
                ('state', 'in', OPEN), '|', ('channel_id', '=', leg.id),
                ('supervisor_id', '=', self.env.uid)], limit=1):
            raise UserError('Another request is pending or the line has changed. Refresh first.')
        request = service.create({
            'company_id': leg.call.routing_company_id.id, 'channel_id': leg.id, 'supervisor_phone': phone.id,
            'supervisor_id': self.env.uid, 'operator_id': leg.called_user.id, 'route_name': route.name,
            'origin': '%s,%s' % (route._name, route.id), 'reference': secrets.token_urlsafe(24),
            'mode': mode, 'state': 'asking', 'deadline': fields.Datetime.now() + timedelta(seconds=30),
        })
        request.binding = request._identity()
        request._notify()
        return request._snapshot()

    def _identity(self):
        phone = self.supervisor_phone
        return tools.hmac(self.env, 'connect.telnyx.supervision.scope', (
            self.reference, self.mode, self.channel_id.sid, self.operator_id.id, self.company_id.id,
            self.supervisor_id.id, phone.id, phone.telnyx_client_username, self.origin,
            self._configuration(phone), self.env['connect.settings']._telnyx_installation_key()))

    def _valid(self):
        leg, phone = self.channel_id, self.supervisor_phone
        route = self._scope(leg, phone)
        return bool(route and leg.called_user == self.operator_id and phone.user == self.supervisor_id
                    and self.company_id == leg.call.routing_company_id and self._configuration(phone)
                    and self.origin == '%s,%s' % (route._name, route.id) and self.binding == self._identity())

    def _transition(self, state, **values):
        if state not in OPEN:
            values.update(ended_at=fields.Datetime.now(), next_check=False)
        self.write(dict(values, state=state))
        self._notify()

    def _account(self):
        settings = self.env['connect.settings']
        return tools.hmac(self.env, 'connect.telnyx.supervision.account',
                          (settings._telnyx_installation_key(), settings.get_param('telnyx_account_sid')))

    def _calls_path(self):
        account = self.env['connect.settings'].get_param('telnyx_account_sid')
        return 'texml/Accounts/{}/Calls'.format(quote(account, safe=''))

    @api.model
    def _supervisor_application(self, params):
        """A TeXML instruction fetch can arrive even without status callbacks."""
        reference = params.get('SipHeader_X-Connect-Coach')
        if (params.get('Direction') != 'outbound-api' or params.get('CallStatus') != 'in-progress'
                or not isinstance(reference, str) or not re.fullmatch(r'[A-Za-z0-9_-]{32}', reference)
                or not self.env['connect.call']._telnyx_signed_event()):
            return False
        request = self.sudo().search([('reference', '=', reference)], limit=2)
        if len(request) != 1 or not request.decision_at or not request.account_ref:
            return False
        request._lock()
        phone = request.supervisor_phone
        config = phone and request._configuration(phone)
        if (not config or request.account_ref != request._account()
                or config != (params.get('AccountSid'), params.get('ConnectionId'), params.get('From'))
                or not phone.telnyx_client_username
                or params.get('To') != phone._telnyx_credential_uri(phone.telnyx_client_username)):
            return False
        # Never learn a hangup target from a SIP header. Only the response to
        # our outbound command can establish the separate supervisor SID.
        if (request.state in ('joining', 'unknown') and request.remote_sid
                and request.remote_sid == params.get('CallSid')
                and fields.Datetime.now() < request.deadline and request._valid()):
            request._transition('active', connected_at=request.connected_at or fields.Datetime.now())
        return True

    def _remote_state(self, stop=False):
        settings = self.env['connect.settings']
        if (not self.remote_sid or self.remote_sid in (self.channel_id.sid, self.channel_id.parent_channel.sid)
                or self.account_ref != self._account() or settings._telnyx_binding_state() != 'ready'):
            return False
        path = self._calls_path() + '/' + quote(self.remote_sid, safe='')
        try:
            if stop:
                data = settings._telnyx_api_request(
                    'POST', path, payload={'Status': 'completed'}, form=True, timeout=4)
            else:
                data = settings._telnyx_api_request('GET', path, timeout=4)
        except UserError:
            return False
        if (has_errors(data) or data.get('account_sid') != settings.get_param('telnyx_account_sid')
                or data.get('sid') != self.remote_sid):
            return False
        return data.get('status')

    def _stop(self, user_id=False):
        if self.state not in OPEN:
            return
        now = fields.Datetime.now()
        if self.state == 'asking':
            self._transition('canceled', stop_at=now, stopped_by=user_id)
            return
        if self.state == 'ending' and self._remote_state() in FINAL:
            self._transition('ended')
            return
        if self.state != 'ending':
            self._transition('ending', stop_at=now, stopped_by=user_id)
        # Repeated termination targets the same leg, never another live call.
        if self._remote_state(stop=True) in FINAL:
            self._transition('ended')
        elif now >= self.deadline:
            # Telnyx rejects a hangup of a leg that its time limit already ended.
            self._transition('ended' if self._remote_state() in FINAL else 'unverified')
        else:
            self.next_check = now + timedelta(seconds=8)

    def _refresh(self):
        self._lock()
        now = fields.Datetime.now()
        if self.state not in OPEN:
            return
        if self.state == 'asking' and now >= self.deadline:
            self._transition('expired')
        elif self.state == 'ending':
            if not self.next_check or now >= self.next_check or now >= self.deadline:
                self._stop()
        elif now >= self.deadline or not self._valid():
            self._stop()
        elif self.remote_sid and (not self.next_check or self.next_check <= now):
            status = self._remote_state()
            if status in FINAL:
                self._transition('ended')
            else:
                self.next_check = now + timedelta(seconds=8)
                if status == 'in-progress' and self.state != 'active':
                    self._transition('active', connected_at=self.connected_at or now)
                elif status not in ('in-progress', 'ringing', 'queued') and self.state != 'unknown':
                    self._transition('unknown')

    @api.model
    def _expire_supervision(self):
        for request in self.sudo().search([('state', 'in', OPEN)], order='deadline', limit=60):
            request._refresh()

    @api.model
    def supervision_notice(self, channel_sid):
        if not isinstance(channel_sid, str) or not 1 <= len(channel_sid) <= 512 or self.env.user.share:
            return False
        request = self.sudo().search([('operator_id', '=', self.env.uid), ('channel_id.sid', '=', channel_sid),
                                      ('company_id', 'in', self.env.companies.ids), ('state', 'in', OPEN)], limit=1)
        if not request:
            return False
        request._refresh()
        return request._snapshot()

    @api.model
    def supervisor_line(self, reference):
        """The SIP hint identifies our own inbound call, never a target to dial."""
        if not isinstance(reference, str) or len(reference) != 32:
            return False
        request = self.sudo().search([('reference', '=', reference), ('supervisor_id', '=', self.env.uid),
                                      ('company_id', 'in', self.env.companies.ids),
                                      ('state', 'in', ('joining', 'unknown', 'active'))], limit=1)
        if not request:
            return False
        request._refresh()
        return request._snapshot() if request.state in ('joining', 'active', 'unknown') else False

    @api.model
    def _own(self, request_id):
        if type(request_id) is not int or request_id < 1 or self.env.user.share:
            raise AccessError('Select a supervision request.')
        request = self.sudo().browse(request_id).exists()
        if not request or self.env.uid not in (request.operator_id.id, request.supervisor_id.id):
            raise AccessError('Select your own supervision request.')
        request._lock()
        return request

    @api.model
    def stop_supervision(self, request_id):
        request = self._own(request_id)
        if request.state != 'ending':
            request._stop(self.env.uid)
        return request._snapshot()

    @api.model
    def answer_supervision(self, request_id, channel_sid, mode, accept):
        if type(accept) is not bool or not isinstance(channel_sid, str) or not 1 <= len(channel_sid) <= 512:
            raise AccessError('Confirm this request on the answering phone.')
        # Commit the employee's exact decision before contacting Telnyx.
        with self.env.registry.cursor() as cr:
            service = api.Environment(cr, self.env.uid, self.env.context)[self._name]
            request = service._own(request_id)
            if (request.operator_id.id != self.env.uid or request.mode != mode
                    or request.state != 'asking' or request.channel_id.sid != channel_sid
                    or request.company_id not in service.env.companies):
                raise AccessError('This request no longer matches the call.')
            now = fields.Datetime.now()
            if now >= request.deadline:
                request._transition('expired')
                return False
            if not accept:
                request._transition('declined', decision_at=now)
                return False
            if not request._valid():
                request._transition('canceled')
                return False
            phone = request.supervisor_phone
            account, app, cid = request._configuration(phone)
            path, reference = request._calls_path(), request.reference
            params = {'ApplicationSid': app, 'SuperviseCallSid': request.channel_id.sid,
                      'SupervisingRole': mode, 'From': cid, 'Timeout': 15, 'TimeLimit': 120,
                      'To': phone._telnyx_credential_uri(phone.telnyx_client_username,
                                                        [('X-Connect-Coach', reference)])}
            request._transition('joining', decision_at=now, deadline=now + timedelta(seconds=150),
                                account_ref=request._account())
        try:
            result = self.env['connect.settings'].sudo()._telnyx_api_request(
                'POST', path, payload=params, idempotency_key=reference, timeout=6)
        except UserError:
            result = {}
        if has_errors(result):
            result = {}
        elif isinstance(result.get('data'), dict):
            result = result['data']
        sid = result.get('sid') if isinstance(result, dict) else False
        with self.env.registry.cursor() as cr:
            request = api.Environment(cr, self.env.uid, self.env.context)[self._name].sudo().browse(request_id)
            request._lock()
            if (isinstance(sid, str) and LEG.fullmatch(sid)
                    and sid not in (channel_sid, request.channel_id.parent_channel.sid)
                    and result.get('account_sid', account) == account
                    and isinstance(result.get('to', params['To']), str)
                    and result.get('to', params['To']).partition('?')[0] == params['To'].partition('?')[0]):
                request.remote_sid = sid
            if request.state == 'ending' or not request._valid():
                request._stop()
            elif request.state == 'joining' and not request.remote_sid:
                request._transition('unknown')
            return request._snapshot()

    def init(self):
        # Row locks alone cannot exclude simultaneous inserts from two tabs
        # on PostgreSQL's repeatable-read isolation level.
        self.env.cr.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS tnx_supervision_open_leg
            ON connect_telnyx_supervision (channel_id) WHERE ended_at IS NULL
        """)
        self.env.cr.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS tnx_supervision_open_phone
            ON connect_telnyx_supervision (supervisor_id) WHERE ended_at IS NULL
        """)
