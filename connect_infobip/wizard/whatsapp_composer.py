# -*- coding: utf-8 -*-
import json
import re

from odoo import api, fields, models
from odoo.exceptions import ValidationError

from odoo.addons.connect.compat import sanitized_phone


class InfobipWhatsappComposer(models.TransientModel):
    _name = 'connect.infobip.whatsapp_composer'
    _description = 'Send WhatsApp Message (Infobip)'

    res_model = fields.Char('Related Model')
    res_id = fields.Integer('Related Record')
    whatsapp_sender_id = fields.Many2one(
        'connect.infobip.whatsapp_sender',
        string='Sender',
        required=True,
        domain="[('no_sync', '=', False)]"
    )
    phone = fields.Char(string='To', required=True)
    template_id = fields.Many2one(
        'connect.infobip.whatsapp_template', string='Template',
        domain="[('status', '=', 'APPROVED'), ('sender_id', '=', whatsapp_sender_id)]")
    template_variables = fields.Text(string='Template Variables (JSON)')
    body = fields.Text(string='Message')

    @api.model
    def default_get(self, fields_list):
        vals = super().default_get(fields_list)
        ctx = dict(self.env.context or {})
        res_model = ctx.get('active_model') or ctx.get('default_res_model')
        res_id = ctx.get('active_id') or ctx.get('default_res_id')
        vals.update({'res_model': res_model, 'res_id': res_id})
        Sender = self.env['connect.infobip.whatsapp_sender']
        reply_number = ctx.get('infobip_reply_number')
        if not reply_number and res_model == 'connect.message' and res_id:
            source = self.env[res_model].browse(res_id)
            if source.message_type == 'WhatsApp':
                reply_number = (source.to_number if source.direction == 'incoming'
                                else source.from_number)
        if reply_number:
            # A reply must leave from the number the customer wrote to. The
            # user picks another sender when that one is gone.
            sender = Sender.search(
                [('number', '=', reply_number)], limit=1)
        else:
            sender = Sender.get_default_sender(self.env.user)
        if sender:
            vals['whatsapp_sender_id'] = sender.id
        phone = ctx.get('default_phone')
        try:
            rec = self.env['res.partner']
            if res_model and res_id and res_model in self.env:
                rec = self.env[res_model].browse(res_id)
                if not phone:
                    phone = rec.phone_sanitized
            if phone:
                # A national number belongs to the country of the record. Only
                # contacts have _phone_format in Odoo 16.
                country = False
                for owner in (rec, 'partner_id' in rec and rec.partner_id):
                    if owner and 'country_id' in owner:
                        country = country or owner.country_id
                phone = sanitized_phone(
                    rec, phone, country or self.env.company.country_id) or phone
        except Exception:
            pass
        if phone:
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
            mapping = self.env[
                'connect.infobip.whatsapp_template']._variable_mapping(variables_json)
        except ValidationError:
            return template_body

        def repl(match):
            key = match.group(1).strip()
            return str(mapping.get(key, match.group(0)))
        return re.sub(r"{{\s*(\d+)\s*}}", repl, template_body)

    @api.onchange('whatsapp_sender_id')
    def _onchange_sender(self):
        if self.template_id and self.template_id.sender_id != self.whatsapp_sender_id:
            self.template_id = False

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
            parsed = {**self._extract_template_variables(self.template_id.body),
                      **(parsed or {})}
            self.template_variables = json.dumps(parsed)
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
                raise ValidationError(
                    'Fill in all template variables before sending.')
            kwargs['template_variables'] = values
            body_to_send = self._render_preview(self.template_id.body, json_text)
        self.whatsapp_sender_id.send_whatsapp(
            recipient=self.phone,
            body=body_to_send,
            res_model=self.res_model,
            res_id=self.res_id,
            **kwargs,
        )
        return {'type': 'ir.actions.act_window_close'}
