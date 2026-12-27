"""Read-only Content discovery and guarded changes to an existing Twilio SID."""

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError

from .catalog import ADMIN, TEMPLATE, check_review, check_rows, review_values
from .content_types import CONTENT_TYPES
from .message_content_template import approval_values, listed_approval, utc
from .twilio_api import JsonPayload, account_sid, messaging_client, read_pages, request, require_admin, revision, valid_sid

REVIEW = 'twilio_content'
REVIEW_FIELDS = {REVIEW + '_' + key for key in ('preview', 'revision', 'checked', 'reviewer')}


class ContentSettings(models.Model):
    _inherit = 'connect.settings'

    twilio_allow_content_updates = fields.Boolean('Allow replacing unsubmitted Twilio drafts', groups=ADMIN)
    twilio_allow_max_pricing = fields.Boolean('Allow WhatsApp Max Pricing bid changes', groups=ADMIN)
    twilio_content_source = fields.Selection([
        ('approvals', 'Search with WhatsApp approvals (v2)'), ('search', 'Search Content (v2)'),
        ('v1', 'All Content (v1)'), ('legacy', 'Legacy template mapping (v1)'),
    ], 'Content lookup', default='approvals', groups=ADMIN)
    twilio_content_name = fields.Char('Name pattern', groups=ADMIN)
    twilio_content_language = fields.Char('Language code', groups=ADMIN)
    twilio_content_type = fields.Selection(CONTENT_TYPES, 'Representation', groups=ADMIN)
    twilio_content_matches = fields.Text('Search results', readonly=True, groups=ADMIN)

    def write(self, vals):
        if {'account_sid', 'twilio_region', 'twilio_content_source', 'twilio_content_name',
                'twilio_content_language', 'twilio_content_type'}.intersection(vals):
            vals = dict(vals, twilio_content_matches=False)
        return super().write(vals)

    def action_twilio_find_content(self):
        self.ensure_one()
        require_admin(self)
        source = self.twilio_content_source
        content = messaging_client(self).content
        filters = {}
        if source in ('search', 'approvals'):
            resource = content.v2.content_and_approvals if source == 'approvals' else content.v2.contents
            if self.twilio_content_name:
                filters['content_name'] = self.twilio_content_name.strip()
            if self.twilio_content_language:
                filters['language'] = [self.twilio_content_language.strip()]
            if self.twilio_content_type:
                filters['content_type'] = [self.twilio_content_type]
        elif source in ('v1', 'legacy'):
            resource = content.v1.legacy_contents if source == 'legacy' else content.v1.contents
        else:
            raise ValidationError('Select a Content lookup.')
        rows = read_pages(resource, 'Content lookup', **filters)
        lines = []
        for row in check_rows(rows, 'HX', account_sid(self.env), 'Content'):
            if not isinstance(row.types or {}, dict):
                raise UserError('Invalid template types returned by Twilio.')
            info = [row.sid, row.language or '', row.friendly_name or '', ', '.join(sorted(row.types or {}))]
            if source == 'approvals':
                if not isinstance(row.approval_requests or {}, dict):
                    raise UserError('Invalid approval details returned by Twilio.')
                try:
                    info.append(approval_values(listed_approval(row.approval_requests))['status'])
                except ValidationError:
                    info.append('unknown approval')
            elif source == 'legacy':
                info.append(row.legacy_template_name or '')
            lines.append('   '.join(' '.join(str(item).split()) for item in info))
        self.twilio_content_matches = '\n'.join(lines) or 'No matching templates.'
        return True


