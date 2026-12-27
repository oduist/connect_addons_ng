"""Supervisor console, permission checks and a read-only history of requests."""
from odoo.addons.connect import compat
from datetime import timedelta
import logging
import re
import uuid

from odoo import api, fields, models, release
from odoo.exceptions import ValidationError

from .channel import _event_time
from .pbx import ADMIN, EXT, LOGIN, VERSION, require_admin

if release.version_info[0] >= 19:
    from odoo.models import Constraint


_logger = logging.getLogger(__name__)
AUDIT = 'connect.asterisk.supervision'
PHONE = re.compile(r'PJSIP/(' + LOGIN + r')-[0-9a-fA-F]{8,}')
LIVE = ('ringing', 'in-progress', 'initiated', 'queued')
OPEN = ('requested', 'ringing', 'active')


class Revision(models.Model):
    _inherit = VERSION

    phone_plan = compat.Json(groups=ADMIN, readonly=True, copy=False)

    @api.model
    def _phone_plan(self, spec):
        return {p['login']: {key: d.get(key) for key in ('number', 'owner', 'supervisor', 'coachable')}
                for d in spec.get('destinations', []) if d['kind'] == 'user' for p in d['peers']}


class Supervision(models.Model):
    _name = AUDIT
    _description = 'PBX Supervision History'
    _order = 'id desc'
    _rec_name = 'ref'

    ref = fields.Char(required=True, index=True, readonly=True)
    requested_by = fields.Many2one('res.users', required=True, readonly=True, ondelete='restrict',
                                   string='Supervisor')
    target_user_id = fields.Many2one('res.users', required=True, readonly=True, ondelete='restrict',
                                     string='Employee')
    channel_id = fields.Many2one('connect.channel', readonly=True, ondelete='set null')
    call_id = fields.Many2one('connect.call', readonly=True, ondelete='set null')
    reason = fields.Char(required=True, readonly=True)
    mode = fields.Selection([('listen', 'Listen'), ('whisper', 'Whisper')], required=True, readonly=True)
    state = fields.Selection([('requested', 'Requested'), ('ringing', 'Ringing'), ('active', 'Connected'),
                              ('ended', 'Ended'), ('failed', 'Not connected'), ('unknown', 'Unconfirmed')],
                             required=True, default='requested', readonly=True)
    started = fields.Datetime(readonly=True)
    ended = fields.Datetime(readonly=True)
    pending = fields.Many2one('res.users', compute='_pending', store=True, ondelete='set null')

    if release.version_info[0] >= 19:
        _one_session = Constraint('UNIQUE(pending)', 'You already have a supervision session.')
    else:
        _sql_constraints = [('one_session', 'UNIQUE(pending)', 'You already have a supervision session.')]

    @api.depends('state', 'requested_by')
    def _pending(self):
        for rec in self:
            rec.pending = rec.requested_by if rec.state in OPEN else False

    @api.model
    def _policy(self):
        require_admin(self.env)
        s = self.env['connect.settings'].search([], limit=1)
        if not s.asterisk_enabled or not s.asterisk_managed:
            raise ValidationError('Enable Oduist PBX to use supervision.')
        fresh = bool(s.asterisk_health_seen and
                     s.asterisk_health_seen >= fields.Datetime.now() - timedelta(seconds=90))
        rev = self.env[VERSION].browse(s.asterisk_pbx_applied).exists()
        plan = rev.phone_plan or {}
        # A draft can revoke access immediately. It can never grant it.
        roles = self.env[EXT].search([('kind', '=', 'user'), '|',
                                      ('supervisor', '=', True), ('coachable', '=', True)])
        by_number = {ext.number: ext for ext in roles}
        current = {ep.asterisk_sip_user: ep.connect_user_id.user.id
                   for ep in self.env['connect.asterisk.endpoint'].search([('asterisk_sip_user', 'in', list(plan))])}
        source, targets = False, {}
        for login, binding in sorted(plan.items()):
            ext = by_number.get(binding.get('number'))
            owner = binding.get('owner')
            if not (ext and owner and owner == current.get(login) == ext.user_id.user.id):
                continue
            if owner == self.env.uid and binding.get('supervisor') and ext.supervisor:
                source = source or login
            if owner != self.env.uid and binding.get('coachable') and ext.coachable:
                targets[login] = owner
        return s, fresh, source, targets

    @api.model
    def _eligible(self, root, targets):
        if (root.status != 'in-progress' or not root.asterisk_monitor_ok or root.asterisk_review_at
                or root.asterisk_transferred_at or not root.call):
            return False
        active = root.call.channels.filtered(lambda c: c.status == 'in-progress')
        if len(active) != 2 or root not in active:
            return False
        carriers = active.filtered(lambda c: (c.asterisk_channel or '').startswith('PJSIP/provider-'))
        if len(carriers) != 1:
            return False
        target = active - carriers
        match = PHONE.fullmatch(target.asterisk_channel or '')
        if match and match[1] in targets:
            return target, targets[match[1]]
        return False

    @api.model
    def action_supervise(self, channel_id, mode, reason):
        s, fresh, source, targets = self._policy()
        if not fresh or not source or not targets:
            raise ValidationError('Check the current PBX report and your published supervisor phone.')
        if (type(channel_id) is not int or mode not in ('listen', 'whisper')
                or not isinstance(reason, str) or not 1 <= len(reason.strip()) <= 250):
            raise ValidationError('Choose a session type and enter a reason (1–250 characters).')
        target = self.env['connect.channel'].search([('id', '=', channel_id)], limit=1)
        match = target and self._eligible(target.parent_channel or target, targets)
        if not match or match[0] != target:
            raise ValidationError('The call is no longer eligible for supervision.')
        if self.search_count([('pending', '=', self.env.uid)]):
            raise ValidationError('End your existing supervision session before starting another.')
        ref = uuid.uuid4().hex
        rec = self.sudo().create(dict(requested_by=self.env.uid, target_user_id=match[1],
                                       ref=ref, channel_id=target.id, call_id=target.call.id,
                                       mode=mode, reason=reason.strip()))
        payload = dict(ref=ref, revision=s.asterisk_pbx_applied, actor=self.env.uid,
                       phone=source, target=target.sid, mode=mode)
        registry, uid, row = self.env.registry, self.env.uid, rec.id

        def _dispatch():
            # The audit request must be committed even if the PBX refuses the session.
            try:
                with registry.cursor() as cr:
                    result = api.Environment(cr, uid, {})['connect.settings']._asterisk_agent_request(
                        '/api/supervision', payload, timeout=8, raise_exc=False)
                if isinstance(result, dict) and result.get('ok') is True:
                    return
                # Events can advance the session during the request. Read a fresh snapshot.
                with registry.cursor() as cr:
                    entry = api.Environment(cr, uid, {})[AUDIT].sudo().browse(row).exists()
                    if entry and entry.state == 'requested':
                        entry.write(dict(state='unknown'))
                        cr.commit()
            except Exception:
                _logger.exception('Could not dispatch supervision request %s', row)

        self.env.cr.postcommit.add(_dispatch)
        return rec.id

    @api.model
    def _observe(self, event):
        ref, state = event.get('Ref'), event.get('State')
        if (not isinstance(ref, str) or not re.fullmatch(r'[0-9a-f]{32}', ref)
                or state not in ('ringing', 'active', 'ended', 'failed')):
            return
        rec = self.search([('ref', '=', ref)], limit=1)
        if not rec or rec.state in ('ended', 'failed') or rec.state == state:
            return
        at = _event_time(event)
        if state == 'ringing' and rec.state == 'requested':
            rec.state = 'ringing'
        if state == 'active' and not rec.started:
            rec.write(dict(state='active' if rec.state != 'unknown' else 'unknown', started=at))
        if state in ('ended', 'failed'):
            rec.write(dict(state='ended' if rec.started else 'failed', ended=at))

    @api.model
    def _expire(self):
        now = fields.Datetime.now()
        self.search(['|', '&', ('state', 'in', ('requested', 'ringing')),
                     ('create_date', '<', now - timedelta(minutes=2)),
                     '&', ('state', '=', 'active'), ('started', '<', now - timedelta(minutes=62))
                     ]).write({'state': 'unknown'})

    @api.model
    def dashboard(self, days=7, queue=False):
        s, fresh, source, targets = self._policy()
        metrics = s.asterisk_queue_metrics or {}
        if type(days) is not int or days not in (1, 7, 30) or (queue and (
                not isinstance(queue, str) or queue not in metrics)):
            raise ValidationError('Select an active queue and a reporting period.')
        now = fields.Datetime.now()
        pending = self.search([('pending', '=', self.env.uid)], limit=1)
        channels = self.env['connect.channel']
        base = [('parent_channel', '=', False), ('parent_sid', '=', False), ('asterisk_channel', '!=', False)]
        if queue:
            base.append(('asterisk_queue_number', '=', queue))
        calls = []
        for root in channels.search(base + [('status', 'in', LIVE)], order='id asc'):
            match = fresh and source and not pending and self._eligible(root, targets)
            children = root.call.channels.filtered(lambda c: c.parent_channel == root and c.status == 'in-progress')
            state = ('Survey' if root.asterisk_review_at else 'Connected' if children else
                     'Waiting' if root.asterisk_queue_number else 'Routing' if root.asterisk_route else 'Ringing')
            calls.append(dict(id=root.id, call=root.call.id, caller=root.caller, called=root.called,
                              queue=root.asterisk_queue_number, state=state,
                              seconds=max(0, int((now - (root.call.started_at or root.create_date)).total_seconds())),
                              operator=children[:1].called_user.name or root.caller_user.name,
                              target=match[0].id if match else False))
        agents = self.env['connect.asterisk.queue.agent'].search([('queue', '=', queue)] if queue else [])
        labels = dict(agents._fields['observed'].selection)
        roster = [dict(id=a.id, queue=a.queue, number=a.member, name=a.owner_id.name,
                       status=labels.get(a.observed), code=a.observed, taken=a.handled) for a in agents]
        queues = [dict(number=n, **metrics[n]) for n in sorted(metrics) if not queue or queue == n]
        period = base + [('call.started_at', '>=', now - timedelta(days=days))]
        answered = compat.read_group(channels, period + [('status', '=', 'completed'), ('asterisk_operator', '!=', False)],
                                        ['asterisk_operator'], ['__count', 'duration:sum'])
        stats = [dict(uid=employee.id, name=employee.name, calls=count, seconds=duration or 0)
                 for employee, count, duration in answered]
        scores = dict(compat.read_group(channels, period + [('asterisk_rating', '>', 0)],
                                            ['asterisk_rating'], ['__count']))
        total = sum(scores.values())
        return dict(fresh=fresh, source=source, pending=pending.state, calls=calls, roster=roster,
                    queues=queues, choices=sorted(metrics), stats=stats, total=total,
                    ratings=[dict(score=i, count=scores.get(i, 0)) for i in range(5, 0, -1)],
                    average=round(sum(n * count for n, count in scores.items()) / total, 2) if total else False)
