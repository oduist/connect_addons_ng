import logging
from datetime import timedelta
from urllib.parse import urljoin

from odoo import api, fields, models, release
from odoo.exceptions import ValidationError
from odoo.addons.connect.models.channel import CALL_END_STATUSES
from twilio.base.exceptions import TwilioRestException
from twilio.twiml.voice_response import VoiceResponse

_logger = logging.getLogger(__name__)
HANGUP = '<Response><Hangup/></Response>'


class Queue(models.Model):
    _name = 'connect.twilio.queue'
    _description = 'Twilio call queue'
    _order = 'name'

    name = fields.Char(required=True, copy=False)
    sid = fields.Char('Queue SID', readonly=True, copy=False)
    agents = fields.Many2many('connect.user')
    strategy = fields.Selection([
        ('ring_all', 'Ring all'), ('round_robin', 'Round robin'),
        ('longest_idle', 'Longest idle'),
    ], required=True, default='ring_all')
    ring_timeout = fields.Integer(default=20, required=True)
    wait_app = fields.Many2one('connect.twilio.twiml', ondelete='restrict')
    connect_app = fields.Many2one('connect.twilio.twiml', ondelete='restrict')
    disconnect_app = fields.Many2one('connect.twilio.twiml', ondelete='restrict')
    timeout_app = fields.Many2one('connect.twilio.twiml', ondelete='restrict', string='On wait timeout')
    overflow_app = fields.Many2one('connect.twilio.twiml', ondelete='restrict', string='When full')
    exit_app = fields.Many2one('connect.twilio.twiml', ondelete='restrict', string='On requested exit')
    wait_limit = fields.Integer('Maximum wait (seconds)', default=0,
        help='Zero means unlimited. Checked each time Twilio requests the wait instructions.')
    exit_digit = fields.Char('Exit digit', help='Offer a keypad exit in the built-in waiting prompt.')
    record_calls = fields.Boolean()
    exten = fields.Many2one('connect.twilio.exten', readonly=True, copy=False)
    exten_number = fields.Char(related='exten.number')
    action_url = fields.Char(compute='_get_urls')
    wait_url = fields.Char(compute='_get_urls')
    entry_ids = fields.One2many('connect.twilio.queue.entry', 'queue_id')

    if release.version_info[0] >= 19:
        _name_unique = models.Constraint('UNIQUE(name)', 'Use a distinct Twilio queue name.')
    else:
        _sql_constraints = [('name_unique', 'UNIQUE(name)', 'Use a distinct Twilio queue name.')]

    @api.constrains('ring_timeout', 'name', 'wait_limit', 'exit_digit', 'wait_app')
    def _check_queue(self):
        for queue in self:
            if queue.wait_limit < 0:
                raise ValidationError('The maximum wait cannot be negative.')
            if queue.exit_digit and (len(queue.exit_digit) != 1 or queue.exit_digit not in '0123456789'
                                     or queue.wait_app):
                raise ValidationError('Use one digit from 0 to 9 with the built-in waiting prompt.')
            if not 5 <= queue.ring_timeout <= 60:
                raise ValidationError('The ring timeout must be between 5 and 60 seconds.')
            if not queue.name.strip() or len(queue.name) > 64:
                raise ValidationError('Enter a queue name of up to 64 characters.')

    def _url(self, path):
        return urljoin(self.env['connect.settings'].get_param('api_url') or '',
                       'twilio/webhook/queue/%s/%s' % (self.id, path))

    def _get_urls(self):
        for queue in self:
            queue.action_url = queue._url('on_action') if queue.id else False
            queue.wait_url = queue._url('render_wait_app') if queue.id else False

    def create_extension(self):
        self.ensure_one()
        self.check_access('write')
        return self.env['connect.twilio.exten'].create_extension(self, self._name)

    def render(self, request=None, params=None):
        self.ensure_one()
        if not self._queue_matches({}):
            return HANGUP
        response = VoiceResponse()
        response.enqueue(self.name, action=self.action_url, wait_url=self.wait_url)
        response.hangup()
        return response.to_xml()

    def _agent_endpoints(self, agent):
        if agent.sip_enabled and agent.username and agent.domain:
            yield 'sip:' + agent.uri
        if agent.client_enabled and agent.username and agent.domain:
            yield 'client:' + agent.get_client_identity()

    def _entry(self, data):
        """One queue visit per call. The action can arrive without a wait."""
        self.ensure_one()
        self._observe_queue(data)
        entries = self.env['connect.twilio.queue.entry']
        entry = entries.search([('queue_id', '=', self.id), ('caller_sid', '=', data['CallSid'])], limit=1)
        if not entry:
            # Concurrent first waits race before either can see the other's
            # row. Let PostgreSQL serialize the claim for Odoo's retry loop.
            self.env.cr.execute("""
                INSERT INTO connect_twilio_queue_entry
                    (queue_id, caller_sid, caller_number, entered_at, create_uid, create_date,
                     write_uid, write_date, attempts, position)
                VALUES (%s, %s, %s, NOW() AT TIME ZONE 'UTC', %s, NOW() AT TIME ZONE 'UTC',
                        %s, NOW() AT TIME ZONE 'UTC', 0, 0)
                ON CONFLICT (queue_id, caller_sid) DO UPDATE SET caller_sid = EXCLUDED.caller_sid
                RETURNING id
            """, (self.id, data['CallSid'], data.get('From') or data.get('Caller'),
                  self.env.uid, self.env.uid))
            entry = entries.browse(self.env.cr.fetchone()[0])
            self.invalidate_recordset(['entry_ids'])
        return entry

    def _wait(self, data):
        entry = self._entry(data)
        if entry.completed_at or entry.connected_at:
            return HANGUP
        position = int(data.get('QueuePosition') or 0)
        elapsed = entry._elapsed(data)
        if entry.position != position or elapsed != entry.wait_seconds:
            entry.write({'position': position, 'wait_seconds': elapsed})
        if entry.exit_reason or (self.wait_limit and elapsed >= self.wait_limit):
            return entry._leave('timeout')
        if position == 1 and self.sid:
            entry._schedule_round()
        if self.wait_app:
            return self.wait_app.render(data)
        response = VoiceResponse()
        pause = min(8, self.wait_limit - elapsed) if self.wait_limit else 8
        if self.exit_digit:
            gather = response.gather(num_digits=1, input='dtmf', timeout=pause,
                action=self._url('digit/%s' % entry.id), method='POST')
            gather.say('Thank you for waiting. To leave this queue, press %s.' % self.exit_digit)
        else:
            response.say('Thank you for waiting. Please stay on the line.')
            response.pause(length=pause)
        return response.to_xml()

    def _finish(self, data):
        entry = self._entry(data)
        if not entry.completed_at:
            entry.write({'result': data.get('QueueResult') or 'unknown',
                         'completed_at': fields.Datetime.now(),
                         'wait_seconds': max(entry.wait_seconds, int(data.get('QueueTime') or 0))})
            entry._cancel_pending()
        app = self.disconnect_app
        if entry.result == 'queue-full':
            app = self.overflow_app or app
        elif entry.result == 'leave':
            app = (self.timeout_app if entry.exit_reason == 'timeout' else self.exit_app) or app
        elif entry.result == 'redirected' and entry.exit_reason == 'admin':
            # Twilio requests the separate redirect URL to continue the call.
            return '<Response/>'
        return app.render(data) if app else HANGUP


