from odoo.addons.connect.compat import check_access, has_access
import logging
import re
from psycopg2.extensions import TransactionRollbackError
from markupsafe import escape
from odoo import fields, models, api, release, SUPERUSER_ID
from odoo.exceptions import AccessError, ValidationError
from ..compat import invalidate_read_access
from .settings import debug

logger = logging.getLogger(__name__)

CALL_END_STATUSES = ['completed', 'busy', 'failed', 'no-answer', 'canceled']


class Call(models.Model):
    _name = 'connect.call'
    _inherit = ['mail.thread', 'mail.activity.mixin']
    _description = 'Call'
    _order = 'id desc'

    name = fields.Char(compute='_get_name')
    started_at = fields.Datetime(
        string='Call started', required=True, index=True, readonly=True, copy=False,
        default=lambda self: self.env.cr.now(),
        help='Start of the original conversation. Delayed events can arrive after this time.',
        **({'init_storage': '_init_started_at'} if release.version_info[0] >= 20 else {}))
    routing_company_id = fields.Many2one(
        'res.company', ondelete='restrict', readonly=True, copy=False,
        groups='connect.group_admin,connect.group_webhook')
    company_id = fields.Many2one(
        'res.company', compute='_compute_call_company', store=True, index=True, compute_sudo=True)
    channels = fields.One2many('connect.channel', 'call', readonly=True)
    recording = fields.Many2one('connect.recording', compute='_get_recording_data')
    transcript = fields.Text(default='')
    # Source IDs outlive automatic audio deletion.
    transcript_recording_id = fields.Integer(copy=False, readonly=True)
    summary_recording_id = fields.Integer(copy=False, readonly=True)
    if release.version_info[0] >= 17.0:
        recording_widget = fields.Html(compute='_get_recording_data', sanitize=False)
    else:
        recording_widget = fields.Char(compute='_get_recording_data')
    recording_icon = fields.Html(compute='_get_recording_data', string='R')
    summary = fields.Html()
    called = fields.Char(readonly=True)
    caller = fields.Char(readonly=True)
    parent_call = fields.Many2one('connect.call', ondelete='cascade', readonly=True)
    partner = fields.Many2one('res.partner', ondelete='set null')
    partner_img = fields.Binary(related='partner.image_1920', string='Partner Image')
    direction = fields.Char(index=True, readonly=True)
    call_type = fields.Selection([
        ('phone', 'Phone'),
        ('whatsapp', 'WhatsApp')
    ], default='phone', index=True)
    status = fields.Char(readonly=True)
    duration = fields.Integer(string='Seconds', readonly=True)
    average_seconds = fields.Float(
        string='Average seconds', compute='_compute_average_seconds', store=True, group_operator='avg')
    contact_country = fields.Many2one(
        related='partner.country_id', string='Contact country', store=True)
    recording_ids = fields.One2many('connect.recording', 'call', readonly=True)
    duration_minutes = fields.Float(string='Minutes', compute='_get_duration_human', store=True)
    duration_human = fields.Char(compute='_get_duration_human', string='Duration', store=True)
    caller_pbx_user = fields.Many2one('connect.user', ondelete='set null', string='Caller PBX User', readonly=True)
    answered_pbx_user = fields.Many2one('connect.user', ondelete='set null', string='Answered PBX User', readonly=True)
    called_pbx_users = fields.Many2many('connect.user', readonly=True)
    caller_user = fields.Many2one('res.users', string='Caller User', ondelete='set null', readonly=True)
    caller_user_img = fields.Binary(related='caller_user.image_1920')
    called_users = fields.Many2many('res.users', readonly=True)
    answered_user = fields.Many2one('res.users', ondelete='set null', string='Answered User', readonly=True)
    answered_user_img = fields.Binary(related='answered_user.image_1920', string='Answered User Avatar')
    scheduled_datetime = fields.Datetime()
    voicemail_url = fields.Char(readonly=True)
    voicemail_duration = fields.Integer(readonly=True)
    voicemail_icon = fields.Html(compute='_get_voicemail_icon', string='V', store=True)
    if release.version_info[0] >= 17.0:
        voicemail_widget = fields.Html(compute='_get_voicemail_widget', string='VoiceMail', sanitize=False)
    else:
        voicemail_widget = fields.Char(compute='_get_voicemail_widget', string='VoiceMail')
    ref = fields.Reference(selection=[('res.partner', 'Partner')], compute='_get_ref')
    # The record a click-to-call was started from (any mail.thread model).
    # Its chatter, and its contact's, receive the call log and the summary.
    origin_model = fields.Char(
        string='Origin Model', readonly=True, index=True, groups='connect.group_admin,connect.group_webhook')
    origin_res_id = fields.Many2oneReference(
        string='Origin Record ID', model_field='origin_model', readonly=True,
        groups='connect.group_admin,connect.group_webhook')
    origin_ref = fields.Reference(
        string='Called From', selection='_selection_origin_models',
        compute='_compute_origin_ref')
    has_error = fields.Boolean(index=True)
    error_code = fields.Char(readonly=True)
    error_message = fields.Text(readonly=True)

    def _init_started_at(self):
        # Keep each historical call in its original reporting period on upgrade.
        self.env.cr.execute("""
            UPDATE connect_call
               SET started_at = COALESCE(create_date, CURRENT_TIMESTAMP AT TIME ZONE 'UTC')
             WHERE started_at IS NULL
        """)

    if release.version_info[0] < 20:
        def _init_column(self, column_name):
            if column_name == 'started_at':
                return self._init_started_at()
            return super()._init_column(column_name)

    @api.depends('status', 'direction', 'started_at')
    @api.depends_context('tz', 'uid')
    def _get_name(self):
        for rec in self:
            try:
                started = fields.Datetime.context_timestamp(rec, rec.started_at)
                formatted_time = fields.Datetime.to_string(started)
                # A leg can be logged before the provider reports its status.
                parts = [rec.status, rec.direction, 'call at', formatted_time]
                rec.name = ' '.join(part for part in parts if part).capitalize()
            except Exception:
                logger.exception('Call name compute error:')
                rec.name = str(rec.id)

    @api.model
    def _selection_origin_models(self):
        return [(m.model, m.name) for m in self.env['ir.model'].sudo().search([])]

    @api.depends('origin_model', 'origin_res_id')
    @api.depends_context('uid', 'company')
    def _compute_origin_ref(self):
        for rec in self:
            origin = rec._get_origin_record()
            rec.origin_ref = '{},{}'.format(origin._name, origin.id) if origin else False

    def _get_origin_record(self):
        """The click-to-call origin record, or None if unset or deleted."""
        self.ensure_one()
        model, key = self.sudo().origin_model, self.sudo().origin_res_id
        if not model or not key or model not in self.env:
            return None
        record = self.env[model].browse(key).exists()
        return record if record and has_access(record, 'read') else None

    def _assign_originate_origin(self):
        """Claim the pending click-to-call origin of the calling PBX user."""
        for call in self:
            if call.sudo().origin_model or call.direction != 'outgoing':
                continue
            pbx_user = call.caller_pbx_user or call.caller_user.connect_user[:1]
            if not pbx_user:
                continue
            origin = pbx_user.sudo()._pop_originate_origin(call.called)
            if origin:
                call.write({
                    'origin_model': origin['model'],
                    'origin_res_id': origin['res_id'],
                })

    def _match_call_records(self):
        """Let bridges link existing records even on a terminal first event."""
        self.ensure_one()

    def _get_contact_number(self):
        """Return the external party's number, or False for a display-only identity."""
        self.ensure_one()
        return self.caller if self.direction == 'incoming' else self.called

    def _routed_business_model(self, model):
        """Scope optional business bridges even when a webhook runs as sudo."""
        self.ensure_one()
        check_access(self, 'read')
        company = self.sudo().routing_company_id
        if not company:
            return self.env[model]
        if not self.env.su and company.id not in self.env.companies.ids:
            raise AccessError('Select the company that owns this call.')
        return self.env[model].with_context(allowed_company_ids=[company.id], connect_scoped_call=True)

    def _routed_assignee(self, user_id):
        company = self.sudo().routing_company_id
        if not company or not user_id:
            return user_id
        user = self.env['res.users'].sudo().browse(user_id)
        if user.active and not user.share and company in user.company_ids:
            return user_id
        return False

    def _check_routed_document(self, document):
        company = self.sudo().routing_company_id
        if not company or not document:
            return
        record = document.sudo()
        if (record.company_id != company or
                (record.partner_id.company_id and record.partner_id.company_id != company)):
            raise ValidationError('Select a record in the company that owns this call.')

    def _get_registration_targets(self):
        """Records whose chatter receives this call's log and summary.

        Core returns the click-to-call origin and the call's partner. Bridge
        modules (connect_crm, connect_sale, ...) append their linked record.
        Contacts of these records are added and duplicates removed by
        _get_registration_records().
        """
        self.ensure_one()
        targets = []
        origin = self._get_origin_record()
        if origin:
            targets.append(origin)
        if self.partner:
            targets.append(self.partner)
        return targets

    @api.model
    def _get_record_contact(self, record):
        """The contact (res.partner) a record points to, if it has one."""
        if record._name == 'res.partner':
            return None
        for fname in ('partner_id', 'partner'):
            field = record._fields.get(fname)
            if field and field.type == 'many2one' and field.comodel_name == 'res.partner':
                return record[fname] or None
        return None

    def _get_registration_records(self):
        """Registration targets plus their contacts, chatter-capable and
        without duplicates, in a stable order."""
        self.ensure_one()
        records, seen = [], set()
        for target in self._get_registration_targets():
            for rec in (target, self._get_record_contact(target)):
                if not rec or not hasattr(rec, 'message_post'):
                    continue
                key = (rec._name, rec.id)
                if key in seen:
                    continue
                seen.add(key)
                records.append(rec)
        return records

    @api.depends('partner')
    def _get_ref(self):
        for rec in self:
            if rec.partner:
                rec.ref = 'res.partner,{}'.format(rec.partner.id)
            else:
                rec.ref = False

    def _get_recording_data(self):
        recordings = self.env['connect.recording'].search([('call', 'in', [k.id for k in self])])
        for rec in self:
            recording = recordings.filtered(lambda x: x.call.id == rec.id)
            if recording:
                recording = max(recording, key=lambda x: x.id)
                rec.recording = recording
                rec.recording_icon = '<span class="fa fa-file-sound-o"/>'
                rec.recording_widget = recording.recording_widget
            else:
                rec.recording_icon = ''
                rec.recording = False
                rec.recording_widget = ''

    def _get_voicemail_widget(self):
        proxy_recordings = self.env['connect.settings'].sudo().get_param('proxy_recordings')
        for rec in self:
            media_url = rec._get_voicemail_src(proxy_recordings)
            if media_url:
                # voicemail_url is webhook-supplied; escape it before it
                # lands in the sanitize=False Html field (stored XSS).
                rec.voicemail_widget = '<audio id="sound_file" preload="auto" ' \
                    'controls="controls"> ' \
                    '<source src="{}"/>' \
                    '</audio>'.format(escape(media_url))
            else:
                rec.voicemail_widget = ''

    def _get_voicemail_src(self, proxy_recordings):
        """Return the URL the voicemail player should point at, '' if none.

        Runs while rendering, so it must not call provider APIs. Seam:
        providers with short-lived links (connect_telnyx) always return the
        proxy route, which fetches a fresh link on playback.
        """
        self.ensure_one()
        if not self.voicemail_url:
            return ''
        if self.voicemail_url.startswith('/'):
            return self.voicemail_url
        if proxy_recordings:
            return '/connect/voicemail/{}'.format(self.id)
        return self.voicemail_url

    def _get_voicemail_download_url(self):
        """Return the provider URL to download the voicemail from now.

        Called only by the proxy route on playback. Seam: see
        connect.recording._get_media_download_url().
        """
        self.ensure_one()
        return self.voicemail_url

    @api.depends('voicemail_url')
    def _get_voicemail_icon(self):
        for rec in self:
            if rec.voicemail_url:
                rec.voicemail_icon = '<span class="fa fa-envelope-o"/>'
            else:
                rec.voicemail_icon = ''

    @api.depends('duration')
    def _compute_average_seconds(self):
        for call in self:
            call.average_seconds = call.duration or 0

    @api.depends('duration')
    def _get_duration_human(self):
        for record in self:
            if record.duration is not None:
                minutes = record.duration // 60
                seconds = record.duration % 60
                record.duration_human = '{:02}:{:02}'.format(minutes, seconds)
                record.duration_minutes = record.duration / 60.0
            else:
                record.duration_minutes = 0
                record.duration_human = "00:00"

    @api.depends('routing_company_id', 'partner.company_id', 'caller_user', 'answered_user')
    def _compute_call_company(self):
        for call in self:
            call.company_id = (call.routing_company_id or call.partner.company_id
                               or call.caller_user.company_id or call.answered_user.company_id)

    def _can_set_voicemail_url(self):
        """The voicemail proxy fetches this URL from the server's network."""
        user = self.env.user
        return (self.env.su or user.has_group('connect.group_admin')
                or user.has_group('connect.group_webhook'))

    @api.model_create_multi
    def create(self, vals_list):
        # A normal user's defaults cannot backdate events in reports.
        if not self.env.su:
            vals_list = [dict(vals, started_at=self.env.cr.now()) for vals in vals_list]
        if not self._can_set_voicemail_url():
            vals_list = [dict(vals, voicemail_url=False) for vals in vals_list]
        return super().create(vals_list)

    def write(self, vals):
        if 'started_at' in vals and not self.env.su:
            raise AccessError('Only the call event handler can set the start time.')
        if 'voicemail_url' in vals and not self._can_set_voicemail_url():
            raise AccessError('Only the call event handler can set the voicemail address.')
        if vals.get('summary'):
            # Odoo checks constraints even for an unchanged value. Providers can
            # deliver a summary again, which must not post it again.
            summary = self._fields['summary'].convert_to_cache(vals['summary'], self)
            if all(call.summary == summary for call in self.sudo()):
                vals = {key: value for key, value in vals.items() if key != 'summary'}
        result = super().write(vals)
        if {'routing_company_id', 'partner', 'caller_user', 'answered_user'} & vals.keys():
            # Linked channels and recordings inherit the call's company.
            invalidate_read_access(self.env, 'connect.call', 'connect.channel', 'connect.recording')
        return result

    @api.model
    def process_call_event(self, channel, error_data=None, *, started_at=None):
        """Process call event after channel has been created/updated.

        Provider modules call this after process_channel_event() to create
        or update the call record from channel data.

        Args:
            channel: connect.channel record
            error_data: optional dict with 'error_code', 'error_message'
            started_at: optional naive UTC start time for a new conversation

        Returns:
            call id or False
        """
        self = self.sudo()

        if not channel:
            logger.error('No channel passed to process_call_event!')
            return False

        if not channel.parent_channel and not channel.call:
            # First leg: create a new call
            direction = self._determine_direction(channel)
            call = self.with_context(tracking_disable=True).create({
                'started_at': started_at or self.env.cr.now(),
                'partner': channel.partner.id,
                'called': channel.called_number,
                'caller': channel.caller_number,
                'status': channel.status,
                'caller_pbx_user': channel.caller_pbx_user.id,
                'caller_user': channel.caller_user.id,
                'direction': direction,
                'call_type': channel.call_type or 'phone',
            })
            channel.call = call
        elif channel.parent_channel and channel.parent_channel.call:
            # Secondary leg: assign call from parent
            channel.call = channel.parent_channel.call
            # Detect internal calls
            if ((channel.caller_pbx_user
                    and channel.parent_channel.called_pbx_user)
                    or (channel.called_pbx_user
                        and channel.parent_channel.caller_pbx_user)):
                channel.call.direction = 'internal'

        if not channel.call:
            logger.warning('Channel %s has no associated call.', channel.id)
            return False

        # A later canceled sibling must not hide a successful ring-group leg.
        # The inbound parent can complete even when nobody answered.
        history = channel.call.channels.sorted(key='id', reverse=True)
        # A child can arrive before the first parent event. Database order
        # alone does not identify the channel that measures the conversation.
        root = history.filtered(lambda leg: not leg.parent_channel)[-1:] or history[-1:]
        # A late progress event belongs in channel history, but cannot make
        # an already disconnected bridge live again.
        legs = history.filtered(lambda leg: not leg.parent_channel
                                or leg.status in CALL_END_STATUSES
                                or leg.parent_channel.status not in CALL_END_STATUSES)
        answered = legs.filtered(
            lambda leg: leg.status == 'completed' and leg.parent_channel)[:1]
        # A parallel device can decline or time out during a live conversation.
        # An active parent alone can mean an IVR has answered the call.
        connected = legs.filtered(
            lambda leg: leg.status == 'in-progress' and leg.parent_channel)[:1]
        ringing = legs.filtered(lambda leg: leg.parent_channel and leg.status in ('initiated', 'ringing'))[:1]
        outcome = connected or answered or ringing or legs[:1] or root
        channel.call.status = outcome.status
        channel.call.duration = root.duration

        # Set called from 2nd leg for click2call external calls. A leg without
        # a parsable destination must not erase the number that was dialed, and
        # neither may a SIP name, such as the identifier of an AI agent.
        if (channel.called_number and channel.parent_channel
                and channel.parent_channel.technical_direction == 'outbound-api'
                and (not channel.call.called or re.fullmatch(r'\+?\d+', channel.called_number))):
            channel.call.called = channel.called_number

        # Add called users (avoid duplicates)
        if (channel.called_user
                and channel.called_user not in channel.call.called_users):
            channel.call.called_users = [(4, channel.called_user.id)]
        if (channel.called_pbx_user
                and channel.called_pbx_user not in channel.call.called_pbx_users):
            channel.call.called_pbx_users = [(4, channel.called_pbx_user.id)]

        # Set the answered user on completed calls
        if channel.call.status == 'completed':
            answered_pbx_user = outcome.called_pbx_user
            if answered_pbx_user:
                channel.call.answered_pbx_user = answered_pbx_user
                # The PBX user may have been reassigned while this call was live.
                channel.call.answered_user = outcome._answering_user()

        # Copy partner from child channel if missing on call
        if not channel.call.partner and channel.partner:
            channel.call.partner = channel.partner

        # Handle errors
        if error_data:
            channel.call.update({
                'has_error': True,
                'error_code': error_data.get('error_code'),
                'error_message': error_data.get('error_message'),
            })

        # Link an outgoing click-to-call to the record it was started from,
        # before the call is registered in any chatter.
        try:
            with self.env.cr.savepoint():
                channel.call._assign_originate_origin()
        except TransactionRollbackError:
            # Odoo replays the whole event in a fresh transaction.
            raise
        except Exception:
            logger.exception('Cannot assign the click-to-call origin')

        ready = root._ready_for_registration()
        if ready:
            channel.call.sudo()._match_call_records()

        # Register call when ALL channels have ended
        if (ready and channel.status in CALL_END_STATUSES
                and not channel.env.context.get('connect_late_event')):
            all_ended = all(
                ch.status in CALL_END_STATUSES
                for ch in channel.call.channels
            )
            if all_ended:
                self.register_call(channel, {})

        # Reload call view
        self.env['connect.settings'].connect_reload_view('connect.call')

        return channel.call.id

    def _determine_direction(self, channel):
        """Determine call direction from channel metadata."""
        if channel.technical_direction == 'outbound-api':
            return 'outgoing'
        elif channel.technical_direction == 'inbound' and channel.caller_pbx_user:
            return 'outgoing'
        elif channel.technical_direction == 'inbound' and not channel.caller_pbx_user:
            return 'incoming'
        return 'outgoing'

    def register_call(self, channel, params):
        try:
            notify_users = []
            message = [channel.call.status.capitalize(), channel.call.direction,
                       'call at {} UTC, '.format(fields.Datetime.to_string(channel.call.started_at))]
            if channel.call.caller_user:
                message.append('caller: {}, '.format(channel.call.caller_user.name))
            if channel.call.duration:
                message.append('duration: {}, '.format(channel.call.duration_human))
            if channel.call.answered_user:
                message.append('answered by: {}, '.format(channel.call.answered_user.name))
            if channel.call.called_users:
                message.append('dialed users: {}, '.format(', '.join(k.name for k in channel.call.called_users)))
                for user in channel.call.called_users:
                    # A dialed res.users may have no linked connect.user;
                    # slice to [:1] so an empty recordset reads as False
                    # instead of raising IndexError and aborting the whole
                    # chatter + missed-call notification block.
                    if user.connect_user[:1].missed_calls_notify:
                        notify_users.append(user)
            if channel.call.partner:
                message.insert(3, 'partner: {}, '.format(channel.call.partner.name))
            records = channel.call._get_registration_records()
            if records:
                final_message = ' '.join(message)
                if final_message.endswith(', '):
                    final_message = final_message[:-2] + '.'
                for record in records:
                    channel.call.register_call_post_message(
                        record, body=final_message, subtype_xmlid='mail.mt_note')
            statuses = ['completed']
            if channel.call.direction == 'incoming' and channel.call.status not in statuses and notify_users:
                debug(self, 'Missed call notification to users: {}'.format(notify_users))
                final_message = ' '.join(message)
                if final_message.endswith(', '):
                    final_message = final_message[:-2] + '.'
                channel.call.register_call_post_message(
                    channel.call,
                    subtype_xmlid='mail.mt_comment',
                    subject=channel.call.name,
                    body=final_message,
                    partner_ids=[k.partner_id.id for k in notify_users]
                )
        except TransactionRollbackError:
            raise
        except Exception:
            # logger.exception already attaches the traceback; passing the
            # exception as a % arg to a placeholder-free string raised a
            # logging error and hid the real one.
            logger.exception('Register call error')

    def register_call_post_message(self, obj, **kwargs):
        try:
            # A failed post must not abort the transaction that logs the call.
            with self.env.cr.savepoint():
                obj.with_user(SUPERUSER_ID).with_context(mail_create_nosubscribe=False).message_post(**kwargs)
        except TransactionRollbackError:
            raise
        except Exception:
            logger.exception('Register call error: ')

    def register_summary_to_rec(self, rec, summary):
        try:
            with self.env.cr.savepoint():
                if release.version_info[0] < 14:
                    rec.sudo(SUPERUSER_ID).message_post(body=summary)
                else:
                    rec.with_user(SUPERUSER_ID).message_post(body=summary)
        except TransactionRollbackError:
            raise
        except Exception:
            logger.exception('Cannot register summary:')

    @api.constrains('summary')
    def register_call_summary(self):
        """Post the summary to every registration record (origin, partner,
        bridge records and their contacts), once per record."""
        register_summary = self.env['connect.settings'].sudo().get_param('register_summary')
        if not register_summary:
            return
        reload_models = set()
        for rec in self:
            if not rec.summary:
                continue
            for record in rec._get_registration_records():
                self.register_summary_to_rec(record, rec.summary)
                reload_models.add(record._name)
        for model in reload_models:
            self.env['connect.settings'].connect_reload_view(model)

    def create_partner_button(self):
        self.ensure_one()
        number = self._get_contact_number()
        context = {'connect_call_id': self.id}
        if number:
            context['default_phone'] = number
        if number and not self.partner:
            # The lookup runs as superuser. Linking a contact the operator
            # cannot read would hide the call from them as well.
            partner = self.env['res.partner'].get_partner_by_number(number).with_env(self.env)
            if partner and has_access(partner, 'read'):
                self.sudo().partner = partner
        return {
            'type': 'ir.actions.act_window',
            'res_model': 'res.partner',
            'res_id': self.partner.id,
            'name': self.partner.name if self.partner else 'New Partner',
            'view_mode': 'form',
            'target': 'current',
            'context': context,
        }

    def transfer_button(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'res_model': 'connect.transfer_wizard',
            'view_mode': 'form',
            'target': 'new',
            'name': 'Transfer Wizard'
        }

    def redial(self):
        self.ensure_one()
        # Return the provider result: URL-based providers (3CX) hand back
        # an ir.actions.act_url that the web client must execute; other
        # providers return a plain truthy value, which buttons ignore.
        # The user who placed an internal call redials the colleague, not
        # their own extension.
        dialed = self.direction == 'outgoing' or (
            self.direction == 'internal' and self.caller_user == self.env.user)
        return self.env['connect.settings'].originate_call(
            number=self.called if dialed else self.caller,
        )

    @api.model
    def get_widget_calls(self, domain, limit=None, offset=0, order='started_at desc, id desc', fields=[]):
        calls = self.search(domain, offset, limit, order)
        payload = []
        read_fields = self.get_widget_fields()
        if isinstance(fields, list):
            read_fields.extend(fields)
        for call in calls:
            call_data = call.read(read_fields)[0]
            call_data['has_contact_number'] = bool(call._get_contact_number())
            # The display name also holds the parent company.
            call_data['partner_name'] = call.partner.sudo().name or False
            if call.called_users:
                # Widgets expect a single [id, name] pair for direction and redial.
                recipient = self.env.user if self.env.user in call.called_users else call.called_users[:1]
                call_data['called_users'] = [recipient.id, recipient.name]
            payload.append(call_data)
        return payload

    def get_widget_fields(self):
        return [
            "id",
            "called",
            "caller",
            "caller_user",
            "called_users",
            "partner",
            "create_date",
            "started_at",
            "direction"
        ]
