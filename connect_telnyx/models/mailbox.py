"""Personal and shared voicemail. Media remains on Telnyx."""
from odoo.addons.connect import compat
import logging
import re
from urllib.parse import urljoin

from markupsafe import Markup
from psycopg2.errors import UniqueViolation

from odoo import _ as translate
from odoo import api, fields, models, release
from odoo.exceptions import AccessError, ValidationError
if release.version_info[0] >= 19:
    from odoo.models import Constraint

from .utils import callback_url
from .queue_agent import SIGNED_DOMAIN
from .texml_response import VoiceResponse

_logger = logging.getLogger(__name__)
ADMIN = 'connect.group_admin'
FOLDERS = [('inbox', 'Inbox'), ('saved', 'Saved'), ('archive', 'Archive')]


class Mailbox(models.Model):
    _name = 'connect.telnyx.mailbox'
    _description = 'Telnyx Mailbox'
    _order = 'name, id'

    name = fields.Char(required=True)
    company_id = fields.Many2one('res.company', required=True, index=True,
                                 default=lambda self: self.env.company, ondelete='restrict')
    kind = fields.Selection([('personal', 'Personal'), ('shared', 'Shared')],
                            default='personal', required=True)
    owner_id = fields.Many2one('res.users', string='Owner', groups=ADMIN, ondelete='restrict',
                               domain=[('share', '=', False)])
    member_ids = fields.Many2many('res.users', string='Members', groups=ADMIN,
                                  domain=[('share', '=', False)])
    exten = fields.Many2one('connect.telnyx.exten', readonly=True, copy=False, ondelete='set null')
    greeting = fields.Text(default='Please leave a message after the tone. Press pound to finish.')
    sound_id = fields.Many2one('connect.telnyx.sound', string='Recorded greeting', ondelete='restrict')
    max_seconds = fields.Integer(string='Message limit (seconds)', default=120, required=True)
    notify_email = fields.Boolean(string='Notify by email', groups=ADMIN)
    inbox_count = fields.Integer(compute='_compute_inbox_count')

    if release.version_info[0] >= 19:
        _personal_owner = Constraint('UNIQUE(company_id,owner_id)',
                                     'An employee can have only one personal mailbox per company.')
    else:
        _sql_constraints = [('personal_owner', 'UNIQUE(company_id,owner_id)',
                             'An employee can have only one personal mailbox per company.')]

    def _compute_inbox_count(self):
        counts = compat.read_group(self.env['connect.telnyx.voicemail'],
            [('mailbox_id', 'in', self.ids), ('folder', '=', 'inbox')], ['mailbox_id'], ['__count'])
        by_box = {box.id: count for box, count in counts}
        for box in self:
            box.inbox_count = by_box.get(box.id, 0)

    @api.onchange('kind')
    def _onchange_kind(self):
        if self.kind == 'personal':
            self.member_ids = False
        else:
            self.owner_id = False

    def _readers(self):
        self.ensure_one()
        return self.owner_id if self.kind == 'personal' else self.member_ids

    @api.constrains('owner_id', 'kind', 'member_ids', 'company_id', 'sound_id', 'greeting', 'max_seconds')
    def _check_mailbox(self):
        for box in self:
            if box.kind == 'personal' and (not box.owner_id or box.member_ids):
                raise ValidationError('Select one owner for a personal mailbox.')
            if box.kind == 'shared' and (box.owner_id or not box.member_ids):
                raise ValidationError('Select members for a shared mailbox.')
            if any(user.share or box.company_id not in user.company_ids for user in box._readers()):
                raise ValidationError('Assign internal users who have access to the mailbox company.')
            if box.sound_id and not box.sound_id.checksum:
                raise ValidationError('Generate or upload the greeting before using it.')
            if not box.sound_id and not (box.greeting or '').strip():
                raise ValidationError('Enter a greeting or choose a saved sound.')
            if not 5 <= box.max_seconds <= 600:
                raise ValidationError('The message limit must be between 5 and 600 seconds.')

    def write(self, vals):
        if {'owner_id', 'kind', 'company_id'} & vals.keys():
            for box in self:
                changed = (vals.get('owner_id', box.owner_id.id) != box.owner_id.id
                           or vals.get('company_id', box.company_id.id) != box.company_id.id
                           or vals.get('kind', box.kind) != box.kind)
                if changed and (compat.search_count(self.env['connect.call'].sudo(), [
                        ('telnyx_mailbox_id', '=', box.id)], limit=1)
                        or compat.search_count(self.env['connect.telnyx.voicemail'].sudo(), [
                            ('mailbox_id', '=', box.id)], limit=1)):
                    raise ValidationError('Create another mailbox to change the owner, type or company '
                                          'of a mailbox with call history.')
        return super().write(vals)

    def create_extension(self):
        self.ensure_one()
        compat.check_access(self, 'write')
        return self.env['connect.telnyx.exten'].create_extension(self, self._name)

    def open_messages(self):
        self.ensure_one()
        compat.check_access(self, 'read')
        action = self.env['ir.actions.actions']._for_xml_id('connect_telnyx.action_voicemails')
        action['domain'] = [('mailbox_id', '=', self.id)]
        action['display_name'] = self.name
        return action

    def _render(self, request=None, params=None):
        """Freeze the destination before asking the provider to start recording."""
        self.ensure_one()
        compat.check_access(self, 'write')
        response = VoiceResponse()
        self._record(response, request or {})
        return response

    def _record(self, response, request):
        self.ensure_one()
        call = self.env['connect.call']._telnyx_call_for_sid(request.get('CallSid'))
        company = call._telnyx_route_company()
        if (self.env.context.get('telnyx_signed_domain') is not SIGNED_DOMAIN
                or self.env.uid != self.env.ref('connect.user_connect_webhook').id
                or (company and company != self.company_id)
                or not call or (call.telnyx_mailbox_id and call.telnyx_mailbox_id != self)
                or call.telnyx_mailbox_received or call._telnyx_dial_ended(request.get('CallSid'))
                or not self.env['connect.settings'].sudo().get_param('telnyx_verify_requests')):
            response.hangup()
            return
        call.write({'telnyx_mailbox_id': self.id, 'telnyx_mailbox_sid': request['CallSid']})
        if self.sound_id:
            self.sound_id._play(response)
        else:
            response.say(self.greeting)
        base = self.env['connect.settings'].sudo().get_param('api_url')
        response.record(maxLength=self.max_seconds, finishOnKey='#', playBeep=True,
                        action=callback_url(base, 'telnyx/webhook/callaction'), method='POST',
                        **self.env['connect.settings']._record_attributes(request.get('CallSid')),
                        recordingStatusCallback=callback_url(base, 'telnyx/webhook/vm_recordingstatus'),
                        recordingStatusCallbackMethod='POST')
        response.hangup()

    def _accept_recording(self, call, params):
        self.ensure_one()
        if (call.telnyx_mailbox_id != self or call._telnyx_route_company() != self.company_id
                or params.get('RecordingStatus', 'completed') != 'completed'
                or not re.fullmatch(r'[A-Za-z0-9_:-]{1,256}', params.get('RecordingSid') or '')):
            return
        try:
            duration = int(params.get('RecordingDuration') or 0)
        except (TypeError, ValueError):
            return
        if duration < 0 or duration > 14400:
            return
        messages = self.env['connect.telnyx.voicemail'].sudo()
        if call.telnyx_mailbox_received:
            if duration:
                message = messages.search([
                    ('mailbox_id', '=', self.id), ('call_id', '=', call.id),
                    ('recording_id', '=', params['RecordingSid'])], limit=1)
                if message and not message.duration:
                    message.duration = duration
            return
        values = {'mailbox_id': self.id, 'call_id': call.id, 'caller': call.caller,
                  'recording_id': params['RecordingSid'], 'duration': duration}
        try:
            with self.env.cr.savepoint():
                message = messages.create(values)
        except UniqueViolation:
            # Recording and call are unique even for concurrent callbacks.
            return
        call.telnyx_mailbox_received = True
        if self.notify_email:
            message._notify_readers()


