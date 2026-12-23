"""Read, recover and manage the remote copy of a Twilio message."""

from datetime import timedelta, timezone

from odoo import SUPERUSER_ID, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError

from .message_event import ORDER, TERMINAL
from .sms_options import usage
from .message_media import MAX_FILES, TYPES, file_type, media_path, verified_media
from .twilio_api import account_sid, region, reload_form, request, require_admin, sms_client, valid_sid

ADMIN = 'connect.group_admin'
MESSAGE = '(?:SM|MM)'


def utc_naive(value):
    return value.astimezone(timezone.utc).replace(tzinfo=None) if value and value.tzinfo else value


def checked_message(row, account, sid=None):
    if (row.account_sid != account or not valid_sid(row.sid, MESSAGE) or sid and row.sid != sid):
        raise UserError('Twilio returned a different account or message.')
    return row


def list_media(ref, message):
    rows = request('media inventory', ref.media.list, limit=MAX_FILES + 1, page_size=MAX_FILES + 1)
    if len(rows) > MAX_FILES or len({row.sid for row in rows}) != len(rows):
        raise UserError('Unexpected media list. Review the message in Twilio.')
    return [verified_media(row, message) for row in rows]


class MessagingSettings(models.Model):
    _inherit = 'connect.settings'

    twilio_allow_uploads = fields.Boolean('Send file attachments', groups=ADMIN)
    twilio_message_service_sid = fields.Char('Messaging Service SID for scheduling', groups=ADMIN)
    twilio_allow_message_removal = fields.Boolean('Allow remote message and media removal', groups=ADMIN)
    twilio_search_day = fields.Date('Sent on (UTC)', groups=ADMIN)
    twilio_search_from = fields.Char('From address', groups=ADMIN)
    twilio_search_to = fields.Char('To address', groups=ADMIN)
    twilio_search_result = fields.Text('Twilio message search', readonly=True, copy=False, groups=ADMIN)
    twilio_recover_message_sid = fields.Char('Incoming Message SID', copy=False, groups=ADMIN)

    @api.constrains('twilio_message_service_sid')
    def _check_twilio_message_service(self):
        for rec in self.sudo():
            if rec.twilio_message_service_sid and not valid_sid(rec.twilio_message_service_sid, 'MG'):
                raise ValidationError('Enter an MG Messaging Service SID.')

    def action_twilio_search_messages(self):
        self.ensure_one()
        require_admin(self)
        filters = dict(from_=self.twilio_search_from, to=self.twilio_search_to, date_sent=self.twilio_search_day)
        options = {name: value for name, value in filters.items() if value}
        if not options:
            raise ValidationError('Enter a UTC date, sender or recipient.')
        account = account_sid(self.env)
        rows = request('message search', sms_client(self).messages.list, limit=51, page_size=51, **options)
        lines = []
        for row in rows[:50]:
            checked_message(row, account)
            lines.append('%s  %s  %s  %s' % (row.sid, utc_naive(row.date_sent) or '', row.direction, row.status))
        if len(rows) > 50:
            lines.append('More results available. Narrow your filters.')
        self.twilio_search_result = '\n'.join(lines) or 'No messages found.'
        return True

    def action_twilio_recover_message(self):
        self.ensure_one()
        require_admin(self)
        sid = self.twilio_recover_message_sid
        account = account_sid(self.env)
        if not valid_sid(sid, MESSAGE):
            raise ValidationError('Enter an SM or MM Message SID.')
        messages = self.env['connect.message'].sudo().with_context({}, allowed_company_ids=[self.env.company.id])
        domain = [('account_sid', '=', account), ('message_sid', '=', sid)]
        message = messages.search(domain, limit=1)
        if not message:
            ref = sms_client(self).messages(sid)
            row = checked_message(request('message recovery', ref.fetch), account, sid)
            received = utc_naive(row.date_created or row.date_sent)
            if (row.direction != 'inbound' or row.status != 'received' or not row.from_ or not row.to
                    or not received or received > fields.Datetime.now()):
                raise UserError('Only received messages with a valid timestamp can be recovered.')
            if row.to.startswith('rcs:'):
                known = messages._incoming_rcs_service(account, row.messaging_service_sid, row.to)
                if not row.from_.startswith('rcs:'):
                    known = False
            elif row.to.startswith('whatsapp:'):
                known = self.env['connect.whatsapp_sender'].search_count([
                    ('number', '=', row.to.removeprefix('whatsapp:')),
                    ('twilio_account_sid', 'in', [False, account])], limit=1)
            else:
                known = self.env['connect.twilio.number'].search_count([
                    ('phone_number', '=', row.to), ('twilio_account_sid', 'in', [False, account])], limit=1)
            if not known:
                raise ValidationError('The destination is not configured in Connect.')
            params = dict(AccountSid=account, MessageSid=sid, SmsStatus='received', Body=row.body or '',
                          From=row.from_, To=row.to, MessagingServiceSid=row.messaging_service_sid)
            if int(row.num_media or 0):
                proxy = messages.new({'account_sid': account, 'message_sid': sid})
                rows = list_media(ref, proxy)
                if len(rows) != int(row.num_media):
                    raise UserError('The media list is incomplete. Check Twilio and retry.')
                params['NumMedia'] = len(rows)
                for index, media in enumerate(rows):
                    params['MediaUrl%d' % index] = 'https://api.twilio.com' + media_path(account, sid, media.sid)
                    params['MediaContentType%d' % index] = media.content_type
            messages._receive_twilio(params, recovered_at=received)
            message = messages.search(domain, limit=1)
            if message and message.direction == 'incoming' and not message.twilio_unmatched:
                message.write(usage(row, sms=message.message_type == 'sms'))
        if not message or message.direction != 'incoming':
            raise UserError('No incoming message was recovered. Check for an existing receipt.')
        return {'type': 'ir.actions.act_window', 'name': 'Incoming message', 'res_model': 'connect.message',
                'view_mode': 'form', 'res_id': message.id, 'target': 'current'}


