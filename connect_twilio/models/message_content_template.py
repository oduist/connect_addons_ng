# -*- coding: utf-8 -*-
from odoo.addons.connect.compat import check_access
import json
import re
from datetime import timezone

from odoo import models, fields, api
from odoo.exceptions import UserError, ValidationError

from .content_types import CONSENT, CONTENT_TYPES, parsed, representations
from .twilio_api import JsonPayload, account_sid, messaging_client, request, require_admin, valid_sid


def utc(value):
    if not value:
        return False
    if value.tzinfo:
        value = value.astimezone(timezone.utc)
    return value.replace(tzinfo=None, microsecond=0)


def language_subtag(code):
    """Odoo separates a script with '@', for example sr@latin."""
    return re.split('[_@]', code or 'en')[0]


def approval_updates(whatsapp):
    """Twilio reports no category before submission. Keep the local choice."""
    values = approval_values(whatsapp)
    if not values['category']:
        del values['category']
    return values


def listed_approval(requests):
    """ContentAndApprovals lists the approval itself. ApprovalRequests nests it under the channel."""
    data = requests or {}
    return (data['whatsapp'] or {}) if isinstance(data, dict) and 'whatsapp' in data else data


def approval_values(whatsapp):
    if not isinstance(whatsapp, dict):
        raise ValidationError('Invalid WhatsApp approval response.')
    status = str(whatsapp.get('status') or 'unsubmitted').lower()
    if status not in dict(WHATSAPP_STATUSES):
        raise ValidationError('Unknown WhatsApp approval status.')
    # Approvals from before 2023 keep the former names. A category without a
    # local equivalent must not block the status of the template.
    category = str(whatsapp.get('category') or '').upper()
    category = FORMER_CATEGORIES.get(category, category)
    if category not in dict(WHATSAPP_CATEGORIES):
        category = False
    return {
        'status': status, 'category': category,
        'allow_category_change': whatsapp.get('allow_category_change') is True,
        'rejection_reason': whatsapp.get('rejection_reason') or False,
    }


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
FORMER_CATEGORIES = {'TRANSACTIONAL': 'UTILITY', 'OTP': 'AUTHENTICATION'}