class QueueEntry(models.Model):
    _name = 'connect.twilio.queue.entry'
    _description = 'Twilio queue entry'
    _rec_name = 'caller_sid'
    _order = 'id desc'

    queue_id = fields.Many2one('connect.twilio.queue', required=True, ondelete='cascade')
    caller_sid = fields.Char('Caller SID', required=True)
    caller_number = fields.Char()
    position = fields.Integer()
    entered_at = fields.Datetime(required=True, default=fields.Datetime.now)
    last_attempt = fields.Datetime()
    attempts = fields.Integer()
    dispatch_error = fields.Char()
    channel_ids = fields.One2many('connect.channel', 'twilio_queue_entry_id',
                                  groups='connect.group_admin')
    reserved_sid = fields.Char('Answering leg SID')
    assigned_agent_id = fields.Many2one('connect.user', string='Connected agent')
    connected_at = fields.Datetime()
    completed_at = fields.Datetime()
    wait_seconds = fields.Integer()
    result = fields.Char()
    exit_reason = fields.Selection([('digit', 'Keypad'), ('timeout', 'Wait timeout'),
                                    ('admin', 'Administrator')], readonly=True, copy=False)
    exit_requested_at = fields.Datetime(readonly=True, copy=False)

    def _elapsed(self, data):
        if data.get('QueueTime') not in (False, None, ''):
            return max(self.wait_seconds, int(data['QueueTime']))
        return max(self.wait_seconds, int((fields.Datetime.now() - self.entered_at).total_seconds()))

    def _leave(self, reason):
        if self.completed_at or self.connected_at:
            return HANGUP
        if not self.exit_reason:
            self.write({'exit_reason': reason, 'exit_requested_at': fields.Datetime.now()})
            self._cancel_pending()
        response = VoiceResponse()
        response.leave()
        return response.to_xml()

    def _digit(self, data):
        if self.caller_sid != data['CallSid'] or self.completed_at or self.connected_at:
            return HANGUP
        queue = self.queue_id
        if queue.wait_limit and self._elapsed(data) >= queue.wait_limit:
            return self._leave('timeout')
        if queue.exit_digit and data.get('Digits') == queue.exit_digit:
            return self._leave('digit')
        # Empty TwiML hands control back to the repeated waitUrl.
        return '<Response/>'

    if release.version_info[0] >= 19:
        _visit_unique = models.Constraint('UNIQUE(queue_id, caller_sid)', 'Duplicate queue entry.')
    else:
        _sql_constraints = [('visit_unique', 'UNIQUE(queue_id, caller_sid)', 'Duplicate queue entry.')]

    def _schedule_round(self):
        """Commit the reservation before a paid POST. Never replay a timeout."""
        self.ensure_one()
        now = fields.Datetime.now()
        if self.last_attempt:
            if (self.dispatch_error == 'unknown'
                    or now < self.last_attempt + timedelta(seconds=self.queue_id.ring_timeout)
                    or any(c.status not in CALL_END_STATUSES for c in self.channel_ids)):
                return
        targets = self._targets()
        self.write({'attempts': self.attempts + 1, 'last_attempt': now, 'reserved_sid': False,
                    'dispatch_error': False if targets else 'No enabled endpoints'})
        channels = self.env['connect.channel']
        parent = channels.search([('sid', '=', self.caller_sid)], limit=1)
        origin = self.env['connect.user'].get_user_by_uri(self.caller_number)
        caller = origin.twilio_caller_id() if origin else self.caller_number
        for agent, endpoints in targets:
            for endpoint in endpoints:
                # The callback can beat the REST response. Reserve an ID
                # for each endpoint before starting any external requests.
                leg = channels.create({
                    'parent_sid': self.caller_sid, 'parent_channel': parent.id,
                    'call': parent.call.id, 'twilio_queue_entry_id': self.id,
                    'twilio_account_sid': self.env['connect.settings'].get_param('account_sid'),
                    'called_pbx_user': agent.id, 'called_user': agent.user.id,
                    'called': endpoint, 'to': endpoint, 'caller': caller, 'status': 'queued',
                })
                self._after_commit(QueueEntry._dispatch, leg.id)

    def _after_commit(self, method, *args):
        registry, uid, entry_id = self.env.registry, self.env.uid, self.id

        def run():
            with registry.cursor() as cr:
                env = api.Environment(cr, uid, {}, su=True)
                entry = env['connect.twilio.queue.entry'].browse(entry_id).exists()
                if entry:
                    method(entry, *args)
        self.env.cr.postcommit.add(run)

    def _targets(self):
        queue = self.queue_id
        targets = [(agent, tuple(queue._agent_endpoints(agent))) for agent in queue.agents.sorted('id')]
        targets = [(a, endpoints) for a, endpoints in targets if endpoints]
        if not targets or queue.strategy == 'ring_all':
            return targets
        if queue.strategy == 'round_robin':
            last = self.env['connect.channel'].search([
                ('twilio_queue_entry_id.queue_id', '=', queue.id),
                ('called_pbx_user', '!=', False)], order='id desc', limit=1).called_pbx_user
            return [next((item for item in targets if item[0].id > (last.id or 0)), targets[0])]
        # Derive idle time from real bridges, including agents who have never answered.
        def last_connected(item):
            last = self.search([('queue_id', '=', queue.id), ('assigned_agent_id', '=', item[0].id),
                                ('connected_at', '!=', False)], order='connected_at desc', limit=1)
            return last.connected_at or fields.Datetime.from_string('1970-01-01')
        ordered = sorted(targets, key=last_connected)
        return [ordered[self.attempts % len(ordered)]]

    def _dispatch(self, leg_id):
        leg = self.env['connect.channel'].browse(leg_id).exists()
        if not leg or leg.sid or leg.twilio_queue_entry_id != self:
            return
        if (self.completed_at or self.reserved_sid or self.position != 1 or self.exit_reason
                or self.dispatch_error == 'unknown' or not self.queue_id._queue_matches({})):
            leg.status = 'canceled'
            return
        queue = self.queue_id
        client = self.env['connect.settings'].get_client()
        # A separate post-commit transaction per endpoint keeps the SID
        # visible as soon as possible. Serialize only this leg's writes.
        self.env.cr.execute("SELECT id FROM connect_channel WHERE id = %s FOR UPDATE", (leg.id,))
        try:
            call = client.calls.create(
                to=leg.to, from_=leg.caller, timeout=queue.ring_timeout,
                url=queue._url('answer/%s' % leg.id),
                status_callback=queue._url('leg_status/%s' % leg.id),
                status_callback_event=['initiated', 'ringing', 'answered', 'completed'])
        except TwilioRestException as exc:
            if exc.status and 400 <= exc.status < 500:
                leg.status = 'failed'
                self.dispatch_error = str(exc.code or exc.status)
                return
        except Exception:
            _logger.warning('Unconfirmed dispatch for queue entry %s', self.id)
        else:
            leg.sid = call.sid
            return
        self.dispatch_error = 'unknown'

    def _leg_status(self, leg, data):
        """Feed one reserved leg to the shared ledger, in sequence."""
        status = data.get('CallStatus')
        seq = int(data.get('SequenceNumber') or 0) + 1
        if (leg.twilio_queue_entry_id != self or (leg.sid and leg.sid != data['CallSid'])
                or leg.status in CALL_END_STATUSES
                or ('SequenceNumber' in data and seq <= leg.twilio_queue_sequence)):
            return
        if not leg.sid:
            leg.sid = data['CallSid']
        if 'SequenceNumber' in data:
            leg.twilio_queue_sequence = seq
        winner = self.connected_at and self.reserved_sid == leg.sid
        if status == 'completed' and not winner:
            # An agent may have picked up after a colleague won the call.
            status = 'canceled'
        elif status not in CALL_END_STATUSES:
            if self.completed_at:
                return
            if winner:
                status = 'in-progress'
            elif status == 'in-progress':
                status = 'ringing'
        self.env['connect.call'].on_call_status(dict(data, CallStatus=status, ParentCallSid=self.caller_sid))

    def _answer(self, data, leg=None):
        """Only one answering leg gets the FIFO dial instruction."""
        sid = data['CallSid']
        if leg is None:
            leg = self.channel_ids.filtered(lambda c: c.sid == sid)
        if (not leg or leg.twilio_queue_entry_id != self or (leg.sid and leg.sid != sid)
                or leg.status in CALL_END_STATUSES or self.completed_at or self.connected_at
                or self.exit_reason or not self.queue_id._queue_matches({})
                or (self.reserved_sid and self.reserved_sid != sid)):
            return HANGUP
        if not leg.sid:
            leg.sid = sid
        if not self.queue_id.sid:
            return HANGUP
        # A delayed answer can arrive before the first caller's exit
        # callback. Do not send it to the next caller in the FIFO.
        try:
            client = self.env['connect.settings'].get_client()
            member = client.queues(self.queue_id.sid).members(self.caller_sid).fetch()
            if (member.queue_sid != self.queue_id.sid or member.call_sid != self.caller_sid
                    or member.position != 1):
                return HANGUP
            if self.queue_id.wait_limit and member.wait_time >= self.queue_id.wait_limit:
                return HANGUP
        except Exception:
            _logger.warning('Cannot confirm queue membership for entry %s', self.id)
            return HANGUP
        if not self.reserved_sid:
            self.reserved_sid = sid
            # Concurrent answers must conflict before either response leaves Odoo.
            self.flush_recordset(['reserved_sid'])
        response = VoiceResponse()
        options = {}
        if self.queue_id.record_calls:
            options.update(record='record-from-answer', recording_status_callback=urljoin(
                self.env['connect.settings'].get_param('api_url'), 'twilio/webhook/recordingstatus'))
        response.dial(**options).queue(self.queue_id.name, url=self.queue_id._url('bridge/%s' % self.id))
        return response.to_xml()

    def _bridge(self, data):
        sid = data.get('DequeingCallSid')
        if (not sid or sid != self.reserved_sid or data['CallSid'] != self.caller_sid
                or self.completed_at or self.exit_reason):
            return HANGUP
        if not self.connected_at:
            leg = self.channel_ids.filtered(lambda c: c.sid == sid)
            if not leg:
                return HANGUP
            self.write({'assigned_agent_id': leg.called_pbx_user.id,
                        'connected_at': fields.Datetime.now(),
                        'wait_seconds': max(self.wait_seconds, int(data.get('QueueTime') or 0))})
            if leg.status not in CALL_END_STATUSES:
                leg.status = 'in-progress'
                if leg.call:
                    self.env['connect.call'].process_call_event(leg)
            self._cancel_pending()
        app = self.queue_id.connect_app
        return app.render(data) if app else '<Response/>'

    def _cancel_pending(self):
        pending = [c.sid for c in self.channel_ids if c.sid and c.status not in CALL_END_STATUSES
                   and (not self.connected_at or c.sid != self.reserved_sid)]
        if pending:
            self._after_commit(QueueEntry._cancel_legs, pending)

    def _cancel_legs(self, sids):
        if not self.queue_id._queue_matches({}):
            return
        client = self.env['connect.settings'].get_client()
        for sid in sids:
            try:
                client.calls(sid).update(status='canceled')
            except Exception:
                # A concurrent answer still has to pass _answer.
                _logger.warning('Could not cancel queue leg %s', sid)
