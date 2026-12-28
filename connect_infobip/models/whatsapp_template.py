# -*- coding: utf-8 -*-
import json
import logging
import re

from odoo import models, fields, api
from odoo.exceptions import ValidationError

from odoo.addons.connect.models.settings import debug

logger = logging.getLogger(__name__)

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


class InfobipWhatsappTemplate(models.Model):
    """WhatsApp message templates (Meta approval flow via Infobip).

    Mirrors the Twilio/Telnyx template shape (ADR-033). Unlike Telnyx,
    Infobip scopes templates per sender: the API path embeds the sender
    number, so sender_id is required (ADR-036).
    """
    _name = 'connect.infobip.whatsapp_template'
    _description = 'Infobip WhatsApp Template'
    _rec_name = 'name'
    _order = 'name'

    name = fields.Char(required=True, help='Template name (lowercase, digits and underscores).')
    language = fields.Char(required=True, default='en',
        help='Template language code, e.g. en, en_US, es.')
    category = fields.Selection(selection=WHATSAPP_CATEGORIES, required=True, default='UTILITY')
    sender_id = fields.Many2one(
        'connect.infobip.whatsapp_sender', string='Sender', required=True,
        ondelete='cascade')
    body = fields.Text(string='Body',
        help='Template body. Use {{1}}, {{2}}, ... for variables.')
    variables = fields.Text(string='Variables',
        help='JSON mapping like {"1": "Sample value"} used as the preview/default values.')
    structure = fields.Text(string='Structure (JSON)', readonly=True, copy=False,
        help='Raw template structure as returned by Infobip.')
    infobip_id = fields.Char(string='Infobip ID', readonly=True, index=True, copy=False)
    status = fields.Selection(
        selection=WHATSAPP_STATUSES, default='unsubmitted', required=True,
        readonly=True, copy=False)
    rejection_reason = fields.Char(readonly=True, copy=False)
    display_status = fields.Html(compute='_compute_display_status', sanitize=False)

    @api.constrains('variables')
    def _check_variables_json(self):
        for rec in self:
            rec._variable_mapping(rec.variables)

    @api.model
    def _variable_mapping(self, variables_json):
        try:
            mapping = json.loads(variables_json) if variables_json else {}
        except (ValueError, TypeError):
            mapping = None
        if not isinstance(mapping, dict):
            raise ValidationError(
                'Variables must be a JSON object like {"1": "value"}.')
        return mapping

    @api.model
    def _template_status(self, status):
        """Infobip has review states this selection does not list."""
        return status if status in dict(WHATSAPP_STATUSES) else 'PENDING'

    @api.constrains('name')
    def _check_name(self):
        for rec in self:
            if rec.name and not re.match(r'^[a-z0-9_]+$', rec.name):
                raise ValidationError(
                    'Template name must contain only lowercase letters, digits and underscores.')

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

    def _as_message_content(self, variables=None):
        """Build the /whatsapp/1/message/template content payload."""
        self.ensure_one()
        values = [str(v) for v in (variables or [])]
        return {
            'templateName': self.name,
            'templateData': {'body': {'placeholders': values}},
            'language': self.language,
        }

    def _ordered_variable_values(self, variables_json):
        """Return body parameter values ordered by the {{n}} index."""
        self.ensure_one()
        mapping = self._variable_mapping(variables_json)
        # Infobip fills {{1}}, {{2}}, ... by position in this list, whatever
        # order the placeholders have in the text.
        indices = set(re.findall(r"{{\s*(\d+)\s*}}", self.body or ''))
        return [mapping.get(idx, '') for idx in sorted(indices, key=int)]

    def create_in_infobip(self):
        """Submit the template for Meta approval via Infobip."""
        self.env['connect.settings']._infobip_require_admin()
        self.ensure_one()
        if self.infobip_id:
            raise ValidationError('This template is already submitted!')
        if not self.body:
            raise ValidationError('Template body is required!')
        if not self.sender_id:
            raise ValidationError('Select the WhatsApp sender first!')
        structure = {'body': {'text': self.body}}
        sample_values = self._ordered_variable_values(self.variables)
        if sample_values:
            structure['body']['examples'] = sample_values
        payload = {
            'name': self.name,
            'language': self.language,
            'category': self.category,
            'structure': structure,
        }
        try:
            response = self.env['connect.settings']._infobip_api_request(
                'POST', '/whatsapp/2/senders/{}/templates'.format(
                    self.sender_id.number.lstrip('+')),
                payload)
        except Exception as e:
            raise ValidationError('Template submit error: {}'.format(e))
        self.write({
            'infobip_id': str(response.get('id') or '') or False,
            'status': self._template_status(response.get('status')),
            'structure': json.dumps(response.get('structure') or structure,
                                    default=str),
        })
        self.env['connect.settings'].connect_notify(
            'Template {} submitted for approval'.format(self.name))
        return True

    @api.model
    def sync(self):
        """Only reconcile templates for successfully listed senders."""
        Settings = self.env['connect.settings']
        Settings._infobip_require_admin()
        senders = self.env['connect.infobip.whatsapp_sender'].search([
            ('no_sync', '=', False)])
        failed = []
        for sender in senders:
            try:
                response = Settings._infobip_api_request(
                    'GET', '/whatsapp/2/senders/{}/templates'.format(
                        sender.number.lstrip('+')))
            except Exception as e:
                logger.warning(
                    'WhatsApp templates sync failed for sender %s: %s',
                    sender.number, e)
                failed.append('{} ({})'.format(sender.number, e))
                continue
            items = response.get('templates', response.get('results'))
            if not isinstance(items, list):
                logger.warning('No template list for sender %s', sender.number)
                failed.append(sender.number)
                continue
            seen_ids = set()
            for item in items:
                template_id = str(item.get('id') or '')
                if not template_id:
                    continue
                seen_ids.add(template_id)
                structure = item.get('structure') or {}
                category = item.get('category')
                if category not in dict(WHATSAPP_CATEGORIES):
                    # Older templates keep categories Meta has retired.
                    category = 'UTILITY'
                vals = {
                    'infobip_id': template_id,
                    'name': item.get('name'),
                    'language': item.get('language'),
                    'category': category,
                    'status': self._template_status(item.get('status')),
                    'rejection_reason': item.get('rejectionReason') or False,
                    'structure': json.dumps(structure, default=str),
                    'sender_id': sender.id,
                }
                body = (structure.get('body') or {}).get('text')
                if body:
                    vals['body'] = body
                rec = self.search([
                    ('sender_id', '=', sender.id),
                    ('infobip_id', '=', template_id)], limit=1)
                if not rec:
                    rec = self.search([
                        ('infobip_id', '=', False),
                        ('name', '=', vals['name']),
                        ('language', '=', vals['language']),
                        ('sender_id', '=', sender.id)], limit=1)
                if rec:
                    rec.write(vals)
                    debug(self, 'Updated WhatsApp template {}'.format(rec.name))
                else:
                    self.create([vals])
                    debug(self, 'Created WhatsApp template {}'.format(vals['name']))
            # An incomplete response cannot establish which templates vanished.
            if len(seen_ids) == len(items):
                self.search([
                    ('sender_id', '=', sender.id),
                    ('infobip_id', '!=', False),
                    ('infobip_id', 'not in', list(seen_ids)),
                ]).unlink()
        if failed:
            Settings.connect_notify(
                'WhatsApp templates were not updated for: {}'.format(
                    ', '.join(failed)),
                title='Sync Warning', warning=True)

    def action_sync(self):
        self.sync()
        return True