class Voicemail(models.Model):
    _name = 'connect.telnyx.voicemail'
    _description = 'Telnyx Voicemail'
    _rec_name = 'caller'
    _order = 'id desc'

    mailbox_id = fields.Many2one('connect.telnyx.mailbox', required=True, index=True,
                                 readonly=True, ondelete='restrict')
    company_id = fields.Many2one(related='mailbox_id.company_id', store=True, index=True)
    call_id = fields.Many2one('connect.call', readonly=True, ondelete='set null', groups=ADMIN)
    recording_id = fields.Char(readonly=True, required=True, groups=ADMIN)
    caller = fields.Char(readonly=True)
    duration = fields.Integer(string='Seconds', readonly=True)
    folder = fields.Selection(FOLDERS, default='inbox', required=True, index=True)
    player = fields.Html(compute='_compute_player', sanitize=False)

    if release.version_info[0] >= 19:
        _recording_unique = Constraint('UNIQUE(recording_id)', 'This recording is already in a mailbox.')
        _call_unique = Constraint('UNIQUE(call_id)', 'This call already has a voicemail.')
    else:
        _sql_constraints = [
            ('recording_unique', 'UNIQUE(recording_id)', 'This recording is already in a mailbox.'),
            ('call_unique', 'UNIQUE(call_id)', 'This call already has a voicemail.')]

    def _compute_player(self):
        for rec in self:
            rec.player = ('<audio controls="controls" preload="none" '
                          'src="/telnyx/mailbox/message/%d/audio"></audio>') % rec.id if rec.id else False

    def _notify_readers(self):
        self.ensure_one()
        box = self.mailbox_id
        for user in box._readers():
            if (not user.active or not user.email or user.share or box.company_id not in user.company_ids
                    or not (user.has_group('connect.group_user') or user.has_group(ADMIN))):
                continue
            base = self.env['ir.config_parameter'].sudo().get_param('web.base.url')
            action = self.env.ref('connect_telnyx.action_voicemails')
            url = urljoin(base, f'/web#action={action.id}&id={self.id}&model={self._name}&view_type=form')
            # The webhook user has its own language. Translations read it from this
            # local name before Odoo 18.
            context = {'lang': user.lang}  # noqa: F841
            body = Markup('<p>%s</p><p><a href="%s">%s</a></p>') % (
                translate('A new voicemail is available in %s.', box.name),
                url, translate('Open in Odoo'))
            self.env['mail.mail'].sudo().create({
                'subject': translate('New voicemail'), 'body_html': body,
                'recipient_ids': [(4, user.partner_id.id)], 'auto_delete': True,
            })

    def action_move(self, folder):
        if folder not in dict(FOLDERS):
            raise ValidationError('Select an existing folder.')
        compat.check_access(self, 'read')
        if not (self.env.user.has_group('connect.group_user') or self.env.user.has_group(ADMIN)):
            raise AccessError('Only mailbox readers can change folders.')
        self.sudo().write({'folder': folder})
        return {'type': 'ir.actions.client', 'tag': 'reload'}

    def action_save(self):
        return self.action_move('saved')

    def action_archive_message(self):
        return self.action_move('archive')

    def action_inbox(self):
        return self.action_move('inbox')

    def _audio_url(self):
        self.ensure_one()
        compat.check_access(self, 'read')
        try:
            return self.env['connect.settings'].sudo()._telnyx_get_recording_download_url(
                self.sudo().recording_id)
        except Exception:
            _logger.warning('Unable to request audio for voicemail %s', self.id)
            return ''


class MailboxCall(models.Model):
    _inherit = 'connect.call'

    telnyx_mailbox_id = fields.Many2one('connect.telnyx.mailbox', index=True, readonly=True,
                                       groups=ADMIN, copy=False, ondelete='restrict')
    telnyx_mailbox_sid = fields.Char(groups=ADMIN, readonly=True, copy=False)
    telnyx_mailbox_received = fields.Boolean(groups=ADMIN, readonly=True, copy=False)

    def _handle_mailbox_callback(self, params):
        self.ensure_one()
        if (self.env.context.get('telnyx_signed_domain') is SIGNED_DOMAIN
                and self.env.uid == self.env.ref('connect.user_connect_webhook').id
                and self.telnyx_mailbox_sid == params.get('CallSid')):
            self.telnyx_mailbox_id._accept_recording(self, params)
