# -*- coding: utf-8 -*-
from odoo.addons.connect import compat
import json
import re

from odoo import api, fields, models, tools
from odoo.exceptions import AccessError, UserError, ValidationError

from ..models.utils import has_errors
from ..models.ai_messaging import identifier


class TelnyxWhatsappComposer(models.TransientModel):
    _name = 'connect.telnyx.whatsapp_composer'
    _description = 'Send WhatsApp Message (Telnyx)'

    res_model = fields.Char('Related Model')
    res_id = fields.Integer('Related Record')
    whatsapp_sender_id = fields.Many2one(
        'connect.telnyx.whatsapp_sender',
        string='Sender',
        required=True,
        domain="[('no_sync', '=', False)]"
    )
    phone = fields.Char(string='To', required=True)
    # A removed template must invalidate its preview, even without a UI onchange.
    template_id = fields.Many2one('connect.telnyx.whatsapp_template', string='Template', ondelete='cascade',
                                  domain="[('status', '=', 'APPROVED')]")
    template_variables = fields.Text(string='Template Variables (JSON)')
    body = fields.Text(string='Message')
    choose_sender = fields.Boolean(readonly=True, copy=False)
    document_issue = fields.Char(compute='_compute_document_issue')

    @api.depends_context('uid')
    @api.depends('res_model', 'res_id')
    def _compute_document_issue(self):
        for wizard in self:
            wizard.document_issue = self.env['connect.message']._telnyx_document_issue(
                wizard.res_model, wizard.res_id)

    @api.model
    def default_get(self, fields_list):
        vals = super().default_get(fields_list)
        ctx = dict(self.env.context or {})
        res_model = ctx.get('active_model') or ctx.get('default_res_model')
        res_id = ctx.get('active_id') or ctx.get('default_res_id')
        vals.update({'res_model': res_model, 'res_id': res_id})
        if not vals.get('ai_profile_id'):
            sender_id = self.env['mail.message']._telnyx_reply_sender_id('WhatsApp')
            if sender_id is not None:
                vals.update(whatsapp_sender_id=sender_id, choose_sender=not sender_id)
            else:
                sender = self.env['connect.telnyx.whatsapp_sender'].get_default_sender(self.env.user)
                if sender:
                    vals['whatsapp_sender_id'] = sender.id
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
                phone = compat.phone_number(rec, phone, country)
        except (AccessError, ValidationError):
            raise
        except (AttributeError, ValueError):
            phone = False
        if ctx.get('default_phone') or phone:
            vals['phone'] = phone
        return vals

    def _extract_template_variables(self, template_body):
        indices = re.findall(r"{{\s*(\d+)\s*}}", template_body or "")
        seen = set()
        ordered_unique = []
        for idx in indices:
            if idx not in seen:
                seen.add(idx)
                ordered_unique.append(idx)
        return {i: "" for i in ordered_unique}

    def _render_preview(self, template_body, variables_json):
        if not template_body:
            return False
        try:
            mapping = self.env['connect.telnyx.whatsapp_template']._variable_mapping(variables_json)
        except ValidationError:
            return template_body

        def repl(match):
            key = match.group(1).strip()
            return str(mapping.get(key, match.group(0)))
        return re.sub(r"{{\s*(\d+)\s*}}", repl, template_body)

    @api.onchange('template_id')
    def _onchange_template(self):
        if self.template_id:
            tmpl_vars_json = (self.template_id.variables or '').strip()
            parsed = None
            if tmpl_vars_json:
                try:
                    parsed = json.loads(tmpl_vars_json)
                    if not isinstance(parsed, dict):
                        parsed = None
                except Exception:
                    parsed = None
            # Show every placeholder, including those without a saved default.
            parsed = {**self._extract_template_variables(self.template_id.body), **(parsed or {})}
            try:
                self.template_variables = json.dumps(parsed) if parsed is not None else False
            except Exception:
                self.template_variables = str(parsed)
            self.body = self._render_preview(self.template_id.body, self.template_variables)
        else:
            self.template_variables = False
            self.body = False

    @api.onchange('template_variables')
    def _onchange_template_variables(self):
        if self.template_id:
            self.body = self._render_preview(self.template_id.body, self.template_variables)

    def action_send_whatsapp(self):
        self.ensure_one()
        if not self.exists():
            raise UserError('Reopen the WhatsApp composer and select a current template or write a new message.')
        compat.check_access(self, 'write')
        if self.sudo().ai_profile_id:
            raise UserError('Use Start WhatsApp with AI for this request.')
        if not self.phone:
            raise ValidationError('Recipient number is required')
        if not self.template_id and not (self.body and self.body.strip()):
            raise ValidationError('Message body is required')
        kwargs = {}
        body_to_send = self.body
        if self.template_id:
            kwargs['template'] = self.template_id
            json_text = (self.template_variables or '').strip()
            values = self.template_id._ordered_variable_values(json_text)
            if any(value is None or not str(value).strip() for value in values):
                raise ValidationError('Fill in all template variables before sending.')
            kwargs['template_variables'] = values
            body_to_send = self._render_preview(self.template_id.body, json_text)
            if self.body != body_to_send:
                raise ValidationError('The WhatsApp template changed. Refresh the preview before sending.')
        self.whatsapp_sender_id.with_context(telnyx_single=self).send_whatsapp(
            recipient=self.phone,
            body=body_to_send,
            res_model=self.res_model,
            res_id=self.res_id,
            **kwargs,
        )
        return {'type': 'ir.actions.act_window_close'}

    ai_profile_id = fields.Many2one('connect.telnyx.ai.messaging', readonly=True, groups='connect.group_admin')
    ai_opt_in = fields.Boolean('The customer agreed to WhatsApp contact', groups='connect.group_admin')

    @api.onchange('phone', 'whatsapp_sender_id', 'ai_profile_id')
    def _onchange_ai_destination(self):
        if self.env.user.has_group('connect.group_admin'):
            self.ai_opt_in = False

    def write(self, vals):
        if ('ai_opt_in' not in vals and {'phone', 'whatsapp_sender_id', 'ai_profile_id'}.intersection(vals)
                and (self.env.su or self.env.user.has_group('connect.group_admin'))):
            for wizard in self.filtered('ai_opt_in'):
                if (vals.get('phone', wizard.phone) != wizard.phone
                        or vals.get('whatsapp_sender_id', wizard.whatsapp_sender_id.id) != wizard.whatsapp_sender_id.id
                        or vals.get('ai_profile_id', wizard.ai_profile_id.id) != wizard.ai_profile_id.id):
                    super(TelnyxWhatsappComposer, wizard).write({'ai_opt_in': False})
        return super().write(vals)

    def action_start_assistant(self):
        """One native template submission. Never forward the admin's instructions as the message."""
        self.ensure_one()
        compat.check_access(self, 'write')
        if not self.env.su and not self.env.user.has_group('connect.group_admin'):
            raise AccessError('Only a Connect administrator can start an assistant conversation.')
        self.flush()
        self.env.cr.execute('SELECT id FROM connect_telnyx_whatsapp_composer WHERE id=%s FOR UPDATE', [self.id])
        if not self.env.cr.fetchone():
            raise UserError('Reopen the WhatsApp composer.')
        compat.invalidate_recordset(self)
        compat.check_access(self, 'write')
        profile = self.ai_profile_id
        sender = self.whatsapp_sender_id
        if not profile or not self.ai_opt_in or sender != profile.whatsapp_id or self.template_id:
            raise UserError('Use the configured WhatsApp sender and confirm customer permission.')
        settings = profile._admin()
        customer = (self.phone or '').strip()
        instructions = (self.body or '').strip()
        if (not re.fullmatch(r'\+[1-9][0-9]{7,14}', customer) or customer == sender.number
                or not 1 <= len(instructions) <= 1500):
            raise ValidationError('Enter a customer number in E.164 format and up to 1500 characters of instructions.')
        key = tools.hmac(self.sudo().env, 'connect.telnyx.whatsapp.start', (self.id, self.create_uid.id))
        messages = self.env['connect.message'].sudo()
        if compat.search_count(messages, [('telnyx_whatsapp_request', '=', key)], limit=1):
            raise UserError('This request has a receipt. Check Messages before starting another chat.')
        plan = profile._active_channel(settings, 'whatsapp')
        if not plan['template'] or not compat.search_count(self.env['connect.telnyx.whatsapp_template'], [
                ('waba_id', '=', sender.waba_id), ('status', '=', 'APPROVED'),
                ('telnyx_id', '!=', False)], limit=1):
            raise UserError('Attach the WhatsApp template tool and sync an approved template for this account.')
        receipt_id = messages._reserve_chat_receipt(profile.company_id.id, {
            'message_type': 'WhatsApp', 'from_number': sender.number, 'to_number': customer,
            'sender_user': self.env.uid, 'status': 'unconfirmed', 'body': 'AI-selected WhatsApp template',
            'telnyx_whatsapp_company': profile.company_id.id,
            'telnyx_whatsapp_request': key, 'telnyx_whatsapp_assistant': plan['assistant'],
        })
        try:
            response = settings._telnyx_api_request(
                'POST', 'ai/assistants/%s/chat/whatsapp' % plan['assistant'],
                payload={'from': sender.number, 'to': customer, 'content': instructions,
                         'conversation_metadata': {'odoo_request': key}}, idempotency_key=key)
            item = response.get('data', response) if isinstance(response, dict) else {}
            if (not isinstance(item, dict) or has_errors(response)):
                raise UserError('Unconfirmed WhatsApp receipt.')
            message_sid = identifier(item.get('message_id'))
            conversation = identifier(item.get('conversation_id'))
            messages._confirm_chat_receipt(
                profile.company_id.id, receipt_id, key, message_sid, conversation=conversation,
                profile=profile.profile_sid)
        except UserError:
            return {'type': 'ir.actions.client', 'tag': 'display_notification', 'params': {
                'title': 'WhatsApp delivery unconfirmed', 'type': 'warning', 'sticky': True,
                'message': 'Check Telnyx and the receipt in Messages before contacting this customer again.',
                'next': {'type': 'ir.actions.act_window_close'},
            }}
        return {'type': 'ir.actions.act_window_close'}
