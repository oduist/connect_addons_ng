# -*- coding: utf-8 -*-
from odoo.addons.connect.compat import check_access, sanitized_phone
from odoo import api, fields, models
from odoo.exceptions import AccessError, ValidationError


class TelnyxRcsComposer(models.TransientModel):
    _name = 'connect.telnyx.rcs_composer'
    _description = 'Send RCS Message (Telnyx)'

    res_model = fields.Char('Related Model')
    res_id = fields.Integer('Related Record')
    rcs_agent_id = fields.Many2one(
        'connect.telnyx.rcs_agent',
        string='Agent',
        required=True,
        domain="[('enabled', '=', True)]"
    )
    phone = fields.Char(string='To', required=True)
    body = fields.Text(string='Message')
    choose_sender = fields.Boolean(readonly=True, copy=False)
    document_issue = fields.Char(compute='_compute_document_issue')
    sms_fallback = fields.Boolean(
        string='SMS Fallback', default=True,
        help='Deliver the message as SMS when the recipient is not RCS-capable.')
    sms_fallback_from = fields.Char(
        string='Fallback From',
        help='E.164 sender used for the SMS fallback.')

    capability = fields.Selection([
        ('card', 'Standalone RCS cards'), ('text', 'RCS text for this message'),
        ('sms', 'No RCS for this agent'), ('unknown', 'Could not verify'),
    ], string='Device support', readonly=True, copy=False)
    checked_at = fields.Datetime('Checked at', readonly=True, copy=False)

    @api.depends_context('uid')
    @api.depends('res_model', 'res_id')
    def _compute_document_issue(self):
        for wizard in self:
            wizard.document_issue = self.env['connect.message']._telnyx_document_issue(
                wizard.res_model, wizard.res_id, require_write=True)

    @api.onchange('phone', 'rcs_agent_id')
    def _onchange_device(self):
        self.capability = False
        self.checked_at = False

    def write(self, vals):
        if {'checked_at', 'capability'}.intersection(vals):
            raise ValidationError('Use Check Device to update RCS capabilities.')
        if {'rcs_agent_id', 'phone'}.intersection(vals):
            vals = dict(vals, capability=False, checked_at=False)
        return super().write(vals)

    @api.model_create_multi
    def create(self, vals_list):
        return super().create([dict(vals, checked_at=False, capability=False) for vals in vals_list])

    def _device_mode(self):
        return self.rcs_agent_id._device_mode(self.phone)

    def action_check_device(self):
        self.ensure_one()
        check_access(self, 'write')
        mode = self._device_mode()
        super().write({'capability': mode, 'checked_at': fields.Datetime.now()})
        return {'type': 'ir.actions.act_window', 'name': 'Send RCS message',
                'res_model': self._name, 'view_mode': 'form', 'target': 'new',
                'res_id': self.id, 'views': [(False, 'form')]}

    @api.model
    def default_get(self, fields_list):
        vals = super().default_get(fields_list)
        ctx = dict(self.env.context or {})
        res_model = ctx.get('active_model') or ctx.get('default_res_model')
        res_id = ctx.get('active_id') or ctx.get('default_res_id')
        vals.update({'res_model': res_model, 'res_id': res_id})
        agent_id = self.env['mail.message']._telnyx_reply_sender_id('RCS')
        if agent_id is not None:
            vals.update(rcs_agent_id=agent_id, choose_sender=not agent_id)
        else:
            agent = self.env['connect.telnyx.rcs_agent'].get_default_agent()
            if agent:
                vals['rcs_agent_id'] = agent.id
        default_callerid = self.env['connect.telnyx.outgoing_callerid'].search(
            [('is_default', '=', True)], limit=1)
        if default_callerid:
            vals['sms_fallback_from'] = default_callerid.number
        phone = ctx.get('default_phone')
        try:
            # The phone widget passes the clicked field, which may be a national mobile number.
            rec = self.env['res.partner']
            if res_model and res_id and res_model in self.env:
                rec = self.env[res_model].browse(res_id)
                if not phone:
                    phone = rec.phone_sanitized
            if phone:
                country = self.env['connect.user']._telnyx_document_country(rec, phone)
                phone = sanitized_phone(rec, phone, country) or False
        except (AccessError, ValidationError):
            raise
        except (AttributeError, ValueError):
            phone = False
        if ctx.get('default_phone') or phone:
            vals['phone'] = phone
        return vals

    def action_send_rcs(self):
        self.ensure_one()
        check_access(self, 'write')
        if not self.phone:
            raise ValidationError('Recipient number is required')
        if not (self.body or '').strip():
            raise ValidationError('Message body is required.')
        if self.sms_fallback and not (self.sms_fallback_from or '').strip():
            raise ValidationError(
                'Set the fallback sender number or disable the SMS fallback.')
        self.rcs_agent_id.with_context(telnyx_single=self).send_rcs(
            recipient=self.phone,
            body=self.body,
            res_model=self.res_model,
            res_id=self.res_id,
            sms_fallback_from=self.sms_fallback_from if self.sms_fallback else None,
        )
        return {'type': 'ir.actions.act_window_close'}
