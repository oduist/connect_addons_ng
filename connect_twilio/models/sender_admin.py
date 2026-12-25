"""Reviewed onboarding of additional WhatsApp senders on an existing WABA."""

from odoo.addons.connect import compat
import re

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError
from psycopg2 import sql

from .catalog import ADMIN, SENDER, TEMPLATE, check_review, check_rows, review_values
from .twilio_api import (
    JsonPayload, account_sid, messaging_client, paid_request, read_pages,
    request, require_admin, revision, valid_sid, validate_origin,
)
from .whatsapp import is_phone

PREFIX = 'wa_review'
PROTECTED = {'wa_owned_sid', 'wa_pending_name', 'wa_name_status', 'wa_review_preview',
             'wa_review_revision', 'wa_review_checked', 'wa_review_reviewer'}
PROFILE = ('name', 'about', 'description', 'address', 'vertical', 'logo_url', 'websites', 'emails')
RESET = {'wa_new_' + key: False for key in PROFILE}
UPDATE = 'messaging_v2_channels_sender_requests_update'


def _contacts(value, field):
    entries = []
    for line in value.splitlines():
        item = line.strip()
        if not item:
            continue
        if field == 'websites':
            validate_origin(item)
            entries.append({'website': item, 'label': 'Website'})
        else:
            if not re.fullmatch(r'[^@\s]+@[^@\s]+\.[^@\s]+', item):
                raise ValidationError('Check the email addresses for this profile.')
            entries.append({'email': item, 'label': 'Email'})
    if not entries:
        raise ValidationError('Enter one contact per line.')
    return entries


def _waba(row):
    config = row.configuration or {}
    if not isinstance(config, dict):
        raise UserError('Twilio returned unexpected sender settings.')
    return config.get('waba_id')


