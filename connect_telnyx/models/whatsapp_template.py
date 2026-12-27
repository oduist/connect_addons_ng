# -*- coding: utf-8 -*-
import json
import logging
import re

from odoo import models, fields, api
from odoo.exceptions import ValidationError

from odoo.addons.connect.models.settings import debug
from .settings import format_connect_response

logger = logging.getLogger(__name__)

TEMPLATE_SYNC = object()

WHATSAPP_CATEGORIES = [
    ('MARKETING', 'Marketing'),
    ('UTILITY', 'Utility'),
    ('AUTHENTICATION', 'Authentication'),
]

WHATSAPP_STATUSES = [
    ('unsubmitted', 'Unsubmitted'),
    ('PENDING', 'Pending'),
    ('APPROVED', 'Approved'),
    ('REJECTED', 'Rejected'),
    ('PAUSED', 'Paused'),
    ('DISABLED', 'Disabled'),
]


def template_status(value):
    """Map Meta states without a local equivalent to one that cannot be sent."""
    if not value or value == 'IN_APPEAL':
        return 'PENDING'
    return value if value in dict(WHATSAPP_STATUSES) else 'DISABLED'


class TelnyxWhatsappTemplate(models.Model):
    """WhatsApp message templates (Meta approval flow via Telnyx).

    Mirrors the Twilio connect.message_content_template shape (ADR-033).
    """
    _name = 'connect.telnyx.whatsapp_template'
    _description = 'Telnyx WhatsApp Template'
    _rec_name = 'name'
    _order = 'name'

    name = fields.Char(required=True, copy=True,  # The default "(copy)" suffix is not a valid template name.
        help='Template name (lowercase, digits and underscores).')
    language = fields.Char(required=True, default='en',
        help='Template language code, e.g. en, en_US, es.')
    category = fields.Selection(selection=WHATSAPP_CATEGORIES, required=True, default='UTILITY')
    body = fields.Text(string='Body',
        help='Template body. Use {{1}}, {{2}}, ... for variables.')
    variables = fields.Text(string='Variables',
        help='JSON mapping like {"1": "Sample value"} used as the preview/default values.')
    components = fields.Text(copy=False, string='Components (JSON)', readonly=True,
        help='Raw template components as returned by Telnyx.')
    waba_id = fields.Char(string='Business Account ID')
    telnyx_id = fields.Char(string='Telnyx ID', copy=False, readonly=True, index=True)
    template_id = fields.Char(string='Meta Template ID', copy=False, readonly=True)
    status = fields.Selection(selection=WHATSAPP_STATUSES, copy=False, default='unsubmitted', required=True, readonly=True)
    rejection_reason = fields.Char(copy=False, readonly=True)
    display_status = fields.Html(compute='_compute_display_status', sanitize=False)

    def write(self, vals):
        protected = {'name', 'language', 'category', 'waba_id', 'body', 'components'}
        if self.env.context.get('telnyx_template_sync') is not TEMPLATE_SYNC and protected.intersection(vals):
            for template in self:
                if (template.telnyx_id or template.status == 'APPROVED') and any(
                        template[key] != vals[key] for key in protected.intersection(vals)):
                    raise ValidationError('Create a new template or sync the approved version from Telnyx.')
        return super().write(vals)

    @api.constrains('variables')
    def _check_variables_json(self):
        for rec in self:
            if not rec.variables:
                continue
            rec._variable_mapping(rec.variables)

    @api.model
    def _variable_mapping(self, variables_json):
        try:
            mapping = json.loads(variables_json) if variables_json else {}
        except (ValueError, TypeError):
            mapping = None
        if not isinstance(mapping, dict):
            raise ValidationError('Variables must be a JSON object like {"1": "value"}.')
        return mapping

    @api.constrains('name')
    def _check_name(self):
        for rec in self:
            if rec.name and not re.match(r'^[a-z0-9_]+$', rec.name):
                raise ValidationError(
                    'Template name must contain only lowercase letters, digits and underscores.')

    @api.depends('status')
    def _compute_display_status(self):
        colors = {
            'APPROVED': 'green',
            'REJECTED': 'red',
            'PAUSED': 'orange',
            'DISABLED': 'red',
            'PENDING': 'orange',
            'unsubmitted': 'gray',
        }
        for rec in self:
            color = colors.get(rec.status, 'gray')
            rec.display_status = '<span style="color: {}">{}</span>'.format(
                color, rec.status)

    def _as_message_template(self, variables=None):
        """Build the messages.send_whatsapp template payload."""
        self.ensure_one()
        template = {
            'name': self.name,
            'language': {'code': self.language},
        }
        values = list(variables) if variables else []
        if values:
            template['components'] = [{
                'type': 'body',
                'parameters': [
                    {'type': 'text', 'text': str(v)} for v in values
                ],
            }]
        return template

    def _ordered_variable_values(self, variables_json):
        """Return body parameter values ordered by the {{n}} index."""
        self.ensure_one()
        mapping = self._variable_mapping(variables_json)
        indices = set(re.findall(r"{{\s*(\d+)\s*}}", self.body or ''))
        return [mapping.get(idx, '') for idx in sorted(indices, key=int)]

    def create_in_telnyx(self):
        """Submit the template for Meta approval via Telnyx."""
        self.ensure_one()
        self.env['connect.settings']._telnyx_require_admin()
        self.check_access('write')
        if self.telnyx_id:
            raise ValidationError('This template is already submitted!')
        if not self.body:
            raise ValidationError('Template body is required!')
        waba_id = self.waba_id
        if not waba_id:
            sender = self.env['connect.telnyx.whatsapp_sender'].search(
                [('waba_id', '!=', False)], limit=1)
            waba_id = sender.waba_id
        if not waba_id:
            raise ValidationError(
                'No WhatsApp Business Account found. Sync WhatsApp senders first '
                'or set the Business Account ID on the template.')
        components = [{'type': 'BODY', 'text': self.body}]
        sample_values = self._ordered_variable_values(self.variables)
        if any(value is None or not str(value).strip() for value in sample_values):
            raise ValidationError('Enter a sample value for every template variable before submitting.')
        if sample_values:
            components[0]['example'] = {'body_text': [[str(value) for value in sample_values]]}
        try:
            # Called through the settings helper: the SDK WhatsApp
            # resources double the /v2 path segment (see sender sync).
            response = self.env['connect.settings']._telnyx_api_request(
                'POST', 'whatsapp/message_templates',
                payload={
                    'name': self.name,
                    'language': self.language,
                    'category': self.category,
                    'waba_id': waba_id,
                    'components': components,
                },
            )
        except Exception as e:
            raise ValidationError('Template submit error: {}'.format(
                format_connect_response(e)))
        data = response.get('data', response) if isinstance(response, dict) else None
        account = data.get('whatsapp_business_account') if isinstance(data, dict) else None
        if (not isinstance(data, dict) or response.get('errors') or data.get('errors')
                or not isinstance(data.get('id'), str) or not data['id'].strip()
                or (account is not None and (not isinstance(account, dict) or account.get('id', waba_id) != waba_id))
                or data.get('name', self.name) != self.name or data.get('language', self.language) != self.language):
            raise ValidationError('Template submission unconfirmed. Sync templates in Telnyx before retrying.')
        if 'components' in data and self._template_body_from_components(data['components']) != self.body:
            raise ValidationError('Template text not confirmed. Sync the template before using it.')
        self.write({
            'telnyx_id': data['id'],
            'template_id': data.get('template_id', False),
            'status': template_status(data.get('status')),
            'waba_id': waba_id,
        })
        self.env['connect.settings'].connect_notify(
            'Template {} submitted for approval'.format(self.name))
        return True

    @api.model
    def _template_body_from_components(self, components):
        for component in components or []:
            if (component.get('type') or '').upper() == 'BODY':
                return component.get('text')
        return False

    @api.model
    def sync(self):
        settings = self.env['connect.settings']
        settings._telnyx_require_admin()
        items = settings._telnyx_inventory('whatsapp/message_templates')
        for telnyx_id, item in items.items():
            components = [
                c if isinstance(c, dict) else dict(c)
                for c in (item.get('components') or [])
            ]
            waba = item.get('whatsapp_business_account') or {}
            vals = {
                'telnyx_id': telnyx_id,
                'template_id': item.get('template_id'),
                'name': item.get('name'),
                'language': item.get('language'),
                'status': template_status(item.get('status')),
                'rejection_reason': item.get('rejection_reason'),
                'components': json.dumps(components, default=str),
                'waba_id': waba.get('id') if waba else False,
            }
            if item.get('category') in dict(WHATSAPP_CATEGORIES):
                vals['category'] = item['category']
            body = self._template_body_from_components(components)
            if body:
                vals['body'] = body
            rec = self.search([('telnyx_id', '=', telnyx_id)])
            if not body and not rec:
                continue
            if not rec and vals['waba_id']:
                rec = self.search([
                    ('telnyx_id', '=', False),
                    ('waba_id', '=', vals['waba_id']),
                    ('name', '=', item.get('name')),
                    ('language', '=', item.get('language'))], limit=2)
                if len(rec) > 1:
                    rec = self.browse()
            if rec:
                rec.with_context(telnyx_template_sync=TEMPLATE_SYNC).write(vals)
                debug(self, 'Updated WhatsApp template {}'.format(vals['name']))
            else:
                self.create([vals])
                debug(self, 'Created WhatsApp template {}'.format(vals['name']))
        # Drop local copies of templates removed in Telnyx (submitted ones only)
        missing = self.search([
            ('telnyx_id', '!=', False),
            ('telnyx_id', 'not in', list(items))])
        if missing:
            debug(self, 'Removing missing WhatsApp templates: {}'.format(
                ', '.join(missing.mapped('name'))))
            missing.unlink()

    def action_sync(self):
        self.sync()
        return True
