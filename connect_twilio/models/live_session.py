"""A reserved operation survives request retries and ambiguous network failures."""

from odoo.addons.connect import compat
from datetime import timedelta
import logging
from uuid import uuid4

from odoo import api, fields, models, release, SUPERUSER_ID
from odoo.exceptions import AccessError, UserError
from odoo.addons.connect.models.channel import CALL_END_STATUSES

from . import live_events as events
from .live_profile import KINDS, SESSION, TRACKS
from .twilio_api import account_sid, callback_url, region, rejection, reload_form, request, require_admin, valid_sid

_logger = logging.getLogger(__name__)
STATES = [('queued', 'Queued'), ('starting', 'Starting'), ('active', 'Active'),
          ('unknown', 'Check Twilio'), ('stopped', 'Stopped'), ('failed', 'Failed'), ('ended', 'Call ended')]
UNIQUE = 'UNIQUE(account_sid, reservation)'
DUPLICATE = 'Live processing is already reserved for this call.'
UNIQUE_SID = 'UNIQUE(account_sid, sid)'


def resource(client, session):
    call = client.calls(session.call_sid)
    if session.kind == 'caption':
        return call.transcriptions
    if session.kind == 'stream':
        return call.streams
    return call.siprec


def receipt(session, reply, status):
    if (reply.account_sid != session.account_sid or reply.call_sid != session.call_sid
            or not valid_sid(reply.sid, events.RESOURCE[session.kind][1])
            or session.sid and session.sid != reply.sid or reply.name and reply.name != session.name
            or reply.status != status):
        raise UserError('Twilio did not confirm the requested live session.')
    return reply.sid


