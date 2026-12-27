"""Published queue membership, AMI pause reconciliation and personal tasks."""
from odoo.addons.connect.compat import check_access
from datetime import datetime, timedelta, timezone
import re

from odoo import api, fields, models, release
from odoo.exceptions import AccessError, ValidationError
from odoo.addons.connect.models.call import CALL_END_STATUSES
from odoo.addons.connect.compat import invalidate_read_access

from .pbx import ADMIN, VERSION

if release.version_info[0] >= 19:
    from odoo.models import Constraint


AGENT = 'connect.asterisk.queue.agent'
CALLBACK = 'connect.asterisk.callback'


def _count(value):
    return value if type(value) is int and 0 <= value <= 2147483647 else 0


def _check_owner(record):
    record.ensure_one()
    check_access(record, 'read')
    if not record.env.su and not record.env.user.has_group(ADMIN) and record.owner_id != record.env.user:
        raise AccessError('You can only manage your own queue records.')


class Revision(models.Model):
    _inherit = VERSION

    queue_plan = fields.Json(groups=ADMIN, readonly=True, copy=False)

    @api.model
    def _queue_plan(self, spec):
        users = {d['number']: {'owner': d.get('owner'), 'devices': [p['login'] for p in d['peers']]}
                 for d in spec.get('destinations', []) if d['kind'] == 'user'}
        return {q['number']: dict(members={m: users[m] for m in q['members'] if m in users},
                                  callback=q.get('callback'), wrap=q.get('wrap', 0))
                for q in spec.get('destinations', []) if q['kind'] == 'queue'}


class Settings(models.Model):
    _inherit = 'connect.settings'

    asterisk_queue_metrics = fields.Json(groups=ADMIN, readonly=True, copy=False)


class QueueAgent(models.Model):
    _name = AGENT
    _description = 'Asterisk Queue Availability'
    _order = 'queue, member'
    _rec_name = 'member'

    active = fields.Boolean(default=True)
    queue = fields.Char(required=True, readonly=True, index=True)
    member = fields.Char(required=True, readonly=True)
    owner_id = fields.Many2one('res.users', required=True, readonly=True, ondelete='cascade', index=True)
    desired = fields.Selection([('ready', 'Available'), ('break', 'On break'), ('offline', 'Signed out')],
                               default='ready', required=True, readonly=True, string='Requested status')
    observed = fields.Selection([
        ('ready', 'Available'), ('paused', 'Paused'), ('talking', 'On a call'), ('ringing', 'Ringing'),
        ('unavailable', 'Unavailable'), ('wrap', 'Wrap-up'), ('pending', 'Updating')],
        readonly=True, string='Phone status', default='pending')
    handled = fields.Integer(readonly=True, groups=ADMIN, string='Calls taken')
    last_call = fields.Datetime(readonly=True, groups=ADMIN)
    last_seen = fields.Datetime(readonly=True)

    if release.version_info[0] >= 19:
        _member_owner = Constraint('UNIQUE(queue, member, owner_id)', 'Duplicate queue assignment.')
    else:
        _sql_constraints = [('member_owner', 'UNIQUE(queue, member, owner_id)', 'Duplicate queue assignment.')]

    def write(self, vals):
        result = super().write(vals)
        if {'owner_id', 'active'} & vals.keys():
            invalidate_read_access(self.env, self._name)
        return result

    def _change(self, desired):
        _check_owner(self)
        if not self.active:
            raise ValidationError('This assignment has expired.')
        self.sudo().write({'desired': desired, 'observed': 'pending'})
        self.env['connect.settings']._asterisk_agent_sync()
        return {'type': 'ir.actions.client', 'tag': 'connect_asterisk.soft_reload'}

    def action_ready(self):
        return self._change('ready')

    def action_break(self):
        return self._change('break')

    def action_offline(self):
        return self._change('offline')

    @api.model
    def _observations(self, data, devices, wrap, now, desired):
        rows = [data[device] for device in devices if isinstance(data.get(device), dict)]
        last = max((_count(r.get('last')) for r in rows), default=0)
        when = datetime.fromtimestamp(last, timezone.utc).replace(tzinfo=None) if last else False
        states = {_count(r.get('status')) for r in rows}
        if len(rows) != len(devices) or not rows:
            status = 'unavailable'
        elif any(r.get('busy') is True for r in rows) or states.intersection((2, 3, 7, 8)):
            status = 'talking'
        elif any(r.get('paused') is not (desired != 'ready') for r in rows):
            status = 'pending'
        elif desired != 'ready':
            status = 'paused'
        elif 6 in states:
            status = 'ringing'
        elif 1 not in states:
            status = 'unavailable'
        elif when and now < when + timedelta(seconds=wrap):
            status = 'wrap'
        else:
            status = 'ready'
        return dict(active=True, observed=status, handled=min(2147483647, sum(_count(r.get('calls')) for r in rows)),
                    last_call=when, last_seen=now)

    @api.model
    def _report(self, settings, revision, report):
        if not isinstance(report, dict) or not revision:
            return {}
        version = self.env[VERSION].browse(revision).exists()
        if not version:
            return {}
        plan = version.queue_plan or {}
        records = self.with_context(active_test=False).search([])
        indexed = {(r.queue, r.member, r.owner_id.id): r for r in records}
        desired, totals = {}, {}
        now = fields.Datetime.now()
        for number, item in plan.items():
            queue = report.get(number, {})
            if not isinstance(queue, dict) or not isinstance(queue.get('members', {}), dict):
                continue
            totals[number] = {k: _count(queue.get(k)) for k in ('waiting', 'hold', 'talk', 'completed', 'abandoned')}
            for member, binding in item['members'].items():
                owner = binding.get('owner')
                if not owner or not self.env['res.users'].browse(owner).exists():
                    continue
                rec = indexed.pop((number, member, owner), None)
                if not rec:
                    rec = self.create(dict(queue=number, member=member, owner_id=owner))
                devices = binding['devices']
                rec.write(self._observations(queue.get('members', {}), devices, item['wrap'], now, rec.desired))
                desired.setdefault(number, {}).update({login: rec.desired for login in devices})
        expired = self.browse([rec.id for rec in indexed.values() if rec.active])
        if expired:
            expired.write(dict(active=False, desired='ready', observed='unavailable'))
        settings.asterisk_queue_metrics = totals
        return desired


