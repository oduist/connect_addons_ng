# -*- coding: utf-8 -*-
from odoo import api, fields, models
from odoo.exceptions import ValidationError

from ..models.rcs_content import VARIABLE
from ..models.twilio_api import require_us1
from ..models.whatsapp import address, is_bsuid, is_phone


class ConnectWhatsappComposer(models.TransientModel):
    _name = 'connect.whatsapp_composer'
    _description = 'Send WhatsApp Message'

    res_model = fields.Char('Related Model')
    res_id = fields.Integer('Related Record')
    whatsapp_sender_id = fields.Many2one(
        'connect.whatsapp_sender',
        string='Sender',
        required=True,
        domain="[('no_sync', '=', False), ('status', '=', 'ONLINE')]"
    )
    phone = fields.Char(string='To', required=True)
    content_template_id = fields.Many2one('connect.message_content_template', string='Template',
                                          domain="[('sid', '!=', False), '|', ('status', '=', 'approved'), '&', ('status', '=', 'unsubmitted'), '|', ('is_call_request', '=', True), ('is_contact_request', '=', True)]")
    content_variables = fields.Text(string='Content Variables (JSON)')
    body = fields.Text(string='Message')
    twilio_upload_ids = fields.Many2many('ir.attachment', 'connect_twilio_whatsapp_file_rel', 'composer', 'attachment',
                                         string='File', copy=False)
    twilio_can_upload = fields.Boolean(compute='_compute_twilio_options')
    twilio_request = fields.Boolean(compute='_compute_twilio_options')
    twilio_service_label = fields.Char('Messaging Service', compute='_compute_twilio_options')
    twilio_can_shorten = fields.Boolean(compute='_compute_twilio_options')
    twilio_shorten_urls = fields.Boolean(
        'Shorten links', copy=False,
        help='Use only with permission to track visits. Clicks appear here if reports are routed to Connect.')
    twilio_can_schedule = fields.Boolean(compute='_compute_twilio_options')
    twilio_send_at = fields.Datetime('Send at', copy=False)

    twilio_can_locate = fields.Boolean(compute='_compute_twilio_options')
    twilio_send_location = fields.Boolean('Share a location', copy=False)
    twilio_place_name = fields.Char('Place name', copy=False)
    twilio_latitude = fields.Char('Latitude', copy=False)
    twilio_longitude = fields.Char('Longitude', copy=False)
    twilio_location_label = fields.Char('Address or label', copy=False)

    @api.depends_context('company')
    @api.depends('content_template_id')
    def _compute_twilio_options(self):
        settings = self.env['connect.settings'].sudo()
        service = settings._delivery_service(True)
        self.twilio_can_shorten = bool(service and service.link_enabled and service._shortening_ready())
        self.twilio_service_label = service.friendly_name if service else False
        self.twilio_can_upload = settings.get_param('twilio_allow_uploads')
        self.twilio_can_locate = (settings.get_param('twilio_wa_locations')
                                  and settings.get_param('twilio_verify_requests'))
        for wizard in self:
            template = wizard.content_template_id
            wizard.twilio_request = template.is_contact_request or template.is_call_request
            wizard.twilio_can_schedule = bool((service or settings.get_param('twilio_message_service_sid'))
                                              and template.status == 'approved' and not wizard.twilio_request)

    @api.model
    def default_get(self, fields_list):
        require_us1(self.env, 'WhatsApp')
        vals = super().default_get(fields_list)
        ctx = dict(self.env.context or {})
        res_model = ctx.get('default_res_model', ctx.get('active_model'))
        res_id = ctx.get('default_res_id', ctx.get('active_id'))
        vals.update({'res_model': res_model, 'res_id': res_id})
        sender = self.env['connect.whatsapp_sender'].get_default_sender(self.env.user)
        if sender and not vals.get('whatsapp_sender_id'):
            vals['whatsapp_sender_id'] = sender.id
        phone = ctx.get('default_phone')
        try:
            if not phone and res_model and res_id and res_model in self.env:
                rec = self.env[res_model].browse(res_id)
                phone = rec.phone_sanitized
            phone = address(phone)
            if phone and not is_bsuid(phone) and not is_phone(phone) and not any(c.isalpha() for c in phone):
                phone = self.env['res.partner']._phone_format(number=phone, force_format='E164') or phone
        except Exception:
            pass
        if phone:
            vals['phone'] = phone
        return vals

    def _extract_template_variables(self, template_body):
        indices = VARIABLE.findall(template_body or "")
        seen = set()
        ordered_unique = []
        for idx in indices:
            if idx not in seen:
                seen.add(idx)
                ordered_unique.append(idx)
        return {i: "" for i in ordered_unique}

    @api.onchange('content_template_id')
    def _onchange_content_template(self):
        self.twilio_shorten_urls = False
        if not self.content_template_id or self.content_template_id.status != 'approved' or (
                self.content_template_id.is_call_request or self.content_template_id.is_contact_request):
            self.twilio_send_at = False
        if self.content_template_id:
            # The file field is hidden for a template, which cannot carry uploads.
            self.twilio_upload_ids = False
            tmpl_vars_json = (self.content_template_id.variables or '').strip()
            parsed = None
            if tmpl_vars_json:
                try:
                    import json
                    parsed = json.loads(tmpl_vars_json)
                    if not isinstance(parsed, dict):
                        parsed = None
                except Exception:
                    parsed = None
            if parsed is None:
                parsed = self._extract_template_variables(self.content_template_id._preview_body())
            try:
                import json
                self.content_variables = json.dumps(parsed) if parsed is not None else False
            except Exception:
                self.content_variables = str(parsed)
            self.body = self._render_preview(self.content_template_id._preview_body(), self.content_variables)
        else:
            self.content_variables = False
            # The first onchange also runs for a plain contact request draft.
            self.body = (self.env.context.get('default_body') if not self.env.context.get(
                'default_content_template_id') else False)

    def _render_preview(self, template_body, variables_json):
        if not template_body:
            return False
        mapping = {}
        try:
            import json
            mapping = json.loads(variables_json) if variables_json else {}
        except Exception:
            mapping = {}
        if not isinstance(mapping, dict):
            # The send path reports invalid variables. Do not fail in the preview.
            mapping = {}

        def repl(match):
            key = match.group(1).strip()
            return str(mapping.get(key, match.group(0)))
        return VARIABLE.sub(repl, template_body)

    @api.onchange('content_variables')
    def _onchange_content_variables(self):
        if self.content_template_id:
            self.body = self._render_preview(self.content_template_id._preview_body(), self.content_variables)

    def action_send_whatsapp(self):
        self.ensure_one()
        if not self.phone:
            raise ValidationError('Recipient number is required')
        kwargs = {}
        if self.twilio_send_location:
            if not self.twilio_can_locate:
                raise ValidationError('Enable location sharing and webhook verification for this company.')
            kwargs['location'] = {'latitude': self.twilio_latitude, 'longitude': self.twilio_longitude,
                                  'label': self.twilio_location_label}
        elif not self.content_template_id and not self.twilio_upload_ids and not (self.body and self.body.strip()):
            raise ValidationError('Message body is required')
        if self.twilio_upload_ids:
            kwargs['composer_id'] = self.id
        if self.twilio_shorten_urls:
            kwargs['shorten'] = True
        if self.twilio_send_at:
            kwargs['send_at'] = self.twilio_send_at
        body_to_send = self.twilio_place_name if self.twilio_send_location else self.body
        if self.content_template_id and not self.content_template_id.sid:
            raise ValidationError('Create the template in Twilio before sending.')
        if self.content_template_id:
            kwargs['content_sid'] = self.content_template_id.sid
            json_text = (self.content_variables or '').strip()
            if not json_text:
                tmpl_vars_json = (self.content_template_id.variables or '').strip()
                if tmpl_vars_json:
                    json_text = tmpl_vars_json
                else:
                    auto_vals = self._extract_template_variables(self.content_template_id._preview_body())
                    if auto_vals is not None:
                        import json
                        json_text = json.dumps(auto_vals)
            if json_text:
                kwargs['content_variables'] = json_text
            # Record the values Twilio receives, including the template defaults.
            body_to_send = self._render_preview(self.content_template_id._preview_body(), json_text)
        self.whatsapp_sender_id.send_whatsapp(
            recipient=self.phone,
            body=body_to_send,
            res_model=self.res_model,
            res_id=self.res_id,
            **kwargs,
        )
        return {'type': 'ir.actions.act_window_close'}