class SenderAdmin(models.Model):
    _inherit = SENDER

    wa_owned_sid = fields.Char('Registered here', readonly=True, copy=False, groups=ADMIN)
    wa_waba_id = fields.Char('WhatsApp Business Account ID', copy=False, groups=ADMIN)
    wa_verification_method = fields.Selection([('sms', 'SMS'), ('voice', 'Voice call')],
                                              'Verification method', default='sms', groups=ADMIN)
    wa_pending_name = fields.Char('Requested display name', readonly=True, copy=False, groups=ADMIN)
    wa_name_status = fields.Char('Name review', readonly=True, copy=False, groups=ADMIN)
    wa_new_name = fields.Char('New display name', copy=False, groups=ADMIN)
    wa_new_about = fields.Char('New about text', copy=False, groups=ADMIN)
    wa_new_address = fields.Char('New address', copy=False, groups=ADMIN)
    wa_new_description = fields.Text('New description', copy=False, groups=ADMIN)
    wa_new_vertical = fields.Char('New industry', copy=False, groups=ADMIN)
    wa_new_logo_url = fields.Char('New logo URL', copy=False, groups=ADMIN)
    wa_new_websites = fields.Text('New websites', copy=False, groups=ADMIN)
    wa_new_emails = fields.Text('New emails', copy=False, groups=ADMIN)
    wa_remove = fields.Boolean('Remove this sender from Twilio', copy=False, groups=ADMIN)
    wa_confirm_sid = fields.Char('Confirm sender SID', copy=False, groups=ADMIN)
    wa_review_preview = fields.Text('Sender review', readonly=True, copy=False, groups=ADMIN)
    wa_review_revision = fields.Char(readonly=True, copy=False, groups=ADMIN)
    wa_review_checked = fields.Datetime(readonly=True, copy=False, groups=ADMIN)
    wa_review_reviewer = fields.Many2one('res.users', readonly=True, copy=False, groups=ADMIN)
    wa_can_verify = fields.Boolean(compute='_compute_wa_can_verify', groups=ADMIN)

    connect_matches_sid = fields.Boolean(compute='_compute_connect_matches_sid', groups='connect.group_admin')

    @api.depends('sid', 'wa_owned_sid')
    def _compute_connect_matches_sid(self):
        for rec in self:
            rec.connect_matches_sid = rec.sid == rec.wa_owned_sid

    @api.depends('status', 'sid', 'no_sync', 'twilio_account_sid')
    def _compute_wa_can_verify(self):
        settings = self.env['connect.settings']
        enabled = settings.get_param('twilio_manage_wa_senders')
        account = settings.get_param('account_sid')
        for rec in self:
            rec.wa_can_verify = bool(enabled and not rec.no_sync and rec.status == 'PENDING_VERIFICATION'
                                     and rec.sid and rec.twilio_account_sid == account)

    @api.model_create_multi
    def create(self, vals_list):
        if (any(PROTECTED.intersection(vals) for vals in vals_list)
                or any('default_' + key in self.env.context for key in PROTECTED)):
            raise AccessError('Use the registration action to confirm a sender.')
        return super().create(vals_list)

    def write(self, vals):
        if PROTECTED.intersection(vals):
            raise AccessError('Refresh the sender to update its registration.')
        for rec in self.filtered('sid'):
            if any(key in vals and vals[key] != rec[key] for key in ('number', 'sid')):
                raise ValidationError('The phone and SID of a registered sender cannot be reassigned.')
            if rec.twilio_account_sid and vals.get('twilio_account_sid', rec.twilio_account_sid) != rec.twilio_account_sid:
                raise ValidationError('The sender belongs to another account.')
        if self.env.su or self.env.user.has_group(ADMIN):
            vals = dict(vals, **review_values(self, PREFIX, False, False))
        return super().write(vals)

    def _sender_client(self, *, change=False):
        self.ensure_one()
        require_admin(self)
        settings = self.env['connect.settings']
        account = account_sid(self.env)
        if (self.no_sync or not is_phone(self.number) or not valid_sid(account, 'AC')
                or self.twilio_account_sid and self.twilio_account_sid != account
                or self.sid and not valid_sid(self.sid, 'XE')):
            raise ValidationError('Select a synchronized WhatsApp number in the active Twilio account.')
        if change and not settings.get_param('twilio_manage_wa_senders'):
            raise UserError('Enable WhatsApp sender changes in Twilio settings first.')
        client = messaging_client(settings)
        if client.username != account:
            raise ValidationError('Use the account Auth Token to confirm WhatsApp sender ownership.')
        return client

    def _check_remote(self, row, sid=None):
        if (not row or not valid_sid(row.sid, 'XE') or sid and row.sid != sid
                or row.sender_id != 'whatsapp:' + self.number or not row.status):
            raise UserError('Check the WhatsApp sender in Twilio. The number, status or SID was not confirmed.')
        if self.wa_waba_id and _waba(row) and self.wa_waba_id != _waba(row):
            raise UserError('The WhatsApp Business Account has changed. Check the original registration.')
        return row

    def _sender_values(self, row, *, pending=None):
        # Never pass the configuration, validation code, token or full response to the ORM.
        values = self._prepare_vals_from_api({
            'sid': row.sid, 'sender_id': row.sender_id, 'status': row.status,
            'profile': row.profile, 'properties': row.properties, 'offline_reasons': row.offline_reasons,
        })
        values.update(twilio_account_sid=account_sid(self.env), wa_waba_id=_waba(row) or self.wa_waba_id,
                      wa_pending_name=row.pending_display_name or pending or False,
                      wa_name_status=row.pending_display_name_status or row.display_name_status or False)
        return values

    def _refresh_sender(self, client):
        if not self.sid:
            raise ValidationError('Select a registered sender.')
        row = request('WhatsApp sender', client.messaging.v2.channels_senders(self.sid).fetch)
        return self._check_remote(row, self.sid)

    def action_twilio_read_sender(self):
        client = self._sender_client()
        row = self._refresh_sender(client)
        values = self._sender_values(row)
        super().write(dict(values, **review_values(self, PREFIX, False, False)))
        return True

    def _profile_changes(self):
        updates = {}
        for key in PROFILE:
            value = (self['wa_new_' + key] or '').strip()
            if not value:
                continue
            if key == 'logo_url':
                validate_origin(value)
            if key in ('emails', 'websites'):
                value = _contacts(value, key)
            updates[key] = value
        return updates

    def _register_sender(self, client, profile):
        if (not profile.get('name') or not re.fullmatch(r'[0-9]{1,32}', self.wa_waba_id or '')
                or not self.wa_verification_method):
            raise ValidationError('Enter the existing WABA ID, display name and verification method.')
        catalog = client.messaging.v2.channels_senders
        senders = read_pages(catalog, 'registered senders', channel='whatsapp')
        rows = check_rows(senders, 'XE', client.username, 'WhatsApp sender', sender=True)
        if any(row.sender_id == 'whatsapp:' + self.number for row in rows):
            raise UserError('This number is already registered. Use the reviewed sender import to link it.')
        owners = {_waba(row) for row in rows if _waba(row)}
        if owners != {self.wa_waba_id}:
            raise ValidationError('Use the WABA of a confirmed sender. Register the first number in Twilio.')
        config = {'waba_id': self.wa_waba_id, 'verification_method': self.wa_verification_method}
        payload = JsonPayload(sender_id='whatsapp:' + self.number, configuration=config, profile=profile)
        method = 'SMS' if self.wa_verification_method == 'sms' else 'call'
        text = ('Register %s with WABA %s as %s. Twilio may send a verification %s. No webhooks will change.'
                % (self.number, self.wa_waba_id, profile['name'], method))

        def register():
            row = request('WhatsApp registration', catalog.create, messaging_v2_channels_sender_requests_create=payload)
            data = self._sender_values(self._check_remote(row))
            return dict(data, wa_owned_sid=row.sid)

        return text, payload, register

    def _remove_sender(self, client, row):
        settings = self.env['connect.settings']
        if (not settings.get_param('twilio_allow_wa_removal') or self.wa_owned_sid != self.sid
                or self.wa_confirm_sid != self.sid):
            raise ValidationError('Only a sender registered here can be removed. Enable removal and confirm its XE SID.')
        if self.is_default or self.voice_application or (row.configuration or {}).get('voice_application_sid'):
            raise UserError('Remove the default or voice application assignment first.')
        if (compat.search_count(self.env['connect.user'].sudo().with_context(active_test=False), [
                ('whatsapp_sender_id', '=', self.id)], limit=1)
                or compat.search_count(self.env[TEMPLATE].sudo(), [('sender_id', '=', self.id)], limit=1)
                or compat.search_count(self.env['connect.message'].sudo(), [
                    ('account_sid', '=', self.twilio_account_sid), ('from_number', '=', self.number),
                    ('message_type', '=', 'WhatsApp'), ('direction', '=', 'outgoing'),
                    ('status', 'in', ['unconfirmed', 'accepted', 'scheduled', 'queued', 'sending'])], limit=1)):
            raise UserError('Check assigned users, templates and pending WhatsApp messages before removal.')
        assigned = read_pages(client.messaging.v1.services, 'sender service', sender_sid_query=self.sid)
        if (check_rows(assigned, 'MG', client.username, 'service')
                or compat.search_count(self.env['connect.twilio.messaging.sender'].sudo(), [
                    ('sid', '=', self.sid), ('present', '=', True)], limit=1)):
            raise UserError('Remove the sender from its Messaging Service and refresh the pool first.')

        def remove():
            ref = client.messaging.v2.channels_senders(self.sid)
            if not request('WhatsApp sender removal', ref.delete):
                raise UserError('Twilio did not confirm sender removal. Refresh the registration.')
            return {'sid': False, 'wa_owned_sid': False, 'status': 'REMOVED', 'wa_pending_name': False,
                    'wa_name_status': False, 'wa_remove': False, 'wa_confirm_sid': False, 'no_sync': True}

        text = 'Permanently remove %s (%s) in Twilio. All applications using this sender will be affected.'
        return text % (self.number, self.sid), {}, remove

    def _sender_change(self):
        client = self._sender_client(change=True)
        before = (self.id, client.username, client.region, self.number, self.sid, self.wa_waba_id)
        if not self.sid:
            if self.wa_remove:
                raise ValidationError('Select a registered sender for removal.')
            text, payload, submit = self._register_sender(client, self._profile_changes())
            operation = 'register'
        else:
            row = self._refresh_sender(client)
            before += (_waba(row), row.status, row.profile, row.pending_display_name, row.pending_display_name_status,
                       revision(row.webhook, (row.configuration or {}).get('voice_application_sid')))
            if self.wa_remove:
                text, payload, submit = self._remove_sender(client, row)
                operation = 'remove'
            else:
                operation = 'profile'
                profile = self._profile_changes()
                if not profile:
                    raise ValidationError('Enter the profile fields to update.')
                payload = JsonPayload(profile=profile)
                text = 'Update %s (%s). Fields   %s' % (self.number, self.sid, ', '.join(sorted(profile)))
                if profile.get('name'):
                    text += '\nSubmit %s for Meta review. Keep the current name until approval.' % profile['name']

                def submit():
                    ref = client.messaging.v2.channels_senders(self.sid)
                    result = request('WhatsApp profile', ref.update, **{UPDATE: payload})
                    return self._sender_values(self._check_remote(result, self.sid), pending=profile.get('name'))

        return text, revision(before, operation, payload), operation, submit

    def action_twilio_review_sender(self):
        text, digest, _operation, _submit = self._sender_change()
        super().write(review_values(self, PREFIX, digest, text))
        return True

    def action_twilio_apply_sender(self):
        check_review(self, PREFIX)
        _text, digest, operation, submit = self._sender_change()
        if digest != self.wa_review_revision:
            raise UserError('The sender changed. Review the current state again.')
        data = paid_request(self.env, 'WhatsApp sender ' + operation, self.id, digest, submit)
        if operation == 'remove':
            notice = 'Twilio confirmed removal. The local record is ignored and its history is retained.'
        elif data.get('wa_name_status') == 'error':
            notice = 'The name was not confirmed. Refresh the sender. Other profile fields may have changed.'
        else:
            notice = 'Request accepted. Refresh the sender to check registration and display name status.'
        super().write(dict(data, **RESET, **review_values(self, PREFIX, False, notice)))
        return True

    def action_twilio_verify_sender(self, code):
        client = self._sender_client(change=True)
        if not isinstance(code, str) or not re.fullmatch(r'[0-9]{6}', code):
            raise ValidationError('Enter the six-digit verification code.')
        self.env.cr.execute(sql.SQL('SELECT id FROM {} WHERE id = %s FOR UPDATE').format(sql.Identifier(self._table)), [self.id])
        if not self.env.cr.fetchone() or self.status != 'PENDING_VERIFICATION' or self.wa_remove:
            raise ValidationError('Refresh a sender awaiting verification before entering the code.')
        row = self._refresh_sender(client)
        if row.status != 'PENDING_VERIFICATION':
            raise ValidationError('The sender is no longer waiting for a code. Refresh its status.')

        def verify():
            payload = JsonPayload(configuration={'verification_code': code})
            ref = client.messaging.v2.channels_senders(self.sid)
            result = request('WhatsApp verification', ref.update, **{UPDATE: payload})
            confirmed = self._check_remote(result, self.sid)
            if confirmed.status not in ('VERIFYING', 'CREATING', 'TWILIO_REVIEW', 'ONLINE'):
                raise UserError('Verification is unconfirmed. Refresh the sender before retrying.')
            return {'status': confirmed.status}

        # Retry bookkeeping contains only the binding and the safe response fields.
        data = paid_request(self.env, 'WhatsApp verification', self.id, self.sid, verify)
        super().write(dict(data, **review_values(self, PREFIX, False, False)))
        return True
