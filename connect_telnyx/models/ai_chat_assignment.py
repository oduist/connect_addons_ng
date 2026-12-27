"""Delegate one live Telnyx conversation without granting profile access."""
from odoo.addons.connect import compat
from odoo import api, fields, models, release, tools
from odoo.exceptions import AccessError, UserError, ValidationError

if release.version_info[0] >= 19:
    from odoo.models import Constraint

from .ai_messaging import ADMIN, PROFILE, identifier


ASSIGNMENT = 'connect.telnyx.ai.chat'
USER = 'connect.group_user'
DENIED = 'This chat is no longer assigned to you. Refresh My Chats.'
CHANGED = 'The assignment changed. Refresh the conversation before continuing.'


class ChatProfile(models.Model):
    _inherit = PROFILE

    def _chat_operator_domain(self):
        # Match has_group() even when Connect User is implied by Supervisor.
        field = 'all_group_ids' if release.version_info[0] >= 19 else 'groups_id'
        groups = [self.env.ref(xmlid).id for xmlid in (USER, ADMIN)]
        return [('active', '=', True), ('share', '=', False),
                ('company_ids', 'in', [self.company_id.id]), (field, 'in', groups)]

    def _chat_route_token(self, chat):
        # Keep customer numbers and carrier addresses out of the assignment table.
        return tools.hmac(self.sudo().env, 'connect.telnyx.chat.assignment', (
            self.id, self.company_id.id, self.profile_sid, self.assistant_id.sid,
            chat['id'], chat['channel'], chat['sender'], chat['customer']))

    def _chat_assignment(self, conversation):
        self.ensure_one()
        return self.env[ASSIGNMENT].search([
            ('profile_id', '=', self.id), ('conversation_sid', '=', identifier(conversation))], limit=1)

    def _chat_assignee(self, chat):
        record = self._chat_assignment(chat['id'])
        return {'assignee': record.user_id.name or False, 'assignee_id': record.user_id.id or False}

    def assign_assistant_chat(self, conversation, revision, user_id, previous_user_id):
        """Use a fresh carrier revision for grants. Revocation also works during an outage."""
        self._admin()
        if not isinstance(revision, str) or not revision:
            raise ValidationError('Refresh the chat first.')
        if user_id is not False and (type(user_id) is not int or user_id < 1):
            raise ValidationError('Choose a Connect user in this company.')
        self._lock_chat_profile()
        record = self._chat_assignment(conversation)
        if record.user_id.id != previous_user_id:
            raise UserError(CHANGED)
        if user_id is False:
            record.unlink()
        elif record:
            record._change_operator({'user_id': user_id}, revision=revision)
        else:
            self.env[ASSIGNMENT]._create_assignments([{
                'profile_id': self.id, 'conversation_sid': conversation, 'user_id': user_id,
            }], revision=revision)
        return True

    def _clear_chat_assignments(self):
        self.env[ASSIGNMENT].search([('profile_id', 'in', self.ids)]).unlink()


