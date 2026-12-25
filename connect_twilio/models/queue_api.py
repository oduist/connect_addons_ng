"""Opt-in remote operations for Enqueue's existing queues and visits."""

from odoo.addons.connect import compat
from odoo import api, fields, models
from odoo.addons.connect.compat import invalidate_read_access
from odoo.exceptions import AccessError, UserError, ValidationError

from .queue import HANGUP
from .twilio_api import (
    account_sid, callback_url, reload_form, request, require_admin, valid_sid, verified_callbacks,
)

ADMIN = 'connect.group_admin'


def _check_queue(row, account, sid=None):
    if (row.account_sid != account or not valid_sid(row.sid, 'QU') or (sid and row.sid != sid)
            or not row.friendly_name or not isinstance(row.current_size, int)
            or not isinstance(row.max_size, int)):
        raise UserError('Twilio returned an unexpected queue or account.')
    return row


def _check_member(member, queue_sid, caller=None):
    if (member.queue_sid != queue_sid or not valid_sid(member.call_sid, 'CA')
            or (caller and member.call_sid != caller)):
        raise UserError('Twilio returned an unexpected queue member.')
    return member


def _management(env):
    if not env['connect.settings'].get_param('twilio_queue_management'):
        raise AccessError('Remote queue management is disabled in Twilio settings.')


class Settings(models.Model):
    _inherit = 'connect.settings'

    twilio_queue_management = fields.Boolean('Manage remote queues', groups=ADMIN,
        help='Allow administrators to create, change or remove Twilio queues and redirect waiting callers.')
    twilio_queue_inventory = fields.Text('Twilio queues', groups=ADMIN, readonly=True, copy=False)

    def action_twilio_list_queues(self):
        self.ensure_one()
        require_admin(self)
        account = account_sid(self.env)
        rows = request('queue list', self.get_client().queues.list, limit=201, page_size=50)
        lines = []
        for row in rows[:200]:
            _check_queue(row, account)
            lines.append('%s   %s   %s/%s' % (row.sid, ' '.join(row.friendly_name.split()),
                                              row.current_size, row.max_size))
        if len(rows) > 200:
            lines.append('More than 200 queues. Link other queues by exact SID.')
        self.twilio_queue_inventory = '\n'.join(lines) or 'No queues found.'
        return True