class ContentAdmin(models.Model):
    _inherit = TEMPLATE

    twilio_bid_amount = fields.Integer('Proposed bid', copy=False, groups=ADMIN,
                                      help='Smallest WABA currency unit per 1,000 deliveries. Max Pricing only.')
    twilio_content_preview = fields.Text('Change review', readonly=True, copy=False, groups=ADMIN)
    twilio_content_revision = fields.Char(readonly=True, copy=False, groups=ADMIN)
    twilio_content_checked = fields.Datetime(readonly=True, copy=False, groups=ADMIN)
    twilio_content_reviewer = fields.Many2one('res.users', readonly=True, copy=False, groups=ADMIN)

    @api.model_create_multi
    def create(self, vals_list):
        if (any(REVIEW_FIELDS.intersection(vals) for vals in vals_list)
                or any('default_' + key in self.env.context for key in REVIEW_FIELDS)):
            raise AccessError('Use the Content review action.')
        return super().create(vals_list)

    def write(self, vals):
        if REVIEW_FIELDS.intersection(vals):
            raise AccessError('Use the Content review action.')
        if {'sid', 'twilio_account_sid', 'twilio_previous_sid', 'twilio_previous_account'}.intersection(vals):
            vals = dict(vals, twilio_bid_amount=0)
        return super().write(dict(vals, **review_values(self, REVIEW, False, False)))

    def _content_change(self):
        self.ensure_one()
        require_admin(self)
        settings = self.env['connect.settings']
        account = account_sid(self.env)
        sid = self.sid or self.twilio_previous_sid
        owner = self.twilio_account_sid if self.sid else self.twilio_previous_account
        if not valid_sid(sid, 'HX') or owner != account:
            raise ValidationError('Review a template from the active account.')
        if self.search_count([('sid', '=', sid), ('id', '!=', self.id)]):
            raise ValidationError('This Content SID is linked to another local template.')
        api_ref = messaging_client(settings).content.v1.contents(sid)
        remote = request('Content lookup', api_ref.fetch)
        if remote.sid != sid or remote.account_sid != account:
            raise UserError('Twilio returned a different template or account.')
        approval = request('WhatsApp approval status', api_ref.approval_fetch().fetch)
        if approval.sid != sid or approval.account_sid != account:
            raise UserError('Twilio returned a different approval or account.')
        current = approval.whatsapp or {}
        values = approval_values(current)
        before = (account, settings.get_param('twilio_region'), sid, remote.date_updated, remote.friendly_name,
                  remote.types, remote.language, remote.variables, current)

        if self.sid:
            if not settings.get_param('twilio_allow_max_pricing'):
                raise UserError('Enable WhatsApp Max Pricing changes in Twilio settings first.')
            if (self.category != 'MARKETING' or values['category'] != 'MARKETING'
                    or values['status'] != self.status or self.status not in ('received', 'pending', 'approved')
                    or self.twilio_bid_amount <= 0):
                raise ValidationError('Choose a submitted marketing template and a positive bid. Refresh its status first.')
            amount = self.twilio_bid_amount
            old = current.get('bid_amount')
            if old == amount:
                raise ValidationError('This bid is already in effect.')
            text = ('Change the Max Pricing bid for %s from %s to %d in the smallest unit of your WhatsApp '
                    'Business Account currency per 1,000 deliveries. Check the currency and budget in Meta.'
                    % (sid, old if type(old) is int else 'unknown', amount))

            def change_bid():
                result = request('marketing bid update', api_ref.approval_create.update,
                                 content_approval_update_request=JsonPayload(bid_amount=amount))
                if result.bid_amount != amount or str(result.category).upper() != 'MARKETING':
                    raise UserError('Twilio did not confirm the requested bid. Check the account before retrying.')
                return {'twilio_bid_amount': 0}

            return text, revision('bid', before, amount), change_bid

        if not settings.get_param('twilio_allow_content_updates'):
            raise UserError('Enable replacement of unsubmitted drafts in Twilio settings first.')
        if (self.status != 'unsubmitted' or values['status'] != 'unsubmitted'
                or current.get('name') or not isinstance(remote.types, dict)):
            raise ValidationError('Only a template never submitted for approval can be replaced.')
        payload = self._content_payload()
        # Older catalog imports projected a single representation. A PUT replaces the whole object.
        if not remote.types or set(remote.types) - set(payload['types']):
            raise ValidationError('The original has other representations. Preserve them all or create a new SID.')
        text = ('Replace %s in Twilio. This affects future sends by every application using that SID.\n'
                'Current name and types   %s   %s\nNew name and types   %s   %s' %
                (sid, remote.friendly_name, ', '.join(sorted(remote.types)), self.friendly_name,
                 ', '.join(sorted(payload['types']))))

        def replace():
            result = request('Content replacement', api_ref.update, content_update_request=payload)
            if (result.sid != sid or result.account_sid != account or result.types != payload['types']
                    or result.friendly_name != self.friendly_name or result.language != payload['language']
                    or (result.variables or {}) != payload['variables']):
                raise UserError('Twilio returned different content. Inspect the catalog before retrying.')
            return {'sid': sid, 'twilio_account_sid': account, 'twilio_previous_sid': False,
                    'twilio_previous_account': False, 'date_created': utc(result.date_created),
                    'date_updated': utc(result.date_updated)}

        return text, revision('replace', before, payload), replace

    def action_twilio_review_content(self):
        text, digest, _apply = self._content_change()
        super().write(review_values(self, REVIEW, digest, text))
        return True

    def action_twilio_apply_content(self):
        check_review(self, REVIEW)
        text, digest, apply = self._content_change()
        if digest != self.twilio_content_revision:
            raise UserError('The template or its approval changed. Review it again.')
        changes = apply()
        changes.update(review_values(self, REVIEW, False, 'Confirmed by Twilio.\n' + text))
        super().write(changes)
        return True
