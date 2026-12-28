import uuid
# -*- coding: utf-8 -*-
from odoo.addons.connect import compat
import re

from odoo import SUPERUSER_ID, api, models, fields
from odoo.exceptions import UserError

from odoo.addons.connect.models.message import composer_numbers, composer_recipient

from ..models.message import MASS_SMS
from ..models.mms import LIMIT, MAX_BYTES, MAX_FILES
from ..models.contact_lookup import USER


class SendSMS(models.TransientModel):
    _inherit = 'sms.composer'

    outgoing_callerid = fields.Selection(selection='_list_all_numbers')

    telnyx_choose_sender = fields.Boolean(copy=False)

    @api.model
    def default_get(self, fields_list):
        values = super().default_get(fields_list)
        sender = values.get('outgoing_callerid')
        if sender and 'telnyx_choose_sender' in fields_list:
            try:
                provider = self.env['connect.settings']._get_message_provider()
            except UserError:
                return values
            if provider == 'telnyx' and sender not in dict(self._list_all_numbers()):
                values.update(outgoing_callerid=False, telnyx_choose_sender=True)
        return values

    def _get_records(self):
        records = super()._get_records()
        # Both native recipient computations and composer_recipient use this
        # recordset. Keep the operator's company for the actual sender.
        if (records and records._name == 'crm.lead' and len(records) == 1
                and self.comment_single_recipient and self.telnyx_can_attach
                and records.company_id and records.company_id in self.env.companies):
            return records.with_company(records.company_id)
        return records

    def _telnyx_recipient(self):
        """Read the edited number in the country of the document. Odoo does this itself from 17."""
        number = composer_recipient(self)
        record = self._get_records() if number and self.comment_single_recipient else False
        return record and compat.phone_number(record, self.recipient_single_number_itf) or number

    telnyx_uploads = fields.Many2many('ir.attachment', 'connect_telnyx_sms_upload_rel',
                                      'wizard_id', 'attachment_id', string='MMS files', copy=False)
    telnyx_submitted = fields.Boolean(readonly=True, copy=False)
    telnyx_mms_issue = fields.Char(compute='_compute_telnyx_issue')
    telnyx_text_warning = fields.Char(compute='_compute_telnyx_text_warning')
    telnyx_text_blocked = fields.Boolean(compute='_compute_telnyx_text_warning')
    telnyx_document_issue = fields.Char(compute='_compute_telnyx_document_issue')
    telnyx_can_attach = fields.Boolean(compute='_compute_telnyx_pool')
    telnyx_provider_missing = fields.Boolean(compute='_compute_telnyx_pool')
    telnyx_pool_available = fields.Boolean(compute='_compute_telnyx_pool')
    telnyx_pool = fields.Boolean('Use sticky sender pool')

    @api.depends('composition_mode', 'telnyx_can_attach', 'numbers', 'res_model', 'res_id')
    def _compute_sanitized_numbers(self):
        # A failed onchange can restore the old number. Keep invalid edits visible
        # and disable Send instead. Never pass an empty number to _phone_format,
        # which would fall back to the operator's own phone.
        keypad = self.filtered(lambda w: w.composition_mode == 'numbers' and w.telnyx_can_attach)
        super(SendSMS, self - keypad)._compute_sanitized_numbers()
        for wizard in keypad:
            value = (wizard.numbers or '').strip()
            wizard.sanitized_numbers = (
                compat.phone_number(self.env.user, value)
                if re.fullmatch(r'\+?[0-9(). -]+', value) else False)

    @api.depends('composition_mode', 'telnyx_can_attach', 'sanitized_numbers',
                 'recipient_single_number', 'recipient_single_number_itf')
    def _compute_recipient_single_valid(self):
        keypad = self.filtered(lambda w: w.composition_mode == 'numbers' and w.telnyx_can_attach)
        super(SendSMS, self - keypad)._compute_recipient_single_valid()
        for wizard in keypad:
            wizard.recipient_single_valid = bool(wizard.sanitized_numbers)

    @api.depends_context('uid', 'company')
    @api.depends('telnyx_can_attach', 'comment_single_recipient', 'res_model', 'res_id')
    def _compute_telnyx_document_issue(self):
        for wizard in self:
            wizard.telnyx_document_issue = (
                wizard.telnyx_can_attach and wizard.comment_single_recipient
                and self.env['connect.message']._telnyx_sms_issue(wizard.res_model, wizard.res_id))

    @api.depends_context('uid', 'company', 'allowed_company_ids')
    @api.depends('telnyx_can_attach', 'telnyx_provider_missing', 'comment_single_recipient', 'res_model', 'res_id',
                 'recipient_single_number_itf', 'recipient_single_number')
    def _compute_telnyx_text_warning(self):
        for wizard in self:
            wizard.telnyx_text_warning = False
            wizard.telnyx_text_blocked = False
            if not wizard.comment_single_recipient:
                continue
            if wizard.telnyx_provider_missing:
                wizard.telnyx_text_blocked = True
                wizard.telnyx_text_warning = (
                    'Choose a messaging provider for your account under Connect → Users before sending.')
                continue
            if not wizard.telnyx_can_attach:
                continue
            if not (wizard.recipient_single_number_itf or '').strip():
                wizard.telnyx_text_blocked = True
                wizard.telnyx_text_warning = 'Enter a recipient number. No message will be sent to a cleared number.'
                continue
            if wizard.res_model != 'res.partner' or not self.env.user.has_group(USER):
                continue
            contact = self.env['res.partner'].browse(wizard.res_id).exists()
            if (not contact or not compat.has_access(contact, 'read') or not contact.active
                    or contact.company_id and contact.company_id != self.env.company):
                continue
            recipient = wizard._telnyx_recipient()
            if not recipient:
                continue
            for column in ('phone', 'mobile'):
                if recipient == contact._lookup_number(column):
                    # Ordinary SMS and MMS use the default profile. Dedicated
                    # AI senders are rejected separately by the send path.
                    stopped = contact['telnyx_%s_sms_blocked' % column]
                    if stopped or contact['telnyx_%s_check' % column]:
                        wizard.telnyx_text_blocked = stopped
                        wizard.telnyx_text_warning = contact['telnyx_%s_advice' % column]
                    break
            else:
                wizard.telnyx_text_warning = (
                    'This number is not saved on the contact. Verify the destination before sending.')

    @api.depends_context('uid', 'company')
    def _compute_telnyx_pool(self):
        try:
            selected = self.env['connect.settings']._get_message_provider()
        except UserError:
            selected = False
        self.telnyx_provider_missing = not selected and self.env.user.has_group(USER)
        telnyx = selected == 'telnyx'
        profile = self.env['connect.telnyx.sms.profile']._current() if telnyx else False
        self.telnyx_can_attach = telnyx
        self.telnyx_pool_available = bool(profile and profile.offer_pool and profile._pool_ready())

    @api.depends_context('uid', 'company')
    @api.depends('telnyx_pool', 'telnyx_uploads', 'outgoing_callerid')
    def _compute_telnyx_issue(self):
        for wizard in self:
            wizard.telnyx_mms_issue = False
            if not wizard.telnyx_uploads:
                continue
            profile = self.env['connect.telnyx.sms.profile']._current()
            available = [n for n in (profile.snapshot or {}).get('attached', [])
                         if n['company'] == self.env.company.id and n['mms']]
            if not profile or not profile.enabled or profile.uncertain or not available:
                wizard.telnyx_mms_issue = 'No verified MMS sender for this company. Ask an administrator to review the SMS profile.'
            elif wizard.telnyx_pool:
                if not wizard.telnyx_pool_available or len(available) != profile.count_attached:
                    wizard.telnyx_mms_issue = 'Choose a specific MMS number. The pool cannot deliver these files.'
            elif wizard.outgoing_callerid not in {n['number'] for n in available}:
                wizard.telnyx_mms_issue = 'Select an MMS-capable number in From.'

    @api.model
    def _list_all_numbers(self):
        return composer_numbers(self, super(), 'telnyx', 'connect.telnyx.number')

    def _send_telnyx_attachments(self, recipient):
        self.ensure_one()
        compat.check_access(self, 'write')
        self.flush()
        self.env.cr.execute('SELECT id FROM sms_composer WHERE id=%s FOR UPDATE', [self.id])
        if not self.env.cr.fetchone():
            raise UserError('This composer has already been closed.')
        compat.invalidate_recordset(self)
        attachments = self.telnyx_uploads
        if self.create_uid != self.env.user or self.telnyx_submitted:
            raise UserError('Open a new message to send another MMS.')
        if not 1 <= len(attachments) <= MAX_FILES:
            raise UserError(LIMIT)
        compat.check_access(attachments, 'read')
        for file in attachments:
            if (file.type != 'binary' or file.public or file.create_uid != self.env.user
                    or file.res_field or file.res_model != self._name or file.res_id not in (False, self.id)):
                raise UserError('Upload your own files directly in this composer.')
        if sum(attachments.mapped('file_size')) > MAX_BYTES:
            raise UserError(LIMIT)
        self.env['connect.message']._queue_mms(
            recipient, self.outgoing_callerid, self.telnyx_pool, self.body,
            [(file.mimetype, file.raw) for file in attachments], self.res_model, self.res_id)
        self.write({'telnyx_submitted': True, 'telnyx_uploads': [(5, 0, 0)]})
        attachments.unlink()

    def action_send_sms(self):
        # A previous dialog can survive a change of the employee's provider.
        # Do this before another adapter can submit only the text.
        if (self.telnyx_uploads or self.telnyx_pool or self.telnyx_submitted) and (
                self.env['connect.settings']._get_message_provider() != 'telnyx'):
            raise UserError('This draft requires Telnyx. Check your messaging provider before sending.')
        return super().action_send_sms()

    @api.model_create_multi
    def create(self, vals_list):
        # SMS Marketing creates one transient per campaign as the system
        # user. Bind it before any installed adapter selects its provider.
        if self.env.uid == SUPERUSER_ID and len(vals_list) == 1 and 'mailing_id' in self._fields:
            vals = vals_list[0]
            if vals.get('mailing_id') and vals.get('composition_mode') == 'mass':
                campaign = self.env['mailing.mailing'].browse(vals['mailing_id'])
                owner = campaign.user_id or campaign.create_uid
                if self.env['connect.settings']._get_message_provider(user=owner) == 'telnyx':
                    if not owner.active or owner.id == SUPERUSER_ID:
                        raise UserError('Assign the campaign to an active employee before sending.')
                    self = self.with_user(owner).with_context(allowed_company_ids=[owner.company_id.id])
                    compat.check_access(campaign.with_env(self.env), 'read')
        return super().create(vals_list)

    def _prepare_mass_sms_values(self, records):
        values = super()._prepare_mass_sms_values(records)
        if self.env.context.get('telnyx_batch') is not MASS_SMS:
            return values
        profile = self.env['connect.telnyx.sms.profile']._current()
        if profile._private():
            raise UserError('Send individually with a private profile. The SMS queue stores the number and text.')
        consent = self.env['connect.telnyx.sms.consent']
        sid = profile._sid()
        messages = self.env['connect.message']
        default_sender = False
        if not self.telnyx_pool and not self.outgoing_callerid:
            default_sender = messages._telnyx_default_sms_sender()
        for record_id, item in values.items():
            if item['state'] == 'outgoing' and consent._send_blocked(item['number'], sid):
                item.update(state='canceled', failure_type='sms_optout')
            # Native Retry only changes the state. Keep exclusions on this route.
            item['telnyx_uuid'] = uuid.uuid4().hex
            item['telnyx_route'] = {
                'use_exclusion_list': self.mass_use_blacklist,
                'lists': self.mailing_id.contact_list_ids.ids if 'mailing_id' in self._fields else [],
                'composer': self.id,
                'mailing': self.mailing_id.id if 'mailing_id' in self._fields else False,
                'excluded': item['state'] != 'outgoing',
                'company': messages.env.company.id, 'sender': self.outgoing_callerid,
                'sender_user': messages.env.uid,
                'default_sender': default_sender, 'pool': self.telnyx_pool,
                'profile': sid, 'model': records._name, 'id': record_id,
            }
        return values

    def _prepare_mass_sms(self, records, sms_record_values):
        rows = super()._prepare_mass_sms(records, sms_record_values)
        if (rows and self.env.context.get('telnyx_batch') is MASS_SMS
                and self.env.context.get('telnyx_batch_notes')):
            notes = records._message_log_batch(**self._prepare_mass_log_values(records, sms_record_values))
            for row, note in zip(rows, notes):
                row.mail_message_id = note
        return rows

    def _action_send_sms(self):
        if self.env['connect.settings']._get_message_provider() != 'telnyx':
            return super()._action_send_sms()
        if self.telnyx_choose_sender and not self.outgoing_callerid and not self.telnyx_pool:
            raise UserError('The original SMS number is unavailable. Choose a sender.')
        self.env['connect.message']._check_composer_provider(self, 'telnyx')
        if self.telnyx_submitted:
            raise UserError('Open a new message to send another MMS.')
        comment_batch = self.composition_mode == 'comment' and not self.comment_single_recipient and self.res_ids
        if self.composition_mode == 'mass' or comment_batch:
            if self.telnyx_uploads:
                raise UserError('Send MMS attachments to one contact at a time.')
            compat.check_access(self.env['connect.message'], 'create')
            batch = self.with_context(telnyx_batch=MASS_SMS)
            if comment_batch:
                # Server actions pass res_ids and request a note even when mass_keep_log is off.
                # Odoo logs mass notes without their SMS before 18, so _prepare_mass_sms links them.
                batch.mass_keep_log = False
                return batch.with_context(telnyx_batch_notes=True)._action_send_sms_mass().mail_message_id
            return super(SendSMS, batch)._action_send_sms()
        if self.composition_mode == 'numbers':
            # The shared keypad edits numbers, not the document recipient.
            number = self.sanitized_numbers
        else:
            number = self._telnyx_recipient()
        if not number:
            raise UserError('Enter a valid recipient number before sending.')
        if self.telnyx_uploads:
            return self._send_telnyx_attachments(number)
        self.env['connect.message'].with_context(telnyx_single=self).send(
            number, self.body, self.res_id, self.res_model,
            None if self.telnyx_pool else self.outgoing_callerid, telnyx_pool=self.telnyx_pool)
