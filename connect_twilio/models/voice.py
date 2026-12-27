"""Twilio call control and recovery on the shared Connect ledger (ADR-106)."""

import logging
import re
from datetime import timedelta, timezone

from psycopg2.errors import UniqueViolation

from odoo import SUPERUSER_ID, api, fields, models, release
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.addons.connect.models.channel import CALL_END_STATUSES

_logger = logging.getLogger(__name__)

PROGRESS = ('queued', 'initiated', 'ringing', 'in-progress')
CALL_SID = re.compile(r'CA[0-9a-fA-F]{32}')
AMD_RESULTS = [
    ('human', 'Human'), ('fax', 'Fax'), ('machine', 'Machine'),
    ('machine_start', 'Answering machine'),
    ('machine_end_beep', 'Machine greeting ended with a beep'),
    ('machine_end_silence', 'Machine greeting ended with silence'),
    ('machine_end_other', 'Machine greeting ended'),
    ('unknown', 'Unknown'),
]


class Channel(models.Model):
    _inherit = 'connect.channel'

    twilio_account_sid = fields.Char(readonly=True, copy=False, index=True, groups='connect.group_admin')
    # Every event of a root call looks for legs that arrived before it.
    parent_sid = fields.Char(index=True)
    twilio_sequence = fields.Integer(readonly=True, copy=False)
    twilio_registered = fields.Boolean(readonly=True, copy=False)
    twilio_checked_at = fields.Datetime(readonly=True, copy=False)
    twilio_started_at = fields.Datetime(readonly=True, copy=False)
    twilio_answered_by = fields.Selection(AMD_RESULTS, readonly=True, copy=False)
    twilio_detection_ms = fields.Integer(readonly=True, copy=False)

    if release.version_info[0] >= 19:
        _twilio_leg = models.Constraint('UNIQUE(twilio_account_sid, sid)', 'Duplicate Twilio call leg.')
    else:
        _sql_constraints = [('twilio_leg', 'UNIQUE(twilio_account_sid, sid)', 'Duplicate Twilio call leg.')]

    @api.model
    def _twilio_originated(self, sid, values):
        """Show the cancel action even before the first status callback."""
        account = self.env['connect.settings'].get_param('account_sid')
        channel = self.search([('sid', '=', sid)], limit=1)
        if channel:
            if channel.twilio_account_sid and channel.twilio_account_sid != account:
                raise ValidationError('The call SID already belongs to another account.')
            # An early callback can already have created a call.
            channel.write(dict(values, twilio_account_sid=account))
            if channel.call:
                channel.call.write({key: values[key] for key in (
                    'caller_user', 'caller_pbx_user', 'partner', 'called', 'call_type')})
        else:
            try:
                with self.env.cr.savepoint():
                    channel = self.create(dict(values, sid=sid, status='queued', twilio_account_sid=account))
            except UniqueViolation as exc:
                if exc.diag.constraint_name != 'connect_channel_twilio_leg':
                    raise
                # A signed callback committed after this snapshot was taken.
                # Merge our business context in a fresh transaction. Never
                # repeat the phone call or replace the callback's status.
                self._twilio_merge_origin(account, sid, values)
                return self.browse()
        if not channel.call:
            self.env['connect.call'].process_call_event(channel)
        channel._twilio_link_waiting_children()
        return channel

    @api.model
    def _twilio_merge_origin(self, account, sid, values):
        registry = self.env.registry

        def merge():
            try:
                with registry.cursor() as cr:
                    env = api.Environment(cr, SUPERUSER_ID, {})
                    channels = env['connect.channel']
                    if (account == env['connect.settings'].get_param('account_sid')
                            and channels.search_count([('sid', '=', sid), ('twilio_account_sid', '=', account)])):
                        channels._twilio_originated(sid, values)
            except Exception as exc:
                _logger.warning('Could not merge Twilio call context (%s)', type(exc).__name__)

        self.env.cr.postcommit.add(merge)

    def _twilio_link_waiting_children(self):
        if not self.twilio_account_sid:
            return
        waiting = self.search([('parent_sid', '=', self.sid), ('call', '=', False),
                               ('twilio_account_sid', '=', self.twilio_account_sid)])
        if waiting:
            waiting.write({'parent_channel': self.id, 'call': self.call.id})
            for child in waiting:
                self.env['connect.call'].process_call_event(child)

    def _ready_for_registration(self):
        if self.sudo().twilio_account_sid:
            if self.twilio_registered:
                return False
            if self.status in CALL_END_STATUSES and self.sudo().search_count([
                ('parent_sid', '=', self.sid), ('call', '=', False),
                ('twilio_account_sid', '=', self.sudo().twilio_account_sid),
            ], limit=1):
                return False
        return super()._ready_for_registration()

    @api.model
    def _twilio_amd(self, data):
        sid = data.get('CallSid', '')
        account = self.env['connect.settings'].get_param('account_sid')
        result = data.get('AnsweredBy')
        if (not account or data.get('AccountSid') != account or not CALL_SID.fullmatch(sid)
                or result not in dict(AMD_RESULTS)):
            return False
        channel = self.search([('sid', '=', sid)], limit=1)
        if channel and channel.twilio_account_sid != account:
            return False
        if not channel:
            # AMD may beat the first status. The normal event fills in
            # direction, parties and parent without creating a second leg.
            channel = self.create({'sid': sid, 'twilio_account_sid': account})
        duration = str(data.get('MachineDetectionDuration') or '')
        if (not channel.twilio_answered_by or channel.twilio_answered_by == 'unknown'
                or (channel.twilio_answered_by == 'machine' and result.startswith('machine_'))):
            channel.twilio_answered_by = result
        if duration.isdecimal() and len(duration) < 9 and not channel.twilio_detection_ms:
            channel.twilio_detection_ms = int(duration)
        if channel.call:
            self.env['connect.settings'].connect_reload_view('connect.call')
        return True

    @api.model
    def _twilio_mobile_agent(self, data, parent):
        """The operator whose mobile fallback this leg rings, on a customer's inbound call."""
        agents = self.env['connect.user']
        called = data.get('Called')
        if (not called or data.get('Direction') != 'outbound-dial'
                or parent.technical_direction != 'inbound' or parent.caller_pbx_user):
            return agents
        agents = agents.search([('twilio_mobile_fallback', '=', True),
                                ('twilio_mobile_number', '=', called)], limit=2)
        return agents if len(agents) == 1 else agents.browse()

    @api.model
    def _twilio_status(self, data):
        sid = data.get('CallSid')
        status = data.get('CallStatus')
        account = data.get('AccountSid')
        settings = self.env['connect.settings']
        if not sid or status not in PROGRESS + CALL_END_STATUSES:
            return self.browse()
        if account and account != settings.get_param('account_sid'):
            return self.browse()
        previous = self.search([('sid', '=', sid)], order='id', limit=1)
        if previous.twilio_account_sid and account and previous.twilio_account_sid != account:
            return self.browse()
        parent_sid = data.get('ParentCallSid')
        if parent_sid and (parent_sid == sid or (previous.parent_sid and previous.parent_sid != parent_sid)):
            return self.browse()
        parent = self.browse()
        if parent_sid and account:
            parent = self.search([('sid', '=', parent_sid)], limit=1)
            if parent.twilio_account_sid and parent.twilio_account_sid != account:
                return self.browse()
        seq = str(data.get('SequenceNumber', ''))
        sequence = int(seq) + 1 if seq.isdecimal() and len(seq) < 9 else 0
        if data.get('AnsweredBy') and previous:
            self._twilio_amd(data)
        if previous.status in CALL_END_STATUSES:
            # A REST response to a hangup can omit the final duration.
            if status == previous.status and data.get('CallDuration') and not previous.duration:
                previous.duration = int(data['CallDuration'])
                if previous.call and not previous.parent_sid:
                    previous.call.duration = previous.duration
            return self.browse()
        if previous.status in PROGRESS and status in PROGRESS:
            if (PROGRESS.index(status) <= PROGRESS.index(previous.status)
                    or (sequence and sequence <= previous.twilio_sequence)):
                return self.browse()
        early_amd = previous and not previous.status and previous.twilio_answered_by
        params = self._map_twilio_params(data)
        agent = self._twilio_mobile_agent(data, parent) if not previous else self.env['connect.user']
        if agent:
            params['called_pbx_user_id'] = agent.id
        channel = self.process_channel_event(params)
        if agent:
            # Both numbers on a mobile fallback leg belong to the company.
            # The customer is the one already found on the inbound parent.
            channel.partner = parent.partner
        if early_amd:
            channel.partner = channel._find_partner(
                channel.caller_pbx_user, channel.called_pbx_user, channel.caller,
                channel.called, channel.technical_direction)
        if account and not channel.twilio_account_sid:
            channel.twilio_account_sid = account
        if parent_sid and not channel.parent_sid:
            channel.parent_sid = parent_sid
        if sequence:
            channel.twilio_sequence = sequence
        if data.get('AnsweredBy') and not previous:
            self._twilio_amd(data)
        return channel

    @api.model
    def _twilio_validate_snapshot(self, snapshot, sid):
        account = self.env['connect.settings'].get_param('account_sid')
        if not account or snapshot.account_sid != account or snapshot.sid != sid or not CALL_SID.fullmatch(sid):
            raise UserError('Twilio returned a different account or call.')
        if snapshot.status not in PROGRESS + CALL_END_STATUSES:
            raise UserError('Twilio returned an unrecognized call state.')
        return snapshot

    @api.model
    def _twilio_fetch(self, client, sid):
        if not CALL_SID.fullmatch(sid or ''):
            raise ValidationError('Enter a Twilio Call SID beginning with CA followed by 32 hexadecimal digits.')
        try:
            snapshot = client.calls(sid).fetch()
        except Exception as exc:
            raise UserError('Unable to read the Twilio call (%s).' % (
                getattr(exc, 'code', None) or type(exc).__name__)) from None
        return self._twilio_validate_snapshot(snapshot, sid)

    @api.model
    def _twilio_apply_snapshot(self, snapshot):
        """Apply an authenticated REST response through the callback adapter."""
        # REST snapshots have passed account and SID validation. Keep them
        # independent of the permissions of a user refreshing the call.
        self = self.with_user(SUPERUSER_ID)
        leg = self.search([('sid', '=', snapshot.sid)], limit=1)
        # A leg recorded from an unverified callback carries no account yet.
        # The authenticated snapshot identifies it. Refuse only another account.
        if leg.twilio_account_sid and leg.twilio_account_sid != snapshot.account_sid:
            raise UserError('A channel outside the current Twilio account already uses this SID.')
        data = {
            'AccountSid': snapshot.account_sid, 'CallSid': snapshot.sid,
            'ParentCallSid': snapshot.parent_call_sid or None,
            'Caller': snapshot._from or leg.caller, 'Called': snapshot.to or leg.called,
            'To': snapshot.to or leg.to, 'Direction': snapshot.direction or leg.technical_direction,
            'CallStatus': snapshot.status, 'CallDuration': snapshot.duration or 0,
            'AnsweredBy': snapshot.answered_by,
        }
        if leg.twilio_queue_entry_id:
            # Queue agent legs are independent REST calls. Only the
            # confirmed bridge can count as an answered call.
            leg.twilio_queue_entry_id._leg_status(leg, data)
        else:
            self.env['connect.call'].on_call_status(data)
        if not leg:
            leg = self.search([('sid', '=', snapshot.sid)], limit=1)
        if leg:
            if snapshot.start_time:
                started = snapshot.start_time
                if started.tzinfo:
                    started = started.astimezone(timezone.utc).replace(tzinfo=None)
                leg.twilio_started_at = started
            leg.twilio_checked_at = fields.Datetime.now()
            if leg.call and not leg.parent_sid:
                # Concurrent final callbacks can leave a child without its
                # parent. A finished root ignores the repeated status above.
                leg._twilio_link_waiting_children()
        return leg

    @api.model
    def _twilio_recover(self, client, sid):
        """Read a specific call, its direct dial legs and known transfer legs, including missed callbacks."""
        requested = self._twilio_fetch(client, sid)
        snapshot = self._twilio_fetch(client, requested.parent_call_sid) if requested.parent_call_sid else requested
        if snapshot.parent_call_sid:
            raise UserError('Use the original parent Call SID for recovery.')
        try:
            children = client.calls.list(parent_call_sid=snapshot.sid, limit=101)
        except Exception as exc:
            raise UserError('Unable to list Twilio call legs (%s).' % (
                getattr(exc, 'code', None) or type(exc).__name__)) from None
        # A freshly fetched child may not yet be listed by the parent.
        if requested.parent_call_sid and not any(child.sid == sid for child in children):
            children.append(requested)
        if len(children) > 100:
            raise UserError('This call exceeds the recovery limit of 100 child legs.')
        for child in children:
            self._twilio_validate_snapshot(child, child.sid)
            if child.parent_call_sid != snapshot.sid:
                raise UserError('Twilio returned an unrelated call leg.')
        # Apply child outcomes before a terminal root so CRM sees the
        # complete conversation even when the entire call was missed.
        for child in reversed(children):
            self._twilio_apply_snapshot(child)
        # A blind transfer places its new leg below a dial leg, outside the
        # list above. Refresh the unfinished ones this ledger already knows.
        deeper = self.sudo().search([
            ('parent_sid', 'in', [child.sid for child in children]),
            ('twilio_account_sid', '=', snapshot.account_sid),
            ('status', 'not in', CALL_END_STATUSES)], order='id', limit=20)
        for leg in deeper:
            try:
                with self.env.cr.savepoint():
                    self._twilio_apply_snapshot(self._twilio_fetch(client, leg.sid))
            except UserError:
                _logger.warning('Unable to refresh Twilio transfer leg %s', leg.id)
        return self._twilio_apply_snapshot(snapshot)

    @api.model
    def _cron_twilio_reconcile(self):
        settings = self.env['connect.settings'].sudo()
        account = settings.get_param('account_sid')
        if not account or not settings.get_param('twilio_reconcile_calls'):
            return
        now = fields.Datetime.now()
        legs = self.sudo().search([
            ('twilio_account_sid', '=', account), ('sid', '!=', False),
            ('create_date', '>=', now - timedelta(days=3)),
            ('write_date', '<', now - timedelta(minutes=2)),
            '|', ('status', 'not in', CALL_END_STATUSES), ('call', '=', False),
        ], order='write_date, id', limit=20)
        if not legs:
            return
        client = settings.get_client()
        seen = set()
        for leg in legs:
            sid = leg.sid if leg.twilio_queue_entry_id or leg.twilio_room_id else (leg.parent_sid or leg.sid)
            # An earlier recovery in this run may already have settled the leg.
            if sid in seen or (leg.status in CALL_END_STATUSES and leg.call):
                continue
            seen.add(sid)
            try:
                with self.env.cr.savepoint():
                    if leg.twilio_queue_entry_id or leg.twilio_room_id:
                        leg._twilio_apply_snapshot(leg._twilio_fetch(client, leg.sid))
                    else:
                        leg._twilio_recover(client, sid)
            except Exception as exc:
                # One unreadable leg must not stop the rest of the batch.
                leg.twilio_checked_at = now
                _logger.warning('Unable to reconcile Twilio channel %s (%s)', leg.id, type(exc).__name__)
            else:
                # Recovery can leave this leg untouched, for example beyond
                # the transfer leg limit. Rotate it out of the next batch.
                if not leg.twilio_checked_at or leg.twilio_checked_at < now:
                    leg.twilio_checked_at = now