class Queue(models.Model):
    _inherit = 'connect.twilio.queue'

    twilio_queue_account = fields.Char(readonly=True, copy=False, groups=ADMIN)
    twilio_queue_lookup = fields.Char('Queue SID to link', copy=False, groups=ADMIN)
    twilio_queue_checked = fields.Datetime('Last check', readonly=True, copy=False, groups=ADMIN)
    twilio_queue_size = fields.Integer('Waiting', readonly=True, copy=False, groups=ADMIN)
    twilio_queue_limit = fields.Integer('Remote capacity', readonly=True, copy=False, groups=ADMIN)
    twilio_queue_average = fields.Integer('Average wait (seconds)', readonly=True, copy=False, groups=ADMIN)
    twilio_queue_members = fields.Text('Waiting callers', readonly=True, copy=False, groups=ADMIN)
    twilio_queue_rename = fields.Char('New queue name', copy=False, groups=ADMIN)
    twilio_queue_capacity = fields.Integer('New capacity', copy=False, groups=ADMIN,
        help='Use 1 to 5000. Zero keeps the current value or the Twilio default on creation.')
    twilio_manage_queue = fields.Boolean(compute='_compute_manage_queue', groups=ADMIN)

    _queue_readonly = frozenset({
        'sid', 'twilio_queue_account', 'twilio_queue_checked', 'twilio_queue_members',
        'twilio_queue_size', 'twilio_queue_limit', 'twilio_queue_average',
    })

    def _compute_manage_queue(self):
        self.twilio_manage_queue = self.env['connect.settings'].get_param('twilio_queue_management')

    @api.model_create_multi
    def create(self, vals_list):
        if (any(self._queue_readonly.intersection(vals) for vals in vals_list)
                or any(self.env.context.get('default_' + key) for key in self._queue_readonly)):
            raise AccessError('Use Link Queue to associate a Twilio queue.')
        return super().create(vals_list)

    def write(self, vals):
        if self._queue_readonly.intersection(vals):
            raise AccessError('Queue bindings and snapshots are managed by the Twilio actions.')
        if 'name' in vals and any(q.sid and vals['name'] != q.name for q in self):
            raise ValidationError('Use Apply Changes to rename a linked queue.')
        result = super().write(vals)
        if 'agents' in vals:
            invalidate_read_access(self.env, self._name, 'connect.twilio.queue.entry')
        return result

    @api.constrains('twilio_queue_capacity', 'twilio_queue_rename')
    def _check_remote_options(self):
        for queue in self:
            if not 0 <= queue.twilio_queue_capacity <= 5000:
                raise ValidationError('Use a capacity from 1 to 5000 or zero to keep the current value.')
            if queue.twilio_queue_rename and not 1 <= len(queue.twilio_queue_rename.strip()) <= 64:
                raise ValidationError('Enter a distinct queue name with up to 64 characters.')

    def _queue_matches(self, data):
        """A signed callback may discover a binding, never replace an existing one."""
        self.ensure_one()
        bound = self.sudo().twilio_queue_account
        configured = self.env['connect.settings'].get_param('account_sid')
        return (not bound or bound == configured) and (
            not data.get('AccountSid') or data['AccountSid'] == configured) and (
            not data.get('QueueSid') or not self.sid or data['QueueSid'] == self.sid)

    def _observe_queue(self, data):
        if not self._queue_matches(data):
            raise AccessError('The callback belongs to another queue or account.')
        if data.get('QueueSid') and (not self.sid or not self.twilio_queue_account):
            super().write({'sid': data['QueueSid'], 'twilio_queue_account': data.get('AccountSid') or
                           self.env['connect.settings'].get_param('account_sid')})

    def _snapshot_queue(self, row, **extra):
        super().write(dict(sid=row.sid, twilio_queue_account=row.account_sid,
                           twilio_queue_checked=fields.Datetime.now(), twilio_queue_lookup=False,
                           twilio_queue_size=row.current_size, twilio_queue_limit=row.max_size,
                           twilio_queue_average=row.average_wait_time or 0, twilio_queue_members=False, **extra))

    def _fetch_queue(self, *, linking=False, manage=False):
        self.ensure_one()
        require_admin(self)
        if manage:
            _management(self.env)
        sid = self.sid or (linking and (self.twilio_queue_lookup or '').strip())
        if not valid_sid(sid, 'QU') or not self._queue_matches({}):
            raise ValidationError('Choose a Queue SID from this Twilio account.')
        account = account_sid(self.env)
        client = self.env['connect.settings'].get_client()
        resource = client.queues(sid)
        row = _check_queue(request('queue lookup', resource.fetch), account, sid)
        if row.friendly_name != self.name:
            raise UserError('The Twilio name does not match. Verify routing before linking this queue.')
        return resource, row

    def action_twilio_refresh_queue(self):
        resource, row = self._fetch_queue(linking=True)
        self._snapshot_queue(row)
        return reload_form()

    def action_twilio_create_queue(self):
        self.ensure_one()
        require_admin(self)
        _management(self.env)
        if self.sid or self.twilio_queue_lookup:
            raise UserError('Link or inspect this queue before creating another one.')
        account = account_sid(self.env)
        client = self.env['connect.settings'].get_client()
        # Twilio has no name filter for ListQueue. An incomplete list cannot
        # establish that no remote queue already serves this routing name.
        rows = request('queue discovery', client.queues.list, limit=1001, page_size=100)
        if len(rows) > 1000 or any(_check_queue(r, account).friendly_name == self.name for r in rows):
            raise UserError('Cannot confirm a new name. Link the existing queue by SID instead.')
        options = {'friendly_name': self.name}
        if self.twilio_queue_capacity:
            options['max_size'] = self.twilio_queue_capacity
        row = _check_queue(request('queue creation', client.queues.create, **options), account)
        if row.friendly_name != self.name:
            raise UserError('Twilio did not confirm the requested name. Check the queue list.')
        self._snapshot_queue(row, twilio_queue_capacity=0)
        return reload_form()

    def _check_empty(self, row=None):
        if (row and row.current_size != 0) or compat.search_count(self.env['connect.twilio.queue.entry'].sudo(), [
                ('queue_id', '=', self.id), ('completed_at', '=', False)], limit=1):
            raise UserError('Wait until the queue is empty and all local visits have ended.')

    def action_twilio_update_queue(self):
        resource, row = self._fetch_queue(manage=True)
        name = (self.twilio_queue_rename or '').strip() or self.name
        options = {}
        if name != self.name:
            self._check_empty(row)
            if compat.search_count(self, [('name', '=', name)], limit=1):
                raise ValidationError('Another Odoo queue already uses that name.')
            options['friendly_name'] = name
        capacity = self.twilio_queue_capacity or row.max_size
        if capacity < row.current_size:
            raise UserError('Capacity cannot be lower than the number of waiting callers.')
        if capacity != row.max_size:
            options['max_size'] = capacity
        if options:
            row = _check_queue(request('queue change', resource.update, **options), row.account_sid, self.sid)
            if row.friendly_name != name or row.max_size != capacity:
                raise UserError('Twilio did not confirm these changes. Refresh the queue before retrying.')
        self._snapshot_queue(row, name=name, twilio_queue_rename=False, twilio_queue_capacity=0)
        return reload_form()

    def _detach_queue(self):
        super().write(dict.fromkeys(self._queue_readonly | {
            'twilio_queue_rename', 'twilio_queue_lookup', 'twilio_queue_capacity'}, False))
        return reload_form()

    def action_twilio_detach_queue(self):
        self.ensure_one()
        require_admin(self)
        self._check_empty()
        return self._detach_queue()

    def action_twilio_delete_queue(self):
        resource, row = self._fetch_queue(manage=True)
        self._check_empty(row)
        if self.exten or compat.search_count(self.env['connect.twilio.number'].sudo().with_context(active_test=False), [
                ('queue', '=', self.id)], limit=1):
            raise UserError('Remove the number and extension routes before deleting a Twilio queue.')
        if not request('queue removal', resource.delete):
            raise UserError('Twilio did not confirm the deletion.')
        return self._detach_queue()

    def action_twilio_members(self):
        resource, row = self._fetch_queue()
        rows = request('member list', resource.members.list, limit=201, page_size=50)
        lines = []
        for member in rows[:200]:
            _check_member(member, self.sid)
            lines.append('#%s   %s   %s s' % (member.position, member.call_sid, member.wait_time))
        if len(rows) > 200:
            lines.append('Showing the first 200 members.')
        self._snapshot_queue(row)
        super().write({'twilio_queue_members': '\n'.join(lines) or 'No callers waiting.'})
        return reload_form()