class MessageApi(models.Model):
    _inherit = 'connect.message'

    twilio_candidate_sid = fields.Char('Candidate Message SID', groups=ADMIN, copy=False)
    twilio_checked = fields.Datetime('Last Twilio check', readonly=True, copy=False)
    twilio_redacted = fields.Boolean('Text cleared in Twilio', readonly=True, copy=False)
    twilio_deleted = fields.Boolean('Deleted in Twilio', readonly=True, copy=False)
    twilio_can_remove = fields.Boolean(compute='_compute_twilio_can_remove', groups=ADMIN)

    def _compute_twilio_can_remove(self):
        enabled = self.env['connect.settings'].get_param('twilio_allow_message_removal')
        for msg in self:
            msg.twilio_can_remove = enabled and msg.status in ('received', 'sent', 'delivered', 'read', *TERMINAL)

    twilio_current_account = fields.Boolean(compute='_compute_twilio_card_actions')
    twilio_can_access = fields.Boolean(compute='_compute_twilio_card_actions')
    twilio_can_reply = fields.Boolean(compute='_compute_twilio_card_actions')
    twilio_can_match = fields.Boolean(compute='_compute_twilio_card_actions', groups=ADMIN)

    @api.depends_context('uid', 'company')
    @api.depends('account_sid', 'message_type', 'direction', 'to_number', 'from_number', 'res_model', 'res_id',
                 'twilio_unmatched', 'twilio_deleted', 'status', 'message_sid', 'twilio_content_sid',
                 'twilio_send_at', 'twilio_feedback', 'twilio_company_id', 'twilio_message_region')
    def _compute_twilio_card_actions(self):
        account = self.env['connect.settings'].get_param('account_sid')
        for msg in self:
            current = bool(account and msg.account_sid == account and msg._twilio_same_region())
            msg.twilio_current_account = current
            msg.twilio_can_access = current and not msg.twilio_deleted and msg._twilio_can_read_files()
            msg.twilio_can_reply = False
            if msg.twilio_can_access and msg.message_type == 'WhatsApp' and msg.direction == 'incoming':
                try:
                    msg.twilio_can_reply = bool(msg._twilio_reply_sender())
                except (AccessError, ValidationError):
                    pass
            msg.twilio_can_match = msg.twilio_can_access and msg._twilio_matchable()

    def _twilio_matchable(self):
        return (self.status == 'unconfirmed' and not self.message_sid and self.direction == 'outgoing'
                and not self.twilio_content_sid and not self.twilio_send_at and not self.twilio_feedback)

    twilio_own_send = fields.Boolean(compute='_compute_twilio_own_send')

    @api.depends_context('uid')
    @api.depends('sender_user', 'direction')
    def _compute_twilio_own_send(self):
        admin = self.env.uid == SUPERUSER_ID or self.env.user.has_group(ADMIN)
        for msg in self:
            msg.twilio_own_send = msg.direction == 'outgoing' and (msg.sender_user == self.env.user or admin)

    def _twilio_lock(self):
        self.ensure_one()
        self.env.cr.execute('SELECT id FROM connect_message WHERE id = %s FOR UPDATE', (self.id,))
        if not self.env.cr.fetchone():
            raise UserError('This message no longer exists.')

    def _twilio_resource(self):
        self.ensure_one()
        if (self.twilio_deleted or not valid_sid(self.message_sid, MESSAGE)
                or self.account_sid != account_sid(self.env) or not self._twilio_same_region()):
            raise ValidationError('Choose an active message of the current Twilio account and region.')
        client = sms_client(self.env['connect.settings'])
        return client, client.messages(self.message_sid)

    def _twilio_action(self, *, own=False):
        self.ensure_one()
        if not self._twilio_can_read_files() or (own and not self.twilio_own_send):
            raise AccessError('Check your access to this message and its document.')
        self.check_access('write')
        msg = self.sudo()
        msg._twilio_lock()
        _, ref = msg._twilio_resource()
        row = msg._twilio_checked(request('message details', ref.fetch))
        return msg, ref, row

    def _twilio_checked(self, row):
        checked_message(row, self.account_sid, self.message_sid)
        if self.message_type == 'RCS':
            return self._rcs_checked(row)
        prefix = 'whatsapp:' if self.message_type == 'WhatsApp' else ''
        pooled = self.twilio_sender_policy == 'pool' and not self.twilio_actual_sender
        if (not row.direction or (row.direction == 'inbound') != (self.direction == 'incoming')
                or row.to != prefix + self.to_number
                or (not pooled and row.from_ != prefix + self.from_number and not
                    (not row.from_ and self.twilio_send_at and self.messaging_service_sid))
                or self.messaging_service_sid and self.messaging_service_sid != row.messaging_service_sid):
            raise UserError('Message addresses or Messaging Service do not match the ledger.')
        if self.twilio_sender_policy:
            self._service_identity(row.messaging_service_sid, row.from_, row.to)
        return row

    def _twilio_snapshot(self, row):
        if not self.twilio_message_region:
            self.twilio_message_region = region(self.env)
        if self.twilio_sender_policy:
            binding = self._service_identity(row.messaging_service_sid, row.from_, row.to,
                                             status=row.status, count=row.num_media)
            if binding:
                self.write(binding)
        self.write(dict(usage(row, sms=self.message_type == 'sms' or self.twilio_delivery_channel == 'sms'),
                        twilio_checked=fields.Datetime.now()))
        if row.messaging_service_sid and not self.messaging_service_sid:
            self.messaging_service_sid = row.messaging_service_sid
        if self.direction == 'outgoing' and (row.status in ORDER or row.status in TERMINAL):
            self._apply_twilio_status(row.status, row.error_code, row.error_message)

    def action_twilio_match_send(self):
        require_admin(self)
        self._twilio_lock()
        sid = self.twilio_candidate_sid
        account = account_sid(self.env)
        if (not self._twilio_matchable() or self.twilio_deleted or not self._twilio_can_read_files()
                or account != self.account_sid or not self._twilio_same_region() or not valid_sid(sid, MESSAGE)
                or self.num_media and not self.twilio_media_ids.filtered('upload')):
            raise ValidationError('Enter the SID of an unconfirmed immediate text or file send from this account.')
        if self.sudo().search_count([('message_sid', '=', sid), ('account_sid', 'in', [False, account])], limit=1):
            raise UserError('This SID already has an Odoo receipt.')
        ref = sms_client(self.env['connect.settings']).messages(sid)
        row = checked_message(request('unconfirmed message lookup', ref.fetch), account, sid)
        created = utc_naive(row.date_created)
        if (row.direction != 'outbound-api' or not created or row.status not in (*ORDER, *TERMINAL)
                or created < self.create_date - timedelta(minutes=2)
                or created > self.create_date + timedelta(minutes=15)
                or int(row.num_media or 0) != self.num_media or (row.body or '') != (self.body or '')):
            raise UserError('Check the time, text and attachment count of the selected Twilio message.')
        self._twilio_checked(row)
        # Two different unconfirmed receipts can be reviewed concurrently.
        # Claim this provider SID only after all matching checks have passed.
        claim = self.env['connect.twilio.message.event'].sudo()._claim(account, sid, 'matched')
        if not claim:
            raise UserError('This SID has already been matched to a receipt.')
        claim.processed = True
        self.write({'message_sid': sid, 'twilio_candidate_sid': False, 'has_error': False,
                    'error_code': False, 'error_message': False})
        self._twilio_snapshot(row)
        self._twilio_post()
        self.env['connect.twilio.message.event'].sudo().search([
            ('account_sid', '=', account), ('message_sid', '=', sid), ('processed', '=', False),
        ])._apply()
        return reload_form()

    def action_twilio_refresh(self):
        msg, _, row = self._twilio_action()
        msg._twilio_snapshot(row)
        return reload_form()

    def action_twilio_cancel(self):
        if self.status != 'scheduled' or not self.twilio_send_at:
            raise UserError('Only a scheduled message can be canceled.')
        msg, ref, row = self._twilio_action(own=True)
        if row.status != 'scheduled':
            msg._twilio_snapshot(row)
            return reload_form()
        result = msg._twilio_checked(request('message cancellation', ref.update, status='canceled'))
        if result.status != 'canceled':
            raise UserError('Twilio has not confirmed cancellation. Refresh before retrying.')
        msg._twilio_snapshot(result)
        return reload_form()

    def action_twilio_feedback(self):
        if self.twilio_feedback != 'pending' or self.message_type != 'sms':
            raise UserError('This SMS is not awaiting Feedback.')
        msg, ref, row = self._twilio_action(own=True)
        if row.status not in ('sent', 'delivered', 'read'):
            raise UserError('Confirm a tracked customer action only after the SMS has been sent.')
        feedback = request('recipient action', ref.feedback.create, outcome='confirmed')
        if (feedback.account_sid != msg.account_sid or feedback.message_sid != msg.message_sid
                or feedback.outcome != 'confirmed'):
            raise UserError('Twilio did not confirm the recipient action.')
        msg.twilio_feedback = 'confirmed'
        msg._twilio_snapshot(row)
        return reload_form()

    def _twilio_removal_check(self):
        require_admin(self)
        if not self.env['connect.settings'].get_param('twilio_allow_message_removal'):
            raise AccessError('Remote removal is disabled in Twilio Settings.')
        if self.status not in ('received', 'sent', 'delivered', 'read', *TERMINAL):
            raise UserError('Wait for a final status or cancel the scheduled message first.')

    def _twilio_remove(self, redact):
        self._twilio_removal_check()
        if redact and self.twilio_redacted:
            raise UserError('The text was already cleared.')
        msg, ref, row = self._twilio_action()
        if row.status not in ('received', 'sent', 'delivered', 'read', *TERMINAL):
            raise UserError('Twilio is still processing this message.')
        if redact:
            result = msg._twilio_checked(request('text redaction', ref.update, body=''))
            if result.body not in ('', None):
                raise UserError('Twilio did not confirm text redaction.')
            msg.twilio_redacted = True
        else:
            if not request('message deletion', ref.delete):
                raise UserError('Twilio did not confirm deletion.')
            msg.twilio_deleted = True
            msg.twilio_media_ids.write({'fetch_digest': False})
            msg.twilio_media_ids.filtered(lambda m: m.state != 'ready').write({'state': 'deleted'})
        msg._twilio_snapshot(row)
        return reload_form()

    def action_twilio_redact(self):
        return self._twilio_remove(True)

    def action_twilio_delete(self):
        return self._twilio_remove(False)

    def action_twilio_list_media(self):
        require_admin(self)
        msg, ref, row = self._twilio_action()
        items = list_media(ref, msg)
        if len(items) != int(row.num_media or 0):
            raise UserError('The Twilio media list is incomplete. Existing files are unchanged.')
        media = msg.twilio_media_ids.filtered(lambda m: not m.upload)
        new = [item for item in items if item.sid not in media.mapped('sid')]
        free = list(media.filtered(lambda m: not m.sid and m.state == 'blocked'))
        position = max(media.mapped('position') or [0])
        for item in new:
            mime = file_type(item.content_type)
            if free:
                slot = free.pop(0)
            else:
                position += 1
                slot = self.env['connect.twilio.message.media'].create({
                    'message_id': msg.id, 'position': position, 'filename': 'attachment-%s.bin' % position})
            slot.write({'sid': item.sid, 'mimetype': mime if mime in TYPES else False,
                        'state': 'remote' if msg.twilio_media_ids.filtered('upload') else (
                            'pending' if mime in TYPES else 'blocked')})
        if items and not msg.num_media:
            msg.num_media = len(items)
        msg._twilio_snapshot(row)
        return reload_form()
