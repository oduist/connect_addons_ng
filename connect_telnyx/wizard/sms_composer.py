# -*- coding: utf-8 -*-
import re
from odoo import api, models, fields, release
from odoo.exceptions import UserError

from ..models.mms import LIMIT, MAX_BYTES, MAX_FILES


class SendSMS(models.TransientModel):
    _inherit = 'sms.composer'

    outgoing_callerid = fields.Selection(selection='_list_all_numbers')

    telnyx_uploads = fields.Many2many('ir.attachment', 'connect_telnyx_sms_upload_rel',
                                      'wizard_id', 'attachment_id', string='MMS files', copy=False)
    telnyx_submitted = fields.Boolean(readonly=True, copy=False)
    telnyx_mms_issue = fields.Char(compute='_compute_telnyx_issue')
    telnyx_can_attach = fields.Boolean(compute='_compute_telnyx_pool')
    telnyx_pool_available = fields.Boolean(compute='_compute_telnyx_pool')
    telnyx_pool = fields.Boolean('Use sticky sender pool')

    @api.depends_context('uid', 'company')
    def _compute_telnyx_pool(self):
        try:
            telnyx = self.env['connect.settings']._get_message_provider() == 'telnyx'
        except UserError:
            telnyx = False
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
        self._cr.execute(
            "SELECT phone_number, COALESCE(phone_number, phone_number) "
            "FROM connect_telnyx_number ORDER BY 2"
        )
        return self._cr.fetchall()

    def _send_telnyx_attachments(self, recipient):
        self.ensure_one()
        self.check_access('write')
        self.flush_recordset()
        self.env.cr.execute('SELECT id FROM sms_composer WHERE id=%s FOR UPDATE', [self.id])
        if not self.env.cr.fetchone():
            raise UserError('This composer has already been closed.')
        self.invalidate_recordset()
        attachments = self.telnyx_uploads
        if self.create_uid != self.env.user or self.telnyx_submitted:
            raise UserError('Open a new message to send another MMS.')
        if not 1 <= len(attachments) <= MAX_FILES:
            raise UserError(LIMIT)
        attachments.check_access('read')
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

    def _action_send_sms(self):
        if self.env['connect.settings']._get_message_provider() != 'telnyx':
            if self.telnyx_uploads:
                raise UserError('Telnyx MMS files cannot be sent by another provider.')
            return super()._action_send_sms()
        if self.telnyx_submitted:
            raise UserError('Open a new message to send another MMS.')
        number = self.recipient_single_number or self.recipient_single_number_itf
        if release.version_info[0] < 17:
            number = re.sub(r"[^\d+]+", "", number)
        else:
            number = self._phone_format(number=number)
        if self.telnyx_uploads:
            return self._send_telnyx_attachments(number)
        self.env['connect.message'].send(
            number, self.body, self.res_id, self.res_model,
            None if self.telnyx_pool else self.outgoing_callerid, telnyx_pool=self.telnyx_pool)
