"""One Twilio room, one Connect call and one channel per participant (ADR-108)."""

from odoo.addons.connect import compat
import logging
import re
from uuid import uuid4

from psycopg2.errors import DeadlockDetected, SerializationFailure

from odoo import SUPERUSER_ID, api, fields, models, release
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.addons.connect.compat import invalidate_read_access
from odoo.addons.connect.models.channel import CALL_END_STATUSES
from twilio.twiml.voice_response import VoiceResponse

from .twilio_api import REST_ERRORS, account_sid, callback_url, valid_sid, verified_callbacks

_logger = logging.getLogger(__name__)
ADMIN = 'connect.group_admin'
PHONE = re.compile(r'\+[1-9][0-9]{6,14}')
ROLES = [('customer', 'Customer'), ('agent', 'Operator'), ('consult', 'Consultant'),
         ('supervisor', 'Supervisor')]
MODES = [('listen', 'Listen'), ('coach', 'Coach'), ('barge', 'Join conversation')]
ROOM_STATES = [('waiting', 'Waiting'), ('live', 'Connected'), ('held', 'Customer on hold'),
               ('dialing', 'Calling colleague'), ('consulting', 'Private consultation'),
               ('check', 'Hold unconfirmed'),
               ('completed', 'Ended')]
STATUS_EVENTS = ['initiated', 'ringing', 'answered', 'completed']