class VoiceSession(models.Model):
    _name = SESSION
    _description = 'Twilio live voice session'
    _order = 'id desc'

    name = fields.Char('Resource name', readonly=True, required=True, copy=False)
    profile_id = fields.Many2one('connect.twilio.voice.profile', ondelete='set null', readonly=True)
    company_id = fields.Many2one('res.company', readonly=True, required=True, ondelete='restrict')
    operator_id = fields.Many2one('res.users', readonly=True, ondelete='set null')
    call_id = fields.Many2one('connect.call', readonly=True, ondelete='set null', index=True)
    channel_id = fields.Many2one('connect.channel', readonly=True, ondelete='set null', index=True)
    agent_id = fields.Many2one('connect.channel', readonly=True, ondelete='set null')
    account_sid = fields.Char('Account SID', readonly=True, required=True)
    call_sid = fields.Char('Call SID', readonly=True, required=True)
    sid = fields.Char('Resource SID', readonly=True, index=True, copy=False)
    reservation = fields.Char(readonly=True, index=True, copy=False)
    approval_key = fields.Char(readonly=True, copy=False)
    kind = fields.Selection(KINDS, readonly=True, required=True)
    track = fields.Selection(TRACKS, readonly=True, required=True)
    interim = fields.Boolean(readonly=True)
    state = fields.Selection(STATES, required=True, default='queued', readonly=True, index=True)
    last_event = fields.Datetime(readonly=True)
    ended_at = fields.Datetime(readonly=True)
    lines = compat.Json(readonly=True, copy=False, prefetch=False)
    floor = fields.Integer(default=-1, readonly=True)
    last_sequence = fields.Integer(default=-1, readonly=True)
    caption_at = fields.Datetime(readonly=True, index=True)

    if release.version_info[0] >= 19:
        _active_leg = models.Constraint(UNIQUE, DUPLICATE)
        _sid_key = models.Constraint(UNIQUE_SID, DUPLICATE)
    else:
        _sql_constraints = [('active_leg', UNIQUE, DUPLICATE), ('sid_key', UNIQUE_SID, DUPLICATE)]

    def _export_rows(self, fields, *, _is_toplevel_call=True):
        # Odoo 15 lacks the exportable flag. Guard direct and nested exports.
        if any(path and path[0] == 'lines' for path in fields):
            raise AccessError('Live captions cannot be exported.')
        return super()._export_rows(fields, _is_toplevel_call=_is_toplevel_call)

    @api.model_create_multi
    def create(self, vals_list):
        raise AccessError('Start a live session from the active call.')

    def write(self, vals):
        raise AccessError('Use the live session controls.')

    @api.ondelete(at_uninstall=False)
    def _no_active_delete(self):
        if any(self.mapped('reservation')):
            raise UserError('Stop the live session before deleting its history.')

    def _save(self, vals):
        return super().write(vals)

    @api.model
    def _reserve(self, call, root, agent, profile, approval):
        model = self.sudo().with_context({})
        # PostgreSQL checks the active reservation on INSERT. Flush a previous
        # stop first when the same transaction starts the call again.
        model.flush(['reservation', 'sid'])
        session = super(VoiceSession, model).create(dict(
            name='odoo-' + uuid4().hex, account_sid=root.twilio_account_sid,
            profile_id=profile.id, kind=profile.kind, track=profile.track, interim=profile.partial,
            company_id=profile.company_id.id, operator_id=call.env.uid, call_id=call.id,
            call_sid=root.sid, channel_id=root.id, agent_id=agent.id,
            reservation=root.sid, approval_key=approval))
        session._schedule()
        return session

    def _schedule(self):
        registry, key = self.env.registry, self.id
        self.env.cr.postcommit.add(lambda: dispatch(registry, key))

    def _lock(self):
        self.ensure_one()
        self.flush()
        self.env.cr.execute('SELECT id FROM connect_twilio_voice_session WHERE id = %s FOR UPDATE', (self.id,))
        if not self.env.cr.fetchone():
            raise AccessError(events.DENIED)
        compat.invalidate_recordset(self)

    def _claim(self):
        self._lock()
        if self.state != 'queued' or not self.reservation:
            return False
        self._save({'state': 'starting'})
        return True

    def _owner_call(self):
        if not (self.operator_id and self.operator_id.active and self.call_id
                and self.company_id in self.operator_id.company_ids):
            raise AccessError('The initiating agent is no longer available.')
        return self.call_id.with_user(self.operator_id).with_context({}, allowed_company_ids=[self.company_id.id])

    def _owner_active(self):
        try:
            call = self._owner_call()
            root, agent, profile, approval = call._live_plan()
            return bool(profile == self.profile_id and self.approval_key == approval
                        and root == self.channel_id and agent == self.agent_id and self.call_sid == root.sid
                        and root.twilio_account_sid == self.account_sid and call.company_id == self.company_id)
        except UserError:
            return False

    def _start(self):
        self._lock()
        if self.state != 'starting' or not self.reservation:
            return
        try:
            call = self._owner_call()
            root, agent, profile, approval = call._live_plan()
            if (self.profile_id != profile or approval != self.approval_key
                    or self.channel_id != root or self.agent_id != agent):
                raise UserError('The call or its approval changed.')
            client = self.env['connect.settings'].get_client()
            call._live_verify_remote(client, root, agent)
            values = profile._options()
            url = callback_url(self.env, 'live/%s' % self.id, edge=False)
            values['status_callback_url' if self.kind == 'caption' else 'status_callback'] = url
            values.update(name=self.name, status_callback_method='POST')
        except UserError:
            return self._finish('failed')
        try:
            reply = request('starting live processing', resource(client, self).create, **values)
            sid = receipt(self, reply, 'in-progress')
        except UserError as exc:
            if rejection(exc):
                # Nothing was started. Keep the call free for a corrected attempt.
                _logger.warning('Live voice session %s rejected by Twilio (%s)', self.id, rejection(exc))
                return self._finish('failed')
            self._save({'state': 'unknown'})
            return
        self._save(dict(sid=sid, state='active'))

    def _finish(self, state, sid=None):
        self._save(dict(state=state, ended_at=fields.Datetime.now(), sid=sid or self.sid,
                        reservation=False, lines=False, caption_at=False))

    def _stop(self):
        self._lock()
        if not self.reservation:
            return
        if self.state == 'queued':
            return self._finish('stopped')
        if self.account_sid != account_sid(self.env) or region(self.env) != 'us1':
            raise UserError('Stop the session in the original Twilio account and region.')
        if self.channel_id and self.channel_id.status in CALL_END_STATUSES:
            return self._finish('ended')
        client = self.env['connect.settings'].get_client()
        target = resource(client, self)(self.sid or self.name)
        reply = request('stopping live processing', target.update, status='stopped', allow_missing=True)
        # An unconfirmed or interrupted start may never have reached Twilio. Do not
        # free the call while a slow request could still create the resource.
        if reply is None and self.state in ('starting', 'unknown') and self.create_date > fields.Datetime.now() - events.AGE:
            raise UserError('Twilio does not show this session yet. Try to stop it again in two minutes.')
        self._finish('stopped', receipt(self, reply, 'stopped') if reply is not None else None)

    def _withdraw(self):
        for session in self.filtered('reservation'):
            session._save(dict(lines=False, caption_at=False, floor=session.last_sequence))
            registry, key = self.env.registry, session.id
            self.env.cr.postcommit.add(lambda record=key, reg=registry: dispatch(reg, record, stop=True))

    def action_stop(self):
        require_admin(self)
        self._stop()
        return reload_form()

    def _recent(self, now):
        cutoff = fields.Datetime.to_string(now - events.AGE)
        return [row for row in self.lines or [] if row['at'] > cutoff]

    def _receive(self, form):
        if not self or self.account_sid != account_sid(self.env) or region(self.env) != 'us1':
            raise AccessError(events.DENIED)
        self._lock()
        sid, status = events.event_data(self, form)
        if not self.reservation:
            return
        if self.state == 'queued':
            raise AccessError(events.DENIED)
        if status in ('stopped', 'error'):
            return self._finish('stopped' if status == 'stopped' else 'failed', sid)
        if self.channel_id and self.channel_id.status in CALL_END_STATUSES:
            return self._finish('ended', sid)
        values = {}
        if status == 'content':
            if not self._owner_active():
                self._save({'lines': False, 'caption_at': False, 'floor': self.last_sequence})
                return
            values = events.caption(self, form)
            if not values:
                return
        elif self.sid and self.last_event:
            return
        self._save(dict(values, sid=sid, state='active', last_event=fields.Datetime.now()))

    @api.model
    def _cron_live_sessions(self):
        now = fields.Datetime.now()
        active = self.sudo().search([('reservation', '!=', False)], order='write_date, id')
        for session in active:
            if session.channel_id and session.channel_id.status in CALL_END_STATUSES:
                session._finish('ended')
            elif (session.state == 'queued' and session.create_date < now - timedelta(minutes=2)):
                session._finish('failed')
            elif not session._owner_active() and (session.caption_at or session.write_date < now - events.AGE):
                session._withdraw()
            elif session.caption_at and session.caption_at <= now - events.AGE:
                session._save(dict(lines=False, caption_at=False, floor=session.last_sequence))
            elif session.caption_at:
                lines = session._recent(now)
                if len(lines) < len(session.lines):
                    session._save({'lines': lines})


def dispatch(registry, session_id, *, stop=False):
    """A committed claim prevents duplicate starts across transaction and HTTP retries."""
    try:
        if stop:
            with registry.cursor() as cr:
                api.Environment(cr, SUPERUSER_ID, {})[SESSION].browse(session_id)._stop()
            return
        with registry.cursor() as cr:
            if not api.Environment(cr, SUPERUSER_ID, {})[SESSION].browse(session_id)._claim():
                return
        with registry.cursor() as cr:
            api.Environment(cr, SUPERUSER_ID, {})[SESSION].browse(session_id)._start()
    except Exception as exc:
        _logger.warning('Live voice session %s requires verification (%s)', session_id, type(exc).__name__)

class Channel(models.Model):
    _inherit = 'connect.channel'

    def write(self, vals):
        result = super().write(vals)
        if vals.get('status') in CALL_END_STATUSES:
            sessions = self.env[SESSION].sudo().search([
                ('reservation', '!=', False), '|', ('channel_id', 'in', self.ids), ('agent_id', 'in', self.ids)])
            for session in sessions:
                if session.channel_id.id in self.ids:
                    session._finish('ended')
                else:
                    session._withdraw()
        return result