class Callback(models.Model):
    _name = CALLBACK
    _description = 'Asterisk Queue Callback'
    _order = 'last_request desc, id desc'
    _rec_name = 'number'

    queue = fields.Char(required=True, readonly=True, index=True)
    number = fields.Char(required=True, readonly=True)
    owner_id = fields.Many2one('res.users', required=True, index=True, ondelete='restrict', string='Assigned to')
    call_id = fields.Many2one('connect.call', readonly=True, ondelete='set null', groups=ADMIN)
    last_request = fields.Datetime(readonly=True, required=True, default=fields.Datetime.now)
    requests = fields.Integer(default=1, readonly=True)
    attempts = fields.Integer(default=0, readonly=True)
    last_dial = fields.Datetime(readonly=True)
    resolved_at = fields.Datetime(readonly=True)
    state = fields.Selection([('open', 'Pending'), ('done', 'Completed'), ('returned', 'Caller reached us'),
                              ('canceled', 'Canceled')], default='open', readonly=True, required=True)
    pending_key = fields.Char(compute='_pending_key', store=True, groups=ADMIN)

    if release.version_info[0] >= 19:
        _single_request = Constraint('UNIQUE(pending_key)', 'A callback is already pending for this number.')
    else:
        _sql_constraints = [('single_request', 'UNIQUE(pending_key)', 'A callback is already pending for this number.')]

    def write(self, vals):
        result = super().write(vals)
        if 'owner_id' in vals:
            invalidate_read_access(self.env, self._name)
        return result

    @api.depends('queue', 'number', 'state')
    def _pending_key(self):
        for rec in self:
            rec.pending_key = f"{rec.queue}/{(rec.number or '').lstrip('+')}" if rec.state == 'open' else False

    @api.model
    def _finish(self, channel, at=None):
        if (channel.parent_channel or channel.status not in CALL_END_STATUSES
                or not (channel.asterisk_channel or '').startswith('PJSIP/provider-')
                or not re.fullmatch(r'\+?[0-9]{7,15}', channel.caller or '')):
            return
        queue = channel.asterisk_queue_number
        revision = channel.asterisk_queue_revision
        plan = (revision.queue_plan or {}).get(queue, {})
        key = queue + '/' + channel.caller.lstrip('+')
        task = self.search([('pending_key', '=', key)], limit=1)
        if channel.status == 'completed':
            if task:
                task._resolve('returned')
            return
        owner = plan.get('members', {}).get(plan.get('callback'), {}).get('owner')
        if not owner or not self.env['res.users'].browse(owner).exists():
            return
        values = dict(call_id=channel.call.id, last_request=at or fields.Datetime.now())
        if task:
            if task.call_id != channel.call:
                task.write(dict(values, requests=task.requests + 1))
            return
        with self.env.cr.savepoint():
            self.create(dict(values, owner_id=owner, number=channel.caller, queue=queue)).flush_recordset()

    def _resolve(self, state):
        _check_owner(self)
        if self.state != 'open':
            raise ValidationError('This request has already been resolved.')
        self.sudo().write({'state': state, 'resolved_at': fields.Datetime.now()})
        return {'type': 'ir.actions.client', 'tag': 'connect_asterisk.soft_reload'}

    def action_done(self):
        return self._resolve('done')

    def action_cancel(self):
        return self._resolve('canceled')

    def action_call(self):
        _check_owner(self)
        settings = self.env['connect.settings']
        if (not settings.sudo().get_param('asterisk_managed')
                or settings._get_originate_provider() != 'asterisk'):
            raise ValidationError('Select Asterisk as your click-to-call provider.')
        if self.state != 'open' or not re.fullmatch(r'\+?[0-9]{7,15}', self.number):
            raise ValidationError('Select a pending request with a valid phone number.')
        now = fields.Datetime.now()
        if self.last_dial and self.last_dial + timedelta(seconds=60) > now:
            raise ValidationError('Wait one minute before retrying this callback.')
        # Acquire the row before issuing any external side effect.
        self.sudo().write({'last_dial': now, 'attempts': self.attempts + 1})
        self.flush_recordset(['attempts', 'last_dial'])
        settings.originate_call(self.number)
        return {'type': 'ir.actions.client', 'tag': 'connect_asterisk.soft_reload'}