class Conference(models.Model):
    _name = 'connect.twilio.conference'
    _description = 'Twilio conference'
    _order = 'id desc'
    _rec_name = 'call_id'

    call_id = fields.Many2one('connect.call', required=True, index=True, ondelete='cascade')
    account_sid = fields.Char(required=True, copy=False, groups=ADMIN)
    name = fields.Char(required=True, default=lambda self: 'connect-' + uuid4().hex, copy=False, groups=ADMIN)
    sid = fields.Char('Conference SID', copy=False, groups=ADMIN, index=True)
    root_id = fields.Many2one('connect.channel', required=True, groups=ADMIN, ondelete='cascade')
    leg_ids = fields.One2many('connect.channel', 'twilio_room_id', groups=ADMIN)
    customer_id = fields.Many2one('connect.channel', groups=ADMIN)
    operator_id = fields.Many2one('connect.channel', string='Operator channel', groups=ADMIN)
    consult_id = fields.Many2one('connect.channel', groups=ADMIN)
    supervisor_id = fields.Many2one('connect.channel', string='Supervisor channel', groups=ADMIN)
    active_user_ids = fields.Many2many('res.users', 'connect_twilio_conference_user_rel',
        'room_id', 'user_id', string='Joined users', groups=ADMIN, copy=False)
    operator_user = fields.Many2one('res.users', related='operator_id.twilio_member_user', string='Operator', groups='connect.group_user')
    consult_user = fields.Many2one('res.users', related='consult_id.twilio_member_user', string='Colleague', groups='connect.group_user')
    supervisor_user = fields.Many2one('res.users', related='supervisor_id.twilio_member_user', string='Supervisor', groups='connect.group_user')
    supervision = fields.Selection(MODES, string='Supervision')
    caller_id = fields.Char('Outbound caller ID', required=True, groups=ADMIN)
    state = fields.Selection(ROOM_STATES, required=True, default='waiting', index=True)
    connected_at = fields.Datetime('Connected')
    ended_at = fields.Datetime('Ended')
    last_check = fields.Datetime('Last Twilio check', groups=ADMIN)
    issue = fields.Char('Attention')
    record = fields.Boolean('Conference recording')
    music = fields.Char('Wait and hold music', groups=ADMIN)
    duration_limit = fields.Integer(groups=ADMIN)
    closing = fields.Boolean(groups=ADMIN)
    cancel_consult = fields.Boolean(groups=ADMIN)

    if release.version_info[0] >= 19:
        _one_call = models.Constraint('UNIQUE(call_id)', 'This call already has a conference.')
        _one_room = models.Constraint('UNIQUE(account_sid, sid)', 'This conference is already registered.')
    else:
        _sql_constraints = [('one_call', 'UNIQUE(call_id)', 'This call already has a conference.'),
                            ('one_room', 'UNIQUE(account_sid, sid)', 'This conference is already registered.')]

    def write(self, vals):
        result = super().write(vals)
        if {'active_user_ids', 'ended_at', 'call_id'} & vals.keys():
            invalidate_read_access(self.env, self._name)
        return result

    def _lock(self):
        self.ensure_one()
        self.env.cr.execute('SELECT id FROM connect_twilio_conference WHERE id = %s FOR UPDATE', (self.id,))
        if not self.env.cr.fetchone():
            raise UserError('This conference no longer exists.')

    def _after_commit(self, method, *args):
        registry, room_id = self.env.registry, self.id

        def run():
            for remaining in (2, 1, 0):
                locked = False
                try:
                    with registry.cursor() as cr:
                        room = api.Environment(cr, SUPERUSER_ID, {})[
                            'connect.twilio.conference'].browse(room_id).exists()
                        if room:
                            room._lock()
                            locked = True
                            method(room, *args)
                    return
                except Exception as exc:
                    # A concurrent callback can invalidate the snapshot before
                    # the lock. Never replay once a paid request may have run.
                    if (not locked and remaining
                            and isinstance(exc, (SerializationFailure, DeadlockDetected))):
                        continue
                    _logger.warning('Conference %s, %s failed (%s)', room_id, method.__name__,
                                    type(exc).__name__)
                    return
        self.env.cr.postcommit.add(run)

    @api.model
    def _employee_target(self, employee, company=None):
        """Only dial a known Connect user's enabled Twilio endpoint."""
        if (not employee or not employee.user.active or not employee.username or not employee.domain
                or (company and company not in employee.user.company_ids)):
            raise ValidationError('Choose an active Twilio user in the same company.')
        first = self.env['connect.twilio.user_callflow'].search([
            ('user', '=', employee.id), ('callflow_type', 'in', ['client', 'sip'])
        ], order='prio', limit=1)
        if employee.sip_enabled and (first.callflow_type == 'sip' or not employee.client_enabled):
            return 'sip:' + employee.uri
        if employee.client_enabled:
            return 'client:' + employee.get_client_identity()
        raise ValidationError('Enable a Twilio browser or SIP phone for this user.')

    @api.model
    def _new_room(self, root, caller_id, role, employee=None):
        settings = self.env['connect.settings'].sudo()
        verified_callbacks(self.env)
        account = account_sid(self.env)
        if (not settings.get_param('twilio_conferences') or not PHONE.fullmatch(caller_id or '')
                or not root.call or root.twilio_account_sid != account or not valid_sid(account, 'AC')):
            raise ValidationError('Configure conferences, an active account and a valid Twilio caller ID.')
        callback_url(self.env, 'conference')
        room = self.create({
            'call_id': root.call.id, 'root_id': root.id, 'account_sid': account, 'caller_id': caller_id,
            'customer_id' if role == 'customer' else 'operator_id': root.id,
            'duration_limit': settings.get_param('call_duration_limit') or 7200,
            'record': settings.get_param('twilio_conference_record'),
            'music': settings.get_param('twilio_conference_music'),
        })
        root.write({'twilio_room_id': room.id, 'twilio_role': role, 'twilio_label': uuid4().hex,
                    'twilio_member_user': employee.user.id if employee else False})
        return room

    @api.model
    def _incoming(self, number, data):
        if self.env.uid not in (SUPERUSER_ID, self.env.ref('connect.user_connect_webhook').id):
            raise AccessError('A verified Twilio number callback is required.')
        if (data.get('AccountSid') != account_sid(self.env) or not valid_sid(data.get('CallSid'), 'CA')
                or data.get('Called') != number.phone_number or data.get('Direction') != 'inbound'):
            raise ValidationError('This call does not belong to the incoming Twilio number.')
        root = self.env['connect.channel'].search([
            ('sid', '=', data['CallSid']), ('twilio_account_sid', '=', data['AccountSid'])], limit=1)
        if not root or root.parent_channel or root.status in CALL_END_STATUSES:
            raise ValidationError('Select an active incoming Twilio call.')
        if root.twilio_room_id:
            return root.twilio_room_id._twiml()
        target = self._employee_target(number.user, root.call.company_id)
        room = self._new_room(root, number.phone_number, 'customer')
        room.operator_id = room._reserve('agent', target, number.user)
        return room._twiml()

    @api.model
    def _outgoing(self, employee, number, caller_id, partner_id, client_uri):
        target = self._employee_target(employee, self.env.company)
        if not PHONE.fullmatch(number or ''):
            raise ValidationError('A conference requires an international phone number.')
        root = self.env['connect.channel'].create({
            'caller': caller_id, 'called': number, 'to': target, 'caller_user': employee.user.id,
            'caller_pbx_user': employee.id, 'partner': partner_id, 'technical_direction': 'outbound-api',
            'call_type': 'phone', 'status': 'queued', 'twilio_account_sid': account_sid(self.env)})
        self.env['connect.call'].process_call_event(root)
        room = self._new_room(root, caller_id, 'agent', employee)
        room.customer_id = room._reserve('customer', number)
        # Keep the existing web phone's auto-answer and customer display parameters.
        if target.startswith('client:') and '?' in client_uri:
            target += '?' + client_uri.split('?', 1)[1]
        elif target.startswith('sip:') and employee.twilio_sip_auto_answer:
            target += '?X-AUTOANSWER=TRUE'
        room._after_commit(Conference._dial_root, target)
        return room

    def _reserve(self, role, destination, employee=None):
        return self.env['connect.channel'].create({
            'call': self.call_id.id, 'parent_channel': self.root_id.id, 'parent_sid': self.root_id.sid,
            'caller': self.caller_id, 'called': destination, 'to': destination, 'call_type': 'phone',
            'technical_direction': 'outbound-api', 'status': 'queued', 'twilio_room_id': self.id,
            'twilio_role': role, 'twilio_label': uuid4().hex, 'twilio_account_sid': self.account_sid,
            'twilio_member_user': employee.user.id if employee else False,
            'called_user': employee.user.id if employee else False, 'called_pbx_user': employee.id if employee else False,
        })

    def _url(self, path):
        return callback_url(self.env, 'conference/%s/%s' % (self.id, path)) + '&rp=ct,rt,5xx&rc=2'

    def _twiml(self):
        response = VoiceResponse()
        if not self.ended_at and not self.closing:
            options = dict(
                participant_label=self.root_id.twilio_label, start_conference_on_enter=False,
                end_conference_on_exit=self.root_id == self.customer_id, beep=False, max_participants=4,
                status_callback=self._url('event'), status_callback_method='POST',
                status_callback_event='start end join leave hold mute modify')
            if self.music:
                options.update(wait_url=self.music, wait_method='GET')
            if self.record:
                options.update(record='record-from-start', recording_status_callback=self._url('recording'),
                               recording_status_callback_method='POST',
                               recording_status_callback_event='in-progress completed absent')
            response.dial(time_limit=self.duration_limit).conference(self.name, **options)
        response.hangup()
        return response.to_xml()

    def _account_matches(self):
        return self.account_sid == self.env['connect.settings'].sudo().get_param('account_sid')

    def _dial_root(self, target):
        self._lock()
        root = self.root_id
        if root.sid or root.twilio_dispatched or self.ended_at or not self._account_matches():
            return
        root.twilio_dispatched = True
        self._invite(root, target)

    def _dial_leg(self, leg_id):
        self._lock()
        leg = self.leg_ids.filtered(lambda line: line.id == leg_id)
        if (not leg or leg.sid or leg.twilio_dispatched or leg.twilio_left_at or self.ended_at or self.closing
                or not self.sid or not self._account_matches() or not self.root_id.twilio_joined_at):
            return
        if leg == self.consult_id:
            if self.cancel_consult:
                self._left(leg, 'canceled')
                return
            try:
                self._verify_pair(held=True)
            except UserError:
                self.issue = 'Could not verify customer hold. No invitation sent. Refresh the conference.'
                self._left(leg, 'canceled')
                return
        leg.twilio_dispatched = True
        self._invite(leg, leg.to)

    def _invite(self, leg, target):
        """Single paid POST for a committed reservation. A timeout is not a rejection."""
        settings = self.env['connect.settings'].sudo()
        if not settings.get_param('twilio_conferences') or not settings.get_param('twilio_verify_requests'):
            self._left(leg, 'canceled')
            return
        options = dict(to=target, from_=self.caller_id, timeout=30, time_limit=self.duration_limit,
                       status_callback=self._url('leg/%s' % leg.id), status_callback_event=STATUS_EVENTS)
        try:
            client = settings.get_client()
            if leg == self.root_id:
                result = client.calls.create(twiml=self._twiml(), **options)
                sid = result.sid
            else:
                options.update(label=leg.twilio_label, early_media=False, beep=leg == self.supervisor_id,
                               end_conference_on_exit=leg == self.customer_id, start_conference_on_enter=True)
                if leg == self.customer_id:
                    detection = settings._twilio_number_options(options['status_callback'], target)
                    options.update({k: v for k, v in detection.items() if not k.startswith('status_callback')})
                if leg == self.supervisor_id:
                    options.update(self._supervisor_options(self.supervision))
                result = client.conferences(self.sid).participants.create(**options)
                if result.conference_sid != self.sid:
                    raise ValueError('Unexpected conference')
                sid = result.call_sid
                if options.get("byoc") and result.account_sid == self.account_sid:
                    leg.sudo().twilio_byoc_sid = options["byoc"]
            if result.account_sid != self.account_sid or not self._bind_leg(leg, sid):
                raise ValueError('Unconfirmed participant')
            return
        except REST_ERRORS as exc:
            # A request timeout may still have placed the call.
            if exc.status and 400 <= exc.status < 500 and exc.status != 408:
                self.issue = 'Twilio rejected the invitation (%s).' % (exc.code or exc.status)
                self._left(leg, 'failed')
                return
        except Exception as exc:
            _logger.warning('Unconfirmed Twilio conference invitation %s (%s)', leg.id, type(exc).__name__)
        self.issue = 'Invitation unconfirmed. Refresh the conference before trying again.'

    def _bind_leg(self, leg, sid):
        if (leg.twilio_room_id != self or not valid_sid(sid, 'CA') or (leg.sid and leg.sid != sid)):
            return False
        if not leg.sid:
            if compat.search_count(self.env['connect.channel'], [('sid', '=', sid), ('id', '!=', leg.id)], limit=1):
                return False
            leg.sid = sid
            if leg == self.root_id:
                (self.leg_ids - leg).write({'parent_sid': sid})
        return True

    def _leg_status(self, leg, data):
        self._lock()
        status = data.get('CallStatus')
        seq = str(data.get('SequenceNumber', ''))
        sequence = int(seq) + 1 if seq.isdecimal() and len(seq) < 9 else 0
        if (data.get('AccountSid') != self.account_sid or not self._account_matches()
                or status not in ('queued', 'initiated', 'ringing', 'in-progress') + CALL_END_STATUSES):
            return False
        known = bool(leg.sid)
        if not self._bind_leg(leg, data.get('CallSid')):
            return False
        if not known and self.ended_at and status not in CALL_END_STATUSES:
            # The SID of an unconfirmed invitation arrived after the room ended.
            self._after_commit(self._cancel_invitations.__func__, leg.ids)
        if sequence and sequence <= leg.twilio_sequence:
            return True
        if sequence:
            leg.twilio_sequence = sequence
        if status in CALL_END_STATUSES:
            if str(data.get('CallDuration', '')).isdigit():
                leg.duration = int(data['CallDuration'])
            self._left(leg, status)
        elif not self.ended_at and not leg.twilio_left_at and not leg.twilio_joined_at:
            leg.status = status
        return True

    def _event(self, data):
        self._lock()
        sid, event = data.get('ConferenceSid'), data.get('StatusCallbackEvent')
        if (data.get('AccountSid') != self.account_sid or not self._account_matches()
                or data.get('FriendlyName') != self.name or not valid_sid(sid, 'CF')
                or (self.sid and self.sid != sid)):
            return False
        if self.ended_at:
            return True
        if event in ('conference-start', 'conference-end'):
            if not self.sid:
                self.sid = sid
            if event == 'conference-end':
                self._finish()
            return True
        if event not in ('participant-join', 'participant-leave', 'participant-mute', 'participant-unmute',
                         'participant-hold', 'participant-unhold', 'participant-modify'):
            return False
        label, call_sid = data.get('ParticipantLabel'), data.get('CallSid')
        leg = self.leg_ids.filtered(lambda ch: ch.twilio_label == label if label else ch.sid == call_sid)
        if (len(leg) != 1 or (not leg.sid and not leg.twilio_dispatched) or not self._bind_leg(leg, call_sid)):
            return False
        if not self.sid:
            self.sid = sid
        if leg.twilio_left_at or (event == 'participant-join' and leg.twilio_joined_at):
            return True
        raw = str(data.get('SequenceNumber', ''))
        seq = int(raw) + 1 if raw.isdecimal() and len(raw) < 9 else 0
        # A late join can still establish membership after an earlier mute
        # event, but must never reverse a leave or a more recent hold.
        if not seq or seq > leg.twilio_conf_sequence:
            if seq:
                leg.twilio_conf_sequence = seq
            if data.get('Hold') in ('true', 'false'):
                leg.twilio_hold = data['Hold'] == 'true'
            if data.get('Muted') in ('true', 'false'):
                leg.twilio_mute = data['Muted'] == 'true'
        if event == 'participant-join':
            self._joined(leg)
        elif event == 'participant-leave':
            self._left(leg, 'completed')
        elif leg.twilio_joined_at:
            self._update_state()
        return True

    def _joined(self, leg):
        if self.ended_at or leg.twilio_left_at or leg.twilio_joined_at:
            return
        leg.write({'twilio_joined_at': fields.Datetime.now(), 'status': 'in-progress'})
        user = leg.twilio_member_user
        if user:
            self.active_user_ids = [(4, user.id)]
            self.call_id.write({'called_users': [(4, user.id)]})
        if leg == self.root_id:
            peer = self.operator_id if leg == self.customer_id else self.customer_id
            if peer and not peer.twilio_dispatched and not peer.twilio_left_at:
                self._after_commit(Conference._dial_leg, peer.id)
        elif leg == self.consult_id and self.cancel_consult:
            self._after_commit(self._stop_consult.__func__)
        self._update_state()

    def _mark_left(self, leg, status):
        if not leg.twilio_left_at:
            leg.write({'status': status, 'twilio_left_at': fields.Datetime.now()})
            if leg.twilio_member_user:
                self.active_user_ids = [(3, leg.twilio_member_user.id)]

    def _left(self, leg, status):
        if leg.twilio_left_at or self.ended_at:
            if leg == self.customer_id and leg.duration:
                self.call_id.duration = leg.duration
            return
        self._mark_left(leg, status)
        if leg == self.consult_id:
            values = {'consult_id': False, 'cancel_consult': False}
            if self.cancel_consult:
                # The cancellation is done. Drop its "stop speaking" warning.
                values['issue'] = False
            self.write(values)
            self._after_commit(self._resume_checked.__func__)
        elif leg == self.supervisor_id:
            self.write({'supervisor_id': False, 'supervision': False})
        elif leg in (self.operator_id, self.customer_id):
            if not self.sid:
                self._finish()
                return
            self.closing = True
            self._after_commit(self._close_remote.__func__)
        self._update_state()

    def _update_state(self):
        if self.ended_at:
            return
        customer, agent = self.customer_id, self.operator_id
        if agent.twilio_joined_at and customer.twilio_joined_at and not self.connected_at:
            self.connected_at = fields.Datetime.now()
        if not self.connected_at:
            self.state = 'waiting'
        elif self.consult_id and not customer.twilio_hold and not self.closing:
            self.state = 'check'
            self.issue = 'Stop the consultation. Customer hold is unconfirmed.'
            if not self.cancel_consult:
                self._after_commit(self._restore_hold.__func__)
        elif self.consult_id:
            self.state = 'consulting' if self.consult_id.twilio_joined_at else 'dialing'
        else:
            self.state = 'held' if customer.twilio_hold else 'live'
        vals = {'status': 'in-progress' if self.connected_at else 'ringing'}
        if self.connected_at:
            vals.update(answered_user=self.operator_user.id, answered_pbx_user=(
                agent.called_pbx_user or agent.caller_pbx_user).id)
        self.call_id.write(vals)
        self._reload()

    def _reload(self):
        for model in ('connect.call', self._name):
            self.env['connect.settings'].connect_reload_view(model)

    def _finish(self):
        if self.ended_at:
            return
        now = fields.Datetime.now()
        invited = self.leg_ids.filtered(
            lambda item: item.sid and not item.twilio_joined_at and not item.twilio_left_at)
        self.write({'active_user_ids': [(5, 0, 0)], 'state': 'completed', 'ended_at': now, 'closing': False})
        for leg in self.leg_ids.filtered(lambda item: not item.twilio_left_at):
            self._mark_left(leg, 'completed' if leg.twilio_joined_at else 'canceled')
        customer = self.customer_id
        duration = customer.duration or (int((now - self.connected_at).total_seconds()) if self.connected_at else 0)
        failed = (self.leg_ids.filtered(lambda ch: ch.status in ('busy', 'no-answer', 'failed'))[:1].status
                  or 'canceled')
        self.call_id.write({'status': 'completed' if self.connected_at else failed, 'duration': max(0, duration)})
        if not self.root_id.twilio_registered:
            self.call_id._match_call_records()
            self.env['connect.call'].register_call(self.root_id, {})
        if invited:
            # Ending a room does not stop a phone that is still ringing.
            self._after_commit(self._cancel_invitations.__func__, invited.ids)
        self._reload()
