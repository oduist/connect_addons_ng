# -*- coding: utf-8 -*-
import json
import re
from datetime import timezone

from odoo import models, fields, api
from odoo.exceptions import UserError, ValidationError

from .twilio_api import JsonPayload, account_sid, messaging_client, request, require_admin, valid_sid


def utc(value):
    if not value:
        return False
    if value.tzinfo:
        value = value.astimezone(timezone.utc)
    return value.replace(tzinfo=None, microsecond=0)


def approval_values(whatsapp):
    if not isinstance(whatsapp, dict):
        raise ValidationError('Invalid WhatsApp approval response.')
    status = str(whatsapp.get('status') or 'unsubmitted').lower()
    category = str(whatsapp.get('category') or '').upper()
    if status not in dict(WHATSAPP_STATUSES) or category and category not in dict(WHATSAPP_CATEGORIES):
        raise ValidationError('Unknown WhatsApp approval status or category.')
    return {
        'status': status, 'category': category or False,
        'allow_category_change': whatsapp.get('allow_category_change') is True,
        'rejection_reason': whatsapp.get('rejection_reason') or False,
    }


CONTENT_TYPES = [
    ('twilio/text', 'twilio/text'),
    ('twilio/media', 'twilio/media'),
    ('twilio/location', 'twilio/location'),
    ('twilio/list-picker', 'twilio/list-picker'),
    ('twilio/call-to-action', 'twilio/call-to-action'),
    ('twilio/quick-reply', 'twilio/quick-reply'),
    ('twilio/card', 'twilio/card'),
    ('twilio/carousel', 'twilio/carousel'),
    ('twilio/catalog', 'twilio/catalog'),
    ('twilio/pay', 'twilio/pay'),
    ('twilio/flows', 'twilio/flows'),
    ('whatsapp/authentication', 'whatsapp/authentication'),
    ('whatsapp/card', 'whatsapp/card'),
]

WHATSAPP_STATUSES = [
    ('missing', 'Missing'),
    ('unsubmitted', 'Unsubmitted'),
    ('received', 'Received'),
    ('pending', 'Pending'),
    ('approved', 'Approved'),
    ('rejected', 'Rejected'),
    ('paused', 'Paused'),
    ('disabled', 'Disabled'),
]

WHATSAPP_CATEGORIES = [
    ('UTILITY', 'Utility'),
    ('AUTHENTICATION', 'Authentication'),
    ('MARKETING', 'Marketing')
]


