"""Project the active session into the participating agent's call form."""

from odoo.addons.connect.compat import check_access, has_access
from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError

from .live_events import TRACK_LABELS
from .live_profile import KINDS, PROFILE, SESSION
from .live_session import STATES
from .twilio_api import callback_url, region, revision, valid_sid, verified_callbacks

USER = 'connect.group_user'
DENIED = 'Live processing is only available to an authorized participant in the current call.'


class Call(models.Model):
    _inherit = 'connect.call'

    twilio_live_tools = fields.Boolean('Live voice', compute='_compute_live_tools', groups=USER)

    def _live_participant(self):
        self.ensure_one()
        check_access(self, 'read')
        if (not self.env.user.has_group(USER) or self.company_id != self.env.company
                or region(self.env) != 'us1'):
            raise AccessError(DENIED)
        root = self._twilio_action_root()
        if (root.twilio_room_id or self._twilio_control_for(root) != 'hangup'
                or not valid_sid(root.twilio_account_sid, 'AC')):
            raise AccessError(DENIED)
        if root.caller_user.id == self.env.uid and root.status == 'in-progress':
            return root, root
        mine = self._twilio_connected_children(root).filtered(lambda ch: ch.called_user.id == self.env.uid)
        if len(mine) != 1 or not valid_sid(mine.sid, 'CA'):
            raise AccessError(DENIED)
        return root, mine

    def _live_verify_remote(self, client, root, agent):
        current = root._twilio_fetch(client, root.sid)
        if current.status != 'in-progress' or current.parent_call_sid:
            raise AccessError(DENIED)
        if root != agent:
            peer = root._twilio_fetch(client, agent.sid)
            queue = agent.twilio_queue_entry_id
            linked = (queue.connected_at and queue.reserved_sid == agent.sid and queue.caller_sid == root.sid
                      if queue else peer.parent_call_sid == root.sid)
            if not linked or peer.status != 'in-progress':
                raise AccessError(DENIED)

    def _live_permitted(self, root):
        return bool(self.env['connect.settings'].sudo().get_param('twilio_live_enabled')
                    and not self.sudo().twilio_paused_sid)

    def _live_plan(self):
        root, agent = self._live_participant()
        if not self._live_permitted(root):
            raise AccessError(DENIED)
        profile = self.env[PROFILE].sudo().with_context({}).search([
            ('company_id', '=', self.company_id.id), ('account_sid', '=', root.twilio_account_sid),
            ('enabled', '=', True), ('operator_ids', 'in', [self.env.uid])], limit=1)
        if not profile:
            raise AccessError(DENIED)
        verified_callbacks(self.env)
        approval = revision(root.twilio_account_sid, root.sid, agent.sid, self.id, self.env.uid,
                            profile.id, profile.kind, profile.approval, profile.write_date,
                            profile._options(), callback_url(self.env, 'live', edge=False))
        return root, agent, profile, approval

    def _live_session(self, root):
        return self.env[SESSION].sudo().with_context({}).search([
            ('account_sid', '=', root.twilio_account_sid), ('call_sid', '=', root.sid),
            ('channel_id', '=', root.id), ('call_id', '=', self.id), ('company_id', '=', self.company_id.id)],
            order='id desc', limit=1)

    @api.depends_context('uid', 'company')
    @api.depends('channels.status', 'channels.caller_user', 'channels.called_user', 'company_id')
    def _compute_live_tools(self):
        for call in self:
            call.twilio_live_tools = False
            if call.id and isinstance(call.id, int) and has_access(call, 'read'):
                call.twilio_live_tools = bool(call.twilio_live_snapshot(include_text=False))

    def twilio_live_snapshot(self, include_text=True):
        """Keep phrases out of the regular form data and check participation on each poll."""
        self.ensure_one()
        check_access(self, 'read')
        try:
            root, agent = self._live_participant()
        except UserError:
            return {}
        session = self._live_session(root)
        mine = bool(session and session.operator_id.id == self.env.uid and session.agent_id == agent)
        if session.reservation and not mine:
            return {}
        info = {}
        if mine:
            info.update(kind=session.kind, label=dict(KINDS)[session.kind], state=dict(STATES)[session.state])
            if session.reservation:
                info['stop'] = revision(session.id, session.name, self.env.uid)
        try:
            _, _, profile, approval = self._live_plan()
        except UserError:
            return info
        if session.reservation:
            if (include_text and session.kind == 'caption' and session.state == 'active'
                    and session.approval_key == approval):
                info['lines'] = [
                    {'track': TRACK_LABELS[row['track']], 'text': row['phrase'],
                     'final': row['final'], 'seq': row['seq']}
                    for row in session._recent(fields.Datetime.now())]
        else:
            info.update(start=approval, kind=profile.kind, label=dict(KINDS)[profile.kind])
        return info

    def action_twilio_start_live(self, approval):
        root, agent, profile, expected = self._live_plan()
        if not approval or expected != approval:
            raise UserError('The live profile or call changed. Refresh and review it again.')
        self.env.cr.execute('SELECT id FROM connect_channel WHERE id = %s FOR UPDATE', (root.id,))
        if self._live_session(root).reservation:
            raise UserError('This call already has an active session.')
        self.env[SESSION]._reserve(self, root, agent, profile, approval)
        return True

    def action_twilio_stop_live(self, approval):
        root, agent = self._live_participant()
        session = self._live_session(root)
        if (not session.reservation or session.operator_id.id != self.env.uid or session.agent_id != agent
                or revision(session.id, session.name, self.env.uid) != approval):
            raise AccessError(DENIED)
        session._stop()
        return True