class QueueEntry(models.Model):
    _inherit = 'connect.twilio.queue.entry'

    twilio_can_redirect = fields.Boolean(compute='_compute_can_redirect', groups=ADMIN)

    @api.depends('queue_id.exit_app', 'queue_id.twilio_manage_queue', 'reserved_sid', 'exit_reason',
                 'completed_at', 'connected_at')
    def _compute_can_redirect(self):
        for entry in self:
            entry.twilio_can_redirect = bool(entry.queue_id.twilio_manage_queue and entry.queue_id.exit_app
                and not (entry.reserved_sid or entry.exit_reason or entry.completed_at or entry.connected_at))

    def _active_member(self, *, manage=False):
        self.ensure_one()
        require_admin(self)
        if (self.completed_at or self.connected_at or self.exit_reason or not valid_sid(self.caller_sid, 'CA')):
            raise UserError('Choose a caller who is still waiting.')
        resource, row = self.queue_id._fetch_queue(manage=manage)
        member = resource.members(self.caller_sid)
        state = _check_member(request('member lookup', member.fetch), row.sid, self.caller_sid)
        self.write({'position': state.position, 'wait_seconds': max(state.wait_time, self.wait_seconds)})
        return member

    def action_twilio_check_member(self):
        self._active_member()
        return reload_form()

    def action_twilio_redirect_member(self):
        self._active_member(manage=True)
        verified_callbacks(self.env)
        if self.reserved_sid or not self.queue_id.exit_app or self.queue_id.exit_app.twilio_linked:
            raise UserError('Choose a local exit application and a caller with no reserved answer.')
        url = callback_url(self.env, 'queue/%s/redirect/%s' % (self.queue_id.id, self.id))
        self.write({'exit_reason': 'admin', 'exit_requested_at': fields.Datetime.now()})
        self._schedule_reconciliation()
        self._after_commit(QueueEntry._dequeue, url)
        return reload_form()

    def _dequeue(self, url):
        queue = self.queue_id
        if (self.completed_at or self.connected_at or self.exit_reason != 'admin'
                or not queue._queue_matches({})):
            return
        try:
            resource, row = queue._fetch_queue(manage=True)
            result = request('member redirect', resource.members(self.caller_sid).update, url=url, method='POST')
            _check_member(result, row.sid, self.caller_sid)
        except UserError:
            # The next signed wait response also returns Leave. Never retry
            # the POST or redirect whatever caller happens to be first now.
            self.dispatch_error = 'Redirect unconfirmed. Waiting for the next queue callback.'

    def _redirect(self, data):
        if (self.exit_reason != 'admin' or self.caller_sid != data['CallSid'] or self.connected_at
                or (self.completed_at and self.result != 'redirected')):
            return HANGUP
        app = self.queue_id.exit_app
        return app.render(data) if app else HANGUP