class ChatAssignment(models.Model):
    _name = ASSIGNMENT
    _description = 'Assigned Telnyx conversation'
    _rec_name = 'user_id'
    _order = 'id desc'

    profile_id = fields.Many2one(PROFILE, required=True, index=True, ondelete='cascade',
                                 readonly=True, copy=False, groups=ADMIN)
    conversation_sid = fields.Char('Conversation ID', required=True, readonly=True, copy=False, groups=ADMIN)
    route_token = fields.Char(required=True, readonly=True, copy=False, groups=ADMIN)
    company_id = fields.Many2one('res.company', required=True, index=True, readonly=True, ondelete='restrict')
    user_id = fields.Many2one('res.users', string='Assigned to', required=True, index=True, ondelete='restrict')

    if release.version_info[0] >= 19:
        _single_conversation = Constraint('UNIQUE(profile_id, conversation_sid)',
                                          'This chat already has an assignment.')
    else:
        _sql_constraints = [('single_conversation', 'UNIQUE(profile_id, conversation_sid)',
                             'This chat already has an assignment.')]

    @api.constrains('user_id', 'company_id')
    def _check_operator(self):
        for rec in self:
            operator = rec.user_id.sudo()
            if (not operator.active or operator.share or rec.company_id not in operator.company_ids
                    or not (operator.has_group(USER) or operator.has_group(ADMIN))):
                raise ValidationError('Choose an active Connect user in this company.')

    def _matches_chat(self, profile, chat):
        self.ensure_one()
        return (self.profile_id == profile and self.company_id == profile.company_id
                and self.conversation_sid == chat['id'] and self.route_token == profile._chat_route_token(chat))

    @api.model
    def _verify_grant(self, profile, conversation, revision):
        settings, plan = profile._chat_access(change=True)
        chat = profile._current_chat(settings, plan, conversation, revision)
        if chat['mode'] != 'ai':
            raise UserError('Return this chat to AI before changing the assigned employee.')
        return chat

    @api.model_create_multi
    def create(self, vals_list):
        return self._create_assignments(vals_list)

    def _create_assignments(self, vals_list, *, revision=None):
        compat.check_access(self.browse(), 'create')
        prepared = []
        for vals in vals_list:
            if (set(vals) != {'profile_id', 'conversation_sid', 'user_id'}
                    or type(vals['profile_id']) is not int or type(vals['user_id']) is not int):
                raise ValidationError('Assign the chat from an active assistant profile.')
            profile = self.env[PROFILE].browse(vals['profile_id'])
            chat = self._verify_grant(profile, vals['conversation_sid'], revision)
            prepared.append(dict(vals, company_id=profile.company_id.id,
                                 route_token=profile._chat_route_token(chat)))
        assignments = super().create(prepared)
        assignments._notify_change()
        return assignments

    def _notify_change(self, *, removed=False):
        for rec in self:
            self.env['bus.bus']._sendone(rec.user_id.partner_id, 'connect_telnyx.chat_assignment',
                                         {'id': rec.id, 'removed': removed})

    def unlink(self):
        compat.check_access(self, 'unlink')
        self._notify_change(removed=True)
        return super().unlink()

    def write(self, vals):
        return self._change_operator(vals)

    def _change_operator(self, vals, *, revision=None):
        compat.check_access(self, 'write')
        if set(vals) != {'user_id'} or type(vals['user_id']) is not int:
            raise ValidationError('Only the assigned employee can be changed.')
        for record in self:
            profile = record.profile_id
            chat = self._verify_grant(profile, record.conversation_sid, revision)
            if not record._matches_chat(profile, chat):
                raise UserError('The chat route changed. Remove this assignment before assigning again.')
        changed = self.filtered(lambda rec: rec.user_id.id != vals['user_id'])
        changed._notify_change(removed=True)
        result = super().write(vals)
        changed._notify_change()
        return result

    def _operator_view(self, chat):
        # A personal administrator takeover remains read-only in My Chats.
        mode = {'delegated': 'mine', 'mine': 'other'}.get(chat['mode'], chat['mode'])
        return dict(chat, mode=mode)

    def _employee_access(self):
        actor = self.env.user
        if not actor.active or actor.share or not (actor.has_group(USER) or actor.has_group(ADMIN)):
            raise AccessError(DENIED)
        if self and self.exists() != self:
            raise AccessError(DENIED)
        compat.check_access(self, 'read')
        if any(r.user_id != actor or r.company_id not in self.env.companies for r in self):
            raise AccessError(DENIED)

    def _authorized_assignment(self):
        """Check the caller before resolving any privileged routing settings."""
        self.ensure_one()
        self._employee_access()
        # Prevent reassignment between authorization and a provider operation.
        self.flush(['user_id', 'company_id'])
        self.env.cr.execute(
            'SELECT id FROM connect_telnyx_ai_chat WHERE id=%s AND user_id=%s AND company_id=%s FOR SHARE',
            [self.id, self.env.uid, self.company_id.id])
        if not self.env.cr.fetchone():
            raise AccessError(DENIED)
        assignment = self.with_context({}, allowed_company_ids=[self.company_id.id]).sudo()
        profile = assignment.profile_id
        if profile.state != 'active' or profile.company_id != assignment.company_id:
            raise AccessError(DENIED)
        return assignment

    @api.model
    def list_assistant_chats(self):
        self.browse()._employee_access()
        mine = self.search([('user_id', '=', self.env.uid)])
        mine._employee_access()
        result = []
        failed = False
        # Fetch the active list once per profile. No transcript is read here.
        profiles = {}
        for record in mine.sudo():
            profiles[record.profile_id] = profiles.get(record.profile_id, record) | record
        for profile, records in profiles.items():
            if (profile.company_id not in self.env.companies or profile.state != 'active'
                    or not profile.assistant_id.active):
                continue
            current = profile.with_context({}, allowed_company_ids=[profile.company_id.id])
            by_sid = {r.conversation_sid: r for r in records}
            try:
                # An assigned chat can be older than the newest 50 on a busy sender.
                chats = current._list_chats(pages=10)
            except UserError:
                # A version awaiting review must not strand paused chats on other profiles.
                failed = True
                continue
            for chat in chats:
                assignment = by_sid.get(chat['id'])
                if assignment and assignment._matches_chat(current, chat):
                    result.append(dict(assignment._operator_view(chat), id=assignment.id))
        if failed and not result:
            raise UserError('An assigned chat could not be verified. Ask a Connect administrator.')
        return sorted(result, key=lambda row: row['updated'], reverse=True)

    def read_assistant_chat(self):
        assignment = self._authorized_assignment()
        try:
            chat = assignment.profile_id._read_chat(assignment.conversation_sid, assignment=assignment)
        except ValidationError:
            raise UserError('Could not verify this conversation. Ask a Connect administrator.') from None
        return dict(chat, id=assignment.id)

    def set_assistant_chat_mode(self, revision, mode):
        assignment = self._authorized_assignment()
        try:
            chat = assignment.profile_id._set_chat_mode(
                assignment.conversation_sid, revision, mode, assignment=assignment)
        except ValidationError:
            raise UserError('Chat handover was not confirmed. Refresh before continuing.') from None
        return dict(chat, id=assignment.id)

    def reply_assistant_chat(self, revision, text):
        assignment = self._authorized_assignment()
        try:
            return assignment.profile_id._reply_chat(
                assignment.conversation_sid, revision, text, assignment=assignment)
        except ValidationError:
            raise UserError('Check your reply and refresh the chat before continuing.') from None