class ConnectMessageContentTemplate(models.Model):
    _name = 'connect.message_content_template'
    _description = 'Twilio Content Template'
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
    twilio_details = fields.Text('Type properties (JSON)', groups='connect.group_admin')
    twilio_alternatives = fields.Text('Other representations (JSON)', groups='connect.group_admin')
    twilio_language_tag = fields.Char('Content language code')
    twilio_previous_sid = fields.Char('Previous draft SID', copy=False, readonly=True, groups='connect.group_admin')
    twilio_previous_account = fields.Char(copy=False, readonly=True, groups='connect.group_admin')
    is_call_request = fields.Boolean(compute='_compute_call_request', store=True)
    is_contact_request = fields.Boolean(compute='_compute_call_request', store=True)
    # Twilio returned fields
    sid = fields.Char(string="SID", readonly=True, copy=False)
    twilio_can_remove = fields.Boolean(compute='_compute_twilio_can_remove', groups='connect.group_admin')
    twilio_account_sid = fields.Char(readonly=True, copy=False)
    # Retain legacy columns for upgrades. Never visit a URL stored on the record.
    approval_create_link = fields.Char(readonly=True, copy=False)
    approval_fetch = fields.Char(readonly=True, copy=False)
    date_created = fields.Datetime(readonly=True, copy=False)
    date_updated = fields.Datetime(readonly=True, copy=False)
    category = fields.Selection(selection=WHATSAPP_CATEGORIES)
    status = fields.Selection(WHATSAPP_STATUSES, default='unsubmitted', required=True, readonly=True, copy=False)
    rejection_reason = fields.Char(readonly=True, copy=False)
    allow_category_change = fields.Boolean(readonly=True, copy=False)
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

    @api.constrains('twilio_details', 'twilio_alternatives', 'content_type', 'actions')
    def _check_type_json(self):
        for rec in self:
            parsed(rec.twilio_details, 'Type properties')
            others = parsed(rec.twilio_alternatives, 'Other representations')
            if others and (rec.content_type == 'whatsapp/authentication' or rec.is_contact_request
                           or rec.is_call_request or 'whatsapp/authentication' in others):
                raise ValidationError('Use consent and authentication without other representations.')
            for name, value in others.items():
                if name == rec.content_type or not isinstance(value, dict):
                    raise ValidationError('Use one JSON object per additional content type.')
                actions = value.get('actions', [])
                if not isinstance(actions, list) or not all(isinstance(item, dict) for item in actions):
                    raise ValidationError('Use a JSON array of button objects for actions.')
                if any(str(action.get('type')) in CONSENT for action in actions):
                    raise ValidationError('Use a contact or permission request as the sole content type.')

    def _preview_body(self):
        self.ensure_one()
        check_access(self, 'read')
        if self.body:
            return self.body
        # The operator needs the card title, never the complete action or payment data.
        details = parsed(self.sudo().twilio_details, 'Type properties')
        return details.get('title') or details.get('label') or self.friendly_name

    def _content_payload(self):
        self.ensure_one()
        require_admin(self)
        lang = language_subtag(self.language.code)
        tag = self.twilio_language_tag or lang
        if not re.fullmatch(r'[a-zA-Z]{2,3}(?:[-_][a-zA-Z0-9]{2,8})*', tag) or re.split('[-_]', tag)[0] != lang:
            raise ValidationError('Choose a matching language code, for example en or pt_BR.')
        variables = parsed(self.variables, 'Variables')
        if any(not key.strip() or not isinstance(value, str) for key, value in variables.items()):
            raise ValidationError('Use nonempty keys and text values for the sample variables.')
        return JsonPayload(friendly_name=self.friendly_name, language=tag,
                           variables=variables, types=representations(self))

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

    @api.depends('status')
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
        payload = self._content_payload()
        row = request('creating Content', client.content.v1.contents.create, content_create_request=payload)
        if row.account_sid != account or not valid_sid(row.sid, 'HX'):
            raise UserError('Could not confirm the new Content SID. Review the catalog before retrying.')
        self.write({'sid': row.sid, 'twilio_account_sid': account, 'date_created': utc(row.date_created),
                    'date_updated': utc(row.date_updated), 'status': 'unsubmitted', 'rejection_reason': False,
                    'approval_create_link': False, 'approval_fetch': False,
                    'twilio_previous_sid': False, 'twilio_previous_account': False})
        return True

    def _find_lang_by_code(self, code):
        """Find res.lang by ISO code like 'en' or 'en-US'. Returns record or False."""
        if not code:
            return False
        code = str(code).replace('-', '_')
        # Exact match
        lang = self.env['res.lang'].search([('code', '=', code)], limit=1)
        if lang:
            return lang
        # Match prefix e.g. 'en' -> 'en_US'
        prefix = language_subtag(code)
        if prefix:
            # Match the whole language subtag. 'ka' must not select 'kab_DZ'.
            lang = self.env['res.lang'].search([
                '|', '|', ('code', '=ilike', prefix), ('code', '=ilike', prefix + r'\_%'),
                ('code', '=ilike', prefix + '@%')], limit=1)
            if lang:
                return lang
        return False

    def _twilio_submit_for_approval(self):
        self.ensure_one()
        payload = JsonPayload(name=re.sub(r'[^a-z0-9_]', '_', self.friendly_name.lower()),
                              category=self.category or 'UTILITY')
        result = request('submitting WhatsApp approval', self._content(verify=True).approval_create.create,
                         content_approval_request=payload)
        values = approval_updates({'status': result.status or 'received', 'category': result.category or self.category,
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
        content_fields = {'friendly_name', 'language', 'variables', 'content_type', 'body', 'actions', 'category',
                          'twilio_details', 'twilio_alternatives', 'twilio_language_tag'}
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
        # A rejected SID cannot be submitted again, so a corrected category needs a new draft too.
        changed = self.filtered(lambda r: r.status == 'rejected' and 'category' in vals
                                and (vals['category'] or False) != r.category)
        result = super().write(vals)
        if (content_fields - {'category'}).intersection(vals):
            changed = self
        if changed and 'sid' not in vals:
            # Default to a new SID. Only a separate, reviewed operation can replace an unsubmitted original.
            for rec in changed.filtered(lambda r: r.sid and r.status in ('unsubmitted', 'rejected')):
                original = rec.status == 'unsubmitted' and rec.twilio_account_sid
                rec.with_context(skip_check=True).write({
                    'twilio_previous_sid': rec.sid if original else False, 'twilio_previous_account': original,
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
        self.with_context(skip_check=True).write(approval_updates(row.whatsapp or {}))
        return True
