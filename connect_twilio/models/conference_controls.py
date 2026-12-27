"""Guarded operations on live Twilio conference participants."""

from odoo.addons.connect import compat
import logging
import re

from odoo import SUPERUSER_ID, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.addons.connect.models.channel import CALL_END_STATUSES

from .conference import ADMIN, Conference
from .twilio_api import reload_form, request, require_admin, valid_sid, verified_callbacks

_logger = logging.getLogger(__name__)


class ConferenceControl(models.Model):
    _inherit = 'connect.twilio.conference'

    is_operator = fields.Boolean(compute='_compute_controls')
    can_mute = fields.Boolean(compute='_compute_controls')
    is_muted = fields.Boolean(compute='_compute_controls')
    can_supervise = fields.Boolean(compute='_compute_controls', groups=ADMIN)
    is_supervisor = fields.Boolean(compute='_compute_controls', groups=ADMIN)
    has_consult = fields.Boolean(compute='_compute_controls')
    has_supervisor = fields.Boolean(compute='_compute_controls')
    is_closing = fields.Boolean(compute='_compute_controls')

    @api.depends_context('uid', 'company')
    @api.depends('active_user_ids', 'operator_id', 'supervisor_id', 'consult_id', 'closing', 'ended_at', 'connected_at',
                 'leg_ids.twilio_mute', 'leg_ids.twilio_joined_at', 'leg_ids.twilio_left_at')
    def _compute_controls(self):
        uid = self.env.uid
        allow_supervisor = self.env.user.has_group(ADMIN) and self.env['connect.settings'].get_param(
            'twilio_conference_supervise')
        for rec in self:
            room = rec.sudo()
            mine = room._my_leg(uid)
            live = not room.ended_at and not room.closing
            rec.is_operator = bool(live and mine and mine == room.operator_id)
            rec.is_supervisor = bool(live and mine and mine == room.supervisor_id)
            rec.can_mute = bool(live and mine and mine != room.supervisor_id)
            rec.is_muted = bool(mine.twilio_mute)
            rec.can_supervise = bool(allow_supervisor and live and room.connected_at and not room.consult_id
                and (not room.supervisor_id and not mine or rec.is_supervisor))
            rec.has_consult = bool(room.consult_id)
            rec.has_supervisor = bool(room.supervisor_id)
            rec.is_closing = room.closing

    def _my_leg(self, uid):
        active = self.leg_ids.filtered(lambda l: l.twilio_member_user.id == uid
                                      and l.twilio_joined_at and not l.twilio_left_at)
        return active if len(active) == 1 else active.browse()

    def _control_room(self, *, operator=False, admin=False, closing=False):
        self.ensure_one()
        compat.check_access(self, 'read')
        compat.check_access(self.call_id, 'read')
        if admin:
            require_admin(self)
        room = self.sudo()
        room._lock()
        if not room._account_matches() or room.ended_at or (room.closing and not closing):
            raise UserError('This conference has ended, is closing or belongs to a different account.')
        if not admin:
            leg = room._my_leg(self.env.uid)
            if not leg or (operator and leg != room.operator_id):
                raise AccessError('Only the current participant can perform this operation.')
            room._participant(leg)
        return room

    def _resource(self):
        if not self._account_matches() or not valid_sid(self.sid, 'CF'):
            raise UserError('Wait for a verified Twilio conference SID.')
        return self.env['connect.settings'].sudo().get_client().conferences(self.sid)

    def _checked_room(self, result):
        if (result.account_sid != self.account_sid or result.friendly_name != self.name
                or not valid_sid(result.sid, 'CF') or (self.sid and self.sid != result.sid)):
            raise UserError('Twilio returned a different conference.')
        return result

    def _checked_participant(self, item, leg=None):
        if (item.account_sid != self.account_sid or item.conference_sid != self.sid
                or not valid_sid(item.call_sid, 'CA') or (leg and item.call_sid != leg.sid)
                or (leg and item.label and item.label != leg.twilio_label)):
            raise UserError('Twilio returned a different participant.')
        return item

    def _participant(self, leg):
        if (not leg or leg.twilio_room_id != self or not valid_sid(leg.sid, 'CA')
                or not leg.twilio_joined_at or leg.twilio_left_at):
            raise UserError('The selected participant is not connected.')
        ref = self._resource().participants(leg.sid)
        current = self._checked_participant(request('participant check', ref.fetch), leg)
        if current.status != 'connected':
            raise UserError('The participant is no longer connected.')
        return ref, current

    def _participants(self):
        rows = request('conference participants', self._resource().participants.list, limit=5, page_size=5)
        return {self._checked_participant(item).call_sid: item for item in rows}

    def _verify_pair(self, *, held=None, consult=False, supervisor=False):
        expected = self.customer_id | self.operator_id
        if consult:
            expected |= self.consult_id
        if supervisor:
            expected |= self.supervisor_id
        members = self._participants()
        if (len(expected) != 2 + int(consult) + int(supervisor)
                or set(members) != set(expected.mapped('sid'))):
            raise UserError('Conference participants have changed. Refresh before continuing.')
        for leg in expected:
            item = self._checked_participant(members[leg.sid], leg)
            if item.status != 'connected' or leg.twilio_left_at or not leg.twilio_joined_at:
                raise UserError('Wait for all participants to connect.')
        if held is not None and members[self.customer_id.sid].hold is not held:
            raise UserError('Twilio has not confirmed the expected customer hold state.')
        return members

    def _hold(self, flag):
        resource, current = self._participant(self.customer_id)
        if current.hold is not flag:
            options = {'hold': flag}
            if flag and self.music:
                options.update(hold_url=self.music, hold_method='GET')
            result = request('customer hold', resource.update, **options)
            if self._checked_participant(result, self.customer_id).hold is not flag:
                raise UserError('Twilio has not confirmed the hold change. Refresh the conference.')
        self.customer_id.twilio_hold = flag
        self._update_state()

    def action_hold(self):
        room = self._control_room(operator=True)
        if not room.connected_at or room.consult_id:
            raise UserError('Wait for the customer or finish the consultation first.')
        room._hold(True)
        return reload_form()

    def action_resume(self):
        room = self._control_room(operator=True)
        if room.consult_id:
            raise UserError('Return from the consultation or transfer first.')
        room._verify_pair(supervisor=bool(room.supervisor_id))
        room._hold(False)
        room.issue = False
        return reload_form()

    def _restore_hold(self):
        # A late event can describe an old state. Read the actual participant
        # first and remove the consultant if isolation cannot be confirmed.
        self._lock()
        if (self.ended_at or self.closing or self.cancel_consult or not self.consult_id
                or self.customer_id.twilio_hold or not self._account_matches()):
            return
        try:
            self._hold(True)
            self.issue = 'Customer hold verified again. Check participants before continuing.'
        except UserError:
            self.cancel_consult = True
            self.issue = 'Hold unconfirmed. Stop speaking. The consultation is being canceled.'
            self._after_commit(ConferenceControl._stop_consult)
        self._reload()

    def _resume_checked(self):
        self._lock()
        if self.ended_at or self.closing or self.consult_id or not self._account_matches():
            return
        try:
            self._verify_pair()
            self._hold(False)
        except UserError:
            self.issue = 'Return not confirmed. Refresh participants and check the customer hold state.'
            self._reload()

    def _set_muted(self, muted):
        room = self._control_room()
        leg = room._my_leg(self.env.uid)
        if leg == room.supervisor_id:
            raise AccessError('Use the supervision modes to change who can hear you.')
        ref, member = room._participant(leg)
        if member.muted is not muted:
            result = room._checked_participant(request('microphone change', ref.update, muted=muted), leg)
            if result.muted is not muted:
                raise UserError('Twilio did not confirm the microphone change.')
        leg.twilio_mute = muted
        return reload_form()

    def action_mute(self):
        return self._set_muted(True)

    def action_unmute(self):
        return self._set_muted(False)

    def action_consult(self, extension):
        if not isinstance(extension, str) or not re.fullmatch('[0-9]{1,15}', extension):
            raise ValidationError('Enter a Twilio user extension.')
        room = self._control_room(operator=True)
        if room.consult_id or room.supervisor_id or not room.connected_at:
            raise UserError('Start a consultation only during a two-party call.')
        verified_callbacks(room.env)
        exten = room.env['connect.twilio.exten'].search([('number', '=', extension), ('model', '=', 'connect.user')])
        user = room.env['connect.user'].browse(exten.res_id).exists() if exten else False
        if not user or user.user.id == self.env.uid:
            raise ValidationError('Choose another operator’s Twilio extension.')
        target = room._employee_target(user, room.call_id.company_id or self.env.company)
        room._verify_pair()
        leg = room._reserve('consult', target, user)
        room._hold(True)
        room.consult_id = leg
        room.write({'cancel_consult': False, 'issue': False})
        room._update_state()
        room._after_commit(Conference._dial_leg, room.consult_id.id)
        return reload_form()

    def _remove_participant(self, leg):
        resource, current = self._participant(leg)
        if not request('participant removal', resource.delete):
            raise UserError('Twilio did not confirm participant removal.')

    def action_cancel_consult(self):
        room = self._control_room(operator=True)
        if not room.consult_id:
            raise UserError('There is no consultation to cancel.')
        room.cancel_consult = True
        room._after_commit(ConferenceControl._stop_consult)
        return reload_form()

    def _stop_consult(self):
        self._lock()
        leg = self.consult_id
        if not leg or not self.cancel_consult or self.ended_at or not self._account_matches():
            return
        try:
            if leg.twilio_joined_at:
                self._remove_participant(leg)
            elif leg.sid:
                client = self.env['connect.settings'].get_client()
                call = leg._twilio_fetch(client, leg.sid)
                if call.status in ('queued', 'initiated', 'ringing'):
                    call = request('consultation cancellation', client.calls(leg.sid).update, status='canceled')
                    leg._twilio_validate_snapshot(call, leg.sid)
                if call.status not in CALL_END_STATUSES:
                    raise UserError('Waiting for the participant callback.')
            elif leg.twilio_dispatched:
                raise UserError('Waiting for the invitation outcome.')
            self._left(leg, 'completed' if leg.twilio_joined_at else 'canceled')
        except UserError:
            self.issue = 'Cancellation pending. Keep the customer on hold and refresh participants.'
            self._reload()

    def action_transfer(self):
        room = self._control_room(operator=True)
        old, replacement = room.operator_id, room.consult_id
        if not replacement or not replacement.twilio_joined_at or room.cancel_consult:
            raise UserError('Wait for the colleague to join before transferring.')
        members = room._verify_pair(held=True, consult=True)
        other = members[replacement.sid]
        if (other.muted is not False or other.hold is not False or other.coaching
                or members[old.sid].end_conference_on_exit is not False):
            raise UserError('Check the colleague’s microphone and the operator exit setting first.')
        room._remove_participant(old)
        room._mark_left(old, 'completed')
        room.write({'operator_id': replacement.id, 'consult_id': False, 'issue': False})
        room._update_state()
        room._after_commit(ConferenceControl._resume_checked)
        return room._open_call()

    def _open_call(self):
        return {'type': 'ir.actions.act_window', 'res_model': 'connect.call',
                'view_mode': 'form', 'res_id': self.call_id.id, 'target': 'current'}

    def _supervisor_options(self, mode):
        if mode == 'coach':
            return {'muted': False, 'coaching': True, 'call_sid_to_coach': self.operator_id.sid}
        return {'muted': mode == 'listen', 'coaching': False}

    def _supervise(self, mode):
        room = self._control_room(admin=True)
        if not room.env['connect.settings'].get_param('twilio_conference_supervise'):
            raise AccessError('Supervision is disabled.')
        if not room.connected_at or room.consult_id or self.env.uid == room.operator_user.id:
            raise UserError('Choose an active two-party conversation between other people.')
        leg = room.supervisor_id
        if leg:
            if leg.twilio_member_user.id != self.env.uid:
                raise AccessError('Another supervisor is already on this conference.')
            room._verify_pair(supervisor=True)
            resource, current = room._participant(leg)
            options = room._supervisor_options(mode)
            changed = room._checked_participant(request('supervision change', resource.update, **options), leg)
            if (changed.muted is not options['muted'] or changed.coaching is not options['coaching']
                    or (mode == 'coach' and changed.call_sid_to_coach != room.operator_id.sid)):
                raise UserError('Twilio did not confirm the requested supervision mode.')
            leg.twilio_mute = changed.muted
            room.supervision = mode
        else:
            verified_callbacks(room.env)
            room._verify_pair()
            employee = room.env['connect.user'].search([('user', '=', self.env.uid)], limit=1)
            target = room._employee_target(employee, room.call_id.company_id or self.env.company)
            leg = room._reserve('supervisor', target, employee)
            room.write({'supervisor_id': leg.id, 'supervision': mode, 'issue': False})
            room._after_commit(Conference._dial_leg, leg.id)
        room._reload()
        return reload_form()

    def action_listen(self):
        return self._supervise('listen')

    def action_coach(self):
        return self._supervise('coach')

    def action_barge(self):
        return self._supervise('barge')

    def action_leave_supervision(self):
        room = self._control_room(admin=True)
        leg = room.supervisor_id
        if not leg or leg.twilio_member_user.id != self.env.uid:
            raise AccessError('Only the connected supervisor can leave this way.')
        room._remove_participant(leg)
        room._left(leg, 'completed')
        return reload_form()

    def _end(self):
        if not self.sid:
            root = self.root_id
            if root.sid:
                client = self.env['connect.settings'].get_client()
                call = root._twilio_fetch(client, root.sid)
                if call.status in ('queued', 'initiated', 'ringing'):
                    call = request('call cancellation', client.calls(root.sid).update, status='canceled')
                    root._twilio_validate_snapshot(call, root.sid)
                if call.status not in CALL_END_STATUSES:
                    raise UserError('Wait for a confirmed conference or terminal call status.')
            elif root.twilio_dispatched:
                raise UserError('Wait for Twilio to confirm the call SID.')
        else:
            resource = self._resource()
            current = self._checked_room(request('conference lookup', resource.fetch))
            if current.status != 'completed':
                changed = self._checked_room(request('conference end', resource.update, status='completed'))
                if changed.status != 'completed':
                    raise UserError('Twilio has not confirmed the end of the conference.')
        self._finish()

    def _close_remote(self):
        self._lock()
        if self.ended_at or not self.closing or not self._account_matches():
            return
        try:
            self._end()
        except UserError:
            if not self.connected_at:
                try:
                    self._close_unbridged()
                    return
                except UserError:
                    pass
            self.issue = 'End not confirmed. Check Twilio and refresh the conference.'
            self._reload()

    def _cancel_invitations(self, leg_ids):
        """Stop calls that never joined a room which has already ended."""
        if not self.ended_at or not self._account_matches():
            return
        client = self.env['connect.settings'].get_client()
        for leg in self.leg_ids.filtered(
                lambda line: line.id in leg_ids and line.sid and not line.twilio_joined_at):
            try:
                current = leg._twilio_fetch(client, leg.sid)
                if current.status not in CALL_END_STATUSES:
                    status = 'completed' if current.status == 'in-progress' else 'canceled'
                    request('invitation cancellation', client.calls(leg.sid).update, status=status)
            except UserError:
                _logger.warning('Could not cancel conference leg %s', leg.id)

    def _close_unbridged(self):
        # Twilio can reject a conference update before two parties have
        # bridged (16001). Do not strand the other party in the waiting room.
        client = self.env['connect.settings'].get_client()
        for leg in self.leg_ids.filtered(lambda line: not line.twilio_left_at):
            if not leg.sid and not leg.twilio_dispatched:
                continue
            if (not leg.sid or leg.call != self.call_id or leg.twilio_account_sid != self.account_sid):
                raise UserError('Cannot confirm the waiting call.')
            current = leg._twilio_fetch(client, leg.sid)
            if current.status not in CALL_END_STATUSES:
                status = 'completed' if current.status == 'in-progress' else 'canceled'
                result = request('waiting call cleanup', client.calls(leg.sid).update, status=status)
                if leg._twilio_validate_snapshot(result, leg.sid).status not in CALL_END_STATUSES:
                    raise UserError('The waiting call is still active.')
        self._finish()

    def action_end(self):
        admin = self.env.uid == SUPERUSER_ID or self.env.user.has_group(ADMIN)
        room = self._control_room(operator=not admin, admin=admin, closing=True)
        try:
            room._end()
        except UserError:
            if room.connected_at:
                raise
            # Twilio rejects the end of a room before the first bridge.
            room._close_unbridged()
        return room._open_call()

    def action_refresh(self):
        """Reconcile a known room by account, exact friendly name and label."""
        admin = self.env.uid == SUPERUSER_ID or self.env.user.has_group(ADMIN)
        room = self._control_room(admin=admin, closing=True)
        if not room.sid:
            client = self.env['connect.settings'].get_client()
            rows = request('conference discovery', client.conferences.list, friendly_name=room.name, limit=2)
            if len(rows) != 1:
                raise UserError('No unique conference yet. Check for an outstanding invitation.')
            room.sid = room._checked_room(rows[0]).sid
        current = room._checked_room(request('conference lookup', room._resource().fetch))
        if current.status == 'completed':
            room._finish()
            return room._open_call()
        members = room._participants()
        pairs = []
        for sid, item in members.items():
            leg = room.leg_ids.filtered(lambda l: l.sid == sid or (not l.sid and l.twilio_label == item.label
                                                                   and l.twilio_dispatched))
            if len(leg) != 1 or leg.twilio_left_at or not room._bind_leg(leg, sid):
                raise UserError('An unexpected participant is present. Verify the conference in Twilio.')
            pairs.append((leg, room._checked_participant(item, leg)))
        room.write({'last_check': fields.Datetime.now(), 'issue': False})
        for leg, item in pairs:
            leg.write({'twilio_hold': bool(item.hold), 'twilio_mute': bool(item.muted)})
            if item.status == 'connected':
                room._joined(leg)
        for leg in room.leg_ids.filtered(lambda ch: not ch.twilio_left_at and ch.sid not in members):
            if leg.sid:
                snapshot = leg._twilio_fetch(self.env['connect.settings'].get_client(), leg.sid)
                if snapshot.status in CALL_END_STATUSES:
                    leg.duration = int(snapshot.duration or 0)
                    room._left(leg, snapshot.status)
                elif leg.twilio_joined_at:
                    room.issue = 'A call is still active outside the participant list. Verify its status.'
            elif leg.twilio_dispatched:
                room.issue = 'Invitation not confirmed. Check Twilio before placing a new call.'
        if room.cancel_consult and room.consult_id:
            room._after_commit(ConferenceControl._stop_consult)
        room._update_state()
        return reload_form()