class Call(models.Model):
    _inherit = 'connect.call'

    twilio_remote_deleted = fields.Boolean('Twilio log deleted', compute='_compute_twilio_control')
    twilio_root_sid = fields.Char('Root Call SID', compute='_compute_twilio_control')
    twilio_control = fields.Selection([('cancel', 'Cancel'), ('hangup', 'End')],
                                      compute='_compute_twilio_control')
    twilio_answered_by = fields.Selection(AMD_RESULTS, string='Answered by Twilio AMD',
                                          compute='_compute_twilio_control')
    twilio_detection_ms = fields.Integer('Detection time (ms)', compute='_compute_twilio_control')
    twilio_started_at = fields.Datetime('Twilio start', compute='_compute_twilio_control')
    twilio_checked_at = fields.Datetime('Last REST check', compute='_compute_twilio_control')

    def register_call(self, channel, params):
        result = super().register_call(channel, params)
        # Mark the same root that process_call_event asks for readiness. A
        # transferred leg's parent is itself a child.
        legs = channel.call.sudo().channels.sorted('id')
        root = (legs.filtered(lambda leg: not leg.parent_channel)[:1] or legs[:1] or channel).sudo()
        if self.env.su and root.twilio_account_sid:
            root.twilio_registered = True
        return result

    def _twilio_root(self):
        self.ensure_one()
        account = self.env['connect.settings'].get_param('account_sid')
        roots = self.sudo().channels.filtered(
            lambda c: account and c.twilio_account_sid == account and not c.parent_sid
            and not c.parent_channel and CALL_SID.fullmatch(c.sid or ''))
        return roots if len(roots) == 1 else roots.browse()

    def _twilio_control_for(self, root):
        if not root or root.twilio_room_id or root.twilio_log_deleted_at or root.status not in PROGRESS:
            return False
        # An inbound parent can remain 'ringing' locally while the Dial
        # callback already confirms a connected operator.
        active = self._twilio_connected_children(root)
        if not self.env.user.has_group('connect.group_admin'):
            if not self.env.user.has_group('connect.group_user'):
                return False
            if root.caller_user.id != self.env.uid and self.env.uid not in active.called_user.ids:
                return False
        return 'hangup' if root.status == 'in-progress' or active else 'cancel'

    def _twilio_connected_children(self, root):
        return root.call.channels.filtered(
            lambda ch: ch.parent_channel == root and ch.status == 'in-progress'
            and ch.twilio_account_sid == root.twilio_account_sid)

    @api.depends_context('uid', 'company')
    @api.depends('channels.status', 'channels.twilio_answered_by', 'channels.twilio_checked_at',
                 'channels.twilio_detection_ms', 'channels.twilio_account_sid', 'channels.sid',
                 'channels.twilio_started_at', 'channels.parent_channel', 'channels.parent_sid',
                 'channels.caller_user', 'channels.called_user', 'channels.twilio_log_deleted_at')
    def _compute_twilio_control(self):
        for call in self:
            root = call._twilio_root()
            amd = root.call.channels.filtered('twilio_answered_by')[:1]
            call.twilio_remote_deleted = bool(root.twilio_log_deleted_at)
            call.twilio_root_sid = root.sid
            call.twilio_control = call._twilio_control_for(root)
            call.twilio_answered_by = amd.twilio_answered_by
            call.twilio_detection_ms = amd.twilio_detection_ms
            call.twilio_started_at = root.twilio_started_at
            call.twilio_checked_at = root.twilio_checked_at

    def _twilio_action_root(self):
        self.ensure_one()
        self.check_access('read')
        root = self._twilio_root()
        if root.twilio_log_deleted_at:
            raise UserError('The Twilio log was deleted. Local call details are still available.')
        if not root:
            raise UserError('No unambiguous call in the current Twilio account.')
        return root

    def action_twilio_refresh(self):
        root = self._twilio_action_root()
        if root.twilio_room_id and not root.twilio_room_id.ended_at:
            return root.twilio_room_id.with_env(self.env).action_refresh()
        client = self.env['connect.settings'].get_client()
        root._twilio_recover(client, root.sid)
        return {'type': 'ir.actions.client', 'tag': 'reload'}

    def _twilio_stop(self, action):
        root = self._twilio_action_root()
        if self._twilio_control_for(root) != action:
            raise AccessError('You can control only your own active Twilio call in its current state.')
        client = self.env['connect.settings'].get_client()
        current = root._twilio_fetch(client, root.sid)
        if current.parent_call_sid:
            raise UserError('This call is not a Twilio root leg.')
        expected = ('in-progress',) if action == 'hangup' else ('queued', 'initiated', 'ringing')
        if current.status not in expected:
            root._twilio_apply_snapshot(current)
            return {'type': 'ir.actions.client', 'tag': 'display_notification', 'params': {
                'title': 'Call state changed', 'message': 'Twilio now reports %s. No command was sent.' % current.status,
                'type': 'warning', 'next': {'type': 'ir.actions.client', 'tag': 'reload'},
            }}
        if root.caller_user.id != self.env.uid and not self.env.user.has_group('connect.group_admin'):
            # A transfer can end the operator's participation without
            # ending the customer leg. Verify both before disconnecting.
            mine = self._twilio_connected_children(root).filtered(lambda ch: ch.called_user.id == self.env.uid)
            if len(mine) != 1:
                raise AccessError('Unable to verify your active Twilio leg.')
            peer = root._twilio_fetch(client, mine.sid)
            queue = mine.twilio_queue_entry_id
            linked = (queue.connected_at and queue.reserved_sid == mine.sid and queue.caller_sid == root.sid
                      if queue else peer.parent_call_sid == root.sid)
            if not linked or peer.status != 'in-progress':
                raise AccessError('Your leg is no longer connected. Refresh the call.')
        target = 'canceled' if action == 'cancel' else 'completed'
        try:
            response = client.calls(root.sid).update(status=target)
        except Exception as exc:
            raise UserError('Twilio did not confirm the command (%s). Refresh before retrying.' % (
                getattr(exc, 'code', None) or type(exc).__name__)) from None
        root._twilio_validate_snapshot(response, root.sid)
        root._twilio_apply_snapshot(response)
        return {'type': 'ir.actions.client', 'tag': 'reload'}

    def action_twilio_cancel(self):
        return self._twilio_stop('cancel')

    def action_twilio_hangup(self):
        return self._twilio_stop('hangup')


class Settings(models.Model):
    _inherit = 'connect.settings'

    def action_twilio_recover_call(self):
        sid = self._twilio_recovery_sid('twilio_recover_sid')
        root = self.env['connect.channel'].sudo()._twilio_recover(self.get_client(), sid)
        if not root.call:
            raise UserError('No matching Twilio call was found.')
        root.call.with_env(self.env).check_access('read')
        self.twilio_recover_sid = False
        return {'type': 'ir.actions.act_window', 'res_model': 'connect.call', 'res_id': root.call.id,
                'view_mode': 'form', 'target': 'current'}