class ConnectMessageContentTemplate(models.Model):
    _name = 'connect.message_content_template'
    _description = 'WhatsApp Content Template (Twilio Content API)'
    _rec_name = 'friendly_name'
    _order = 'create_date desc'

    # Link template to a specific Odoo model it applies to
    model_id = fields.Many2one('ir.model', string='Model Template', help='Model this template applies to.')
    model_name = fields.Char(related="model_id.model", string='Model Template Name', related_sudo=True, store=True, readonly=True)
    sender_id = fields.Many2one('connect.whatsapp_sender', string='Sender', help='Limit template to a specific WhatsApp sender (optional).')
    friendly_name = fields.Char(string='Name', required=True)
    language = fields.Many2one('res.lang', string='Language', required=True)
    variables = fields.Text(string='Variables', help='JSON mapping like {"1":"Owl Air Customer"}')
    content_type = fields.Selection(selection=CONTENT_TYPES, required=True)
    body = fields.Text(string='Body')
    actions = fields.Text(string='Actions (JSON)')
    is_call_request = fields.Boolean(compute='_compute_call_request', store=True)
    is_contact_request = fields.Boolean(compute='_compute_call_request', store=True)
    # Twilio returned fields
    sid = fields.Char(string="SID", readonly=True, copy=False)
    twilio_can_remove = fields.Boolean(compute='_compute_twilio_can_remove', groups='connect.group_admin')
    twilio_account_sid = fields.Char(readonly=True, copy=False)
    # Retain legacy columns for upgrades. Never visit a URL stored on the record.
    approval_create_link = fields.Char(readonly=True)
    approval_fetch = fields.Char(readonly=True)
    date_created = fields.Datetime(readonly=True)
    date_updated = fields.Datetime(readonly=True)
    category = fields.Selection(selection=WHATSAPP_CATEGORIES)
    status = fields.Selection(selection=WHATSAPP_STATUSES, default='unsubmitted', required=True, readonly=True)
    rejection_reason = fields.Char(readonly=True)
    allow_category_change = fields.Boolean(readonly=True)
    display_status = fields.Html(compute='_compute_display_status', sanitize=False)

    @api.depends('content_type', 'actions')
    def _compute_call_request(self):
        for rec in self:
            try:
                actions = json.loads(rec.actions or '[]')
            except ValueError:
                actions = []
            kind = (actions[0].get('type') if rec.content_type == 'twilio/call-to-action'
                    and isinstance(actions, list) and len(actions) == 1 and isinstance(actions[0], dict) else None)
            rec.is_call_request = kind == 'VOICE_CALL_REQUEST'
            rec.is_contact_request = kind == 'REQUEST_CONTACT_INFO'

    @api.constrains('variables')
    def _check_variables_json(self):
        for rec in self:
            if rec.variables:
                try:
                    val = json.loads(rec.variables)
                    if not isinstance(val, dict):
                        raise ValidationError('Variables must be a JSON object, e.g., {"1":"Value"}.')
                except Exception as e:
                    raise ValidationError('Variables must be valid JSON: {}'.format(e))

    @api.constrains('actions', 'content_type', 'body')
    def _check_actions_json(self):
        for rec in self:
            if rec.actions:
                try:
                    val = json.loads(rec.actions)
                except ValueError:
                    raise ValidationError('Actions must be valid JSON.') from None
                if not isinstance(val, list) or not all(isinstance(item, dict) for item in val):
                    raise ValidationError('Actions must be a JSON list of objects.')
                for item in val:
                    if item.get('type') in ('VOICE_CALL_REQUEST', 'REQUEST_CONTACT_INFO'):
                        if rec.content_type != 'twilio/call-to-action' or len(val) != 1:
                            raise ValidationError('Use this request as the only button in a call-to-action template.')
                        if item['type'] == 'VOICE_CALL_REQUEST' and not str(item.get('title') or '').strip():
                            raise ValidationError('A voice permission request requires a button title.')
                        if not (rec.body or '').strip():
                            raise ValidationError('Enter the request text.')

    def _compute_display_status(self):
        icon_map = {
            'approved': ('fa fa-check-circle text-success', 'Approved'),
            'pending': ('fa fa-clock-o text-warning', 'Pending'),
            'received': ('fa fa-clock-o text-warning', 'Received'),
            'paused': ('fa fa-pause-circle text-warning', 'Paused'),
            'disabled': ('fa fa-ban text-danger', 'Disabled'),
            'rejected': ('fa fa-times-circle text-danger', 'Rejected'),
            'unsubmitted': ('fa fa-circle-o text-muted', 'Unsubmitted'),
            'missing': ('fa fa-question-circle text-muted', 'Missing'),
        }
        for rec in self:
            st = (rec.status or 'unsubmitted').lower()
            icon, label = icon_map.get(st, ('fa fa-circle-o text-muted', st.title()))
            rec.display_status = f"<span><i class='{icon}' style='margin-right:6px;'></i>{label}</span>"

    @api.depends('sid', 'twilio_account_sid')
    def _compute_twilio_can_remove(self):
        settings = self.env['connect.settings']
        enabled = settings.get_param('twilio_allow_message_removal')
        account = settings.get_param('account_sid')
        for rec in self:
            rec.twilio_can_remove = bool(enabled and valid_sid(rec.sid, 'HX') and account
                                        and rec.twilio_account_sid in (False, account))

    def _content(self, *, verify=False):
        self.ensure_one()
        require_admin(self)
        if not valid_sid(self.sid, 'HX') or (self.twilio_account_sid and self.twilio_account_sid != account_sid(self.env)):
            raise ValidationError('Select a published template from the active account.')
        content = messaging_client(self.env['connect.settings']).content.v1.contents(self.sid)
        if verify:
            row = request('Content lookup', content.fetch)
            if row.account_sid != account_sid(self.env) or row.sid != self.sid:
                raise ValidationError('Twilio did not confirm the requested Content SID and account.')
        return content

    def create_in_twilio(self):
        self.ensure_one()
        require_admin(self)
        if self.sid:
            raise ValidationError('This template is already linked to Twilio.')
        account = account_sid(self.env)
        client = messaging_client(self.env['connect.settings'])
        content = {'body': self.body or ''}
        if self.actions:
            content['actions'] = json.loads(self.actions)
        payload = JsonPayload(friendly_name=self.friendly_name, language=(self.language.code or 'en').split('_')[0],
                              variables=json.loads(self.variables or '{}'), types={self.content_type: content})
        row = request('creating Content', client.content.v1.contents.create, content_create_request=payload)
        if row.account_sid != account or not valid_sid(row.sid, 'HX'):
            raise UserError('Could not confirm the new Content SID. Review the catalog before retrying.')
        self.write({'sid': row.sid, 'twilio_account_sid': account, 'date_created': utc(row.date_created),
                    'date_updated': utc(row.date_updated), 'status': 'unsubmitted', 'rejection_reason': False,
                    'approval_create_link': False, 'approval_fetch': False})
        return True

    def _find_lang_by_code(self, code):
        """Find res.lang by ISO code like 'en' or 'en-US'. Returns record or False."""
        if not code:
            return False
        code = str(code)
        # Exact match
        lang = self.env['res.lang'].search([('code', '=', code)], limit=1)
        if lang:
            return lang
        # Match prefix e.g. 'en' -> 'en_US'
        prefix = code.split('-')[0].split('_')[0]
        if prefix:
            lang = self.env['res.lang'].search([('code', '=ilike', prefix + '%')], limit=1)
            if lang:
                return lang
        return False

    def _twilio_submit_for_approval(self):
        self.ensure_one()
        payload = JsonPayload(name=re.sub(r'[^a-z0-9_]', '_', self.friendly_name.lower()),
                              category=self.category or 'UTILITY')
        result = request('submitting WhatsApp approval', self._content(verify=True).approval_create.create,
                         content_approval_request=payload)
        values = approval_values({'status': result.status or 'received', 'category': result.category or self.category,
                                  'rejection_reason': result.rejection_reason,
                                  'allow_category_change': result.allow_category_change})
        self.with_context(skip_check=True).write(values)
        return True

    def action_approve(self):
        self.ensure_one()
        require_admin(self)
        if self.is_call_request or self.is_contact_request:
            return True if self.sid else self.create_in_twilio()
        if self.status != 'unsubmitted' or not self.sid:
            raise ValidationError('Create the draft in Twilio before submitting it for approval.')
        return self._twilio_submit_for_approval()

    def action_submit_missing(self):
        return self.create_in_twilio()

    def delete_in_twilio(self):
        self.ensure_one()
        require_admin(self)
        if not self.env['connect.settings'].get_param('twilio_allow_message_removal'):
            raise ValidationError('Enable remote message removal in Twilio settings first.')
        if not request('deleting Content', self._content(verify=True).delete):
            raise UserError('Twilio did not confirm Content deletion. Refresh before retrying.')
        self.with_context(skip_check=True).write({
            'sid': False, 'twilio_account_sid': False, 'status': 'unsubmitted', 'date_created': False,
            'date_updated': False, 'rejection_reason': False, 'approval_create_link': False, 'approval_fetch': False,
        })
        return True

    def write(self, vals):
        if self.env.context.get('skip_check'):
            return super().write(vals)
        # Prevent changing content unless status is unsubmitted or rejected.
        # Exception: allow changing 'category' when status is 'approved' AND allow_category_change is True.
        content_fields = {'friendly_name', 'language', 'variables', 'content_type', 'body', 'actions', 'category'}
        if any(f in vals for f in content_fields):
            for rec in self:
                # Non-category fields are always restricted to unsubmitted/rejected
                blocked_other = any(k in vals for k in (content_fields - {'category'})) and \
                                (rec.status not in ('unsubmitted', 'rejected'))
                # Category field special-case
                changing_category = 'category' in vals
                category_allowed = (rec.status in ('unsubmitted', 'rejected')) or \
                                   (rec.status == 'approved' and rec.allow_category_change)
                if blocked_other:
                    raise ValidationError('Content can be modified only when status is Unsubmitted or Rejected.')
                if changing_category and not category_allowed:
                    raise ValidationError('Category can be modified only when status is Unsubmitted/Rejected or when Approved with Allow Category Change.')
        result = super().write(vals)
        if (content_fields - {'category'}).intersection(vals) and 'sid' not in vals:
            # Twilio content is immutable. Keep the remote draft intact
            # and submit a fresh content resource for the edited version.
            for rec in self.filtered(lambda r: r.sid and r.status in ('unsubmitted', 'rejected')):
                rec.with_context(skip_check=True).write({
                    'sid': False, 'twilio_account_sid': False, 'status': 'unsubmitted', 'rejection_reason': False,
                    'date_created': False, 'date_updated': False, 'approval_create_link': False, 'approval_fetch': False,
                })
        return result

    @api.model
    def sync(self):
        return self.env['connect.settings']._twilio_open_catalog('content')

    def action_fetch_approval_status(self):
        self.ensure_one()
        row = request('WhatsApp approval status', self._content().approval_fetch().fetch)
        if row.account_sid != account_sid(self.env) or row.sid != self.sid:
            raise UserError('Twilio returned an unexpected Content approval.')
        self.with_context(skip_check=True).write(approval_values(row.whatsapp or {}))
        return True
