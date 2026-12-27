"""Document-scoped access to Twilio files and safe conversation matching."""

from odoo.addons.connect import compat
from markupsafe import Markup

from odoo import api, fields, models
from odoo.addons.connect.compat import invalidate_read_access
from odoo.exceptions import AccessError, MissingError, ValidationError

from .message_media import STATES
from .whatsapp import is_bsuid, is_phone

ADMIN = 'connect.group_admin'


class MessageAccess(models.Model):
    _inherit = 'connect.message'

    twilio_media_ids = fields.One2many('connect.twilio.message.media', 'message_id', groups=ADMIN, copy=False)
    twilio_files = fields.Html('Attachments', compute='_compute_twilio_files', compute_sudo=False)
    twilio_company_id = fields.Many2one('res.company', readonly=True, copy=False, index=True, ondelete='restrict')
    twilio_unmatched = fields.Boolean('Needs routing review', readonly=True, copy=False)
    twilio_received_at = fields.Datetime('Received by Twilio', readonly=True, copy=False)

    @api.depends('status', 'account_sid')
    def _compute_status_display(self):
        super()._compute_status_display()
        icons = {'scheduled': 'clock-o', 'accepted': 'clock-o', 'undelivered': 'times-circle',
                 'canceled': 'ban', 'unconfirmed': 'question-circle'}
        for msg in self:
            if msg.account_sid and msg.status in icons:
                msg.status_display = '<span class="fa fa-%s" title="%s"/>' % (icons[msg.status], msg.status)

    @api.model_create_multi
    def create(self, vals_list):
        records = super().create(vals_list)
        # Check the final values, including defaults supplied through RPC context.
        if not self.env.su and not self.env.user.has_group(ADMIN) and any(
                rec.account_sid or rec.twilio_message_region or rec.messaging_service_sid
                or rec.twilio_company_id or rec.twilio_unmatched or rec.twilio_opt_out_type
                or rec.twilio_validity_period or rec.twilio_smart_encoding or rec.twilio_as_mms
                or rec.twilio_discard_body or rec.twilio_obfuscate_phone
                or rec.twilio_attempt or rec.twilio_sent_at or rec.twilio_num_segments or rec.twilio_reported_price
                or rec.twilio_sender_policy or rec.twilio_actual_sender or rec.twilio_service_name
                or rec.twilio_shorten_urls or rec.twilio_link_previewed or rec.twilio_link_clicked
                or rec.twilio_verified_arrival or rec.twilio_typing_at or rec.twilio_wa_registration
                or rec.twilio_delivery_channel or rec.twilio_rcs_fallback or rec.twilio_rcs_route
                or rec.twilio_rcs_senders or rec.twilio_rcs_observed or rec.twilio_rcs_media or rec.twilio_rcs_content
                or rec.twilio_rcs_alternatives or rec.twilio_button_text or rec.twilio_button_type
                or rec.twilio_button_payload or rec.twilio_has_location or rec.twilio_location_data
                for rec in records.sudo()):
            raise AccessError('Twilio receipts can only be created by the provider.')
        return records

    def write(self, vals):
        if not self.env.su and not self.env.user.has_group(ADMIN):
            if (any(k.startswith('twilio_') or k in ('account_sid', 'messaging_service_sid') for k in vals)
                    or any(rec.account_sid or rec.messaging_service_sid for rec in self.sudo())):
                raise AccessError('Twilio receipts can only be changed through their message actions.')
        result = super().write(vals)
        if {'twilio_company_id', 'twilio_unmatched', 'sender_user'} & vals.keys():
            invalidate_read_access(self.env, self._name)
        return result

    def unlink(self):
        # A SQL cascade alone would leave the attachment payload in the filestore.
        compat.check_access(self, 'unlink')
        self.sudo().twilio_media_ids.unlink()
        return super().unlink()

    def _twilio_can_read_files(self):
        self.ensure_one()
        try:
            compat.check_access(self, 'read')
            if not self.account_sid or self.twilio_unmatched and not self.env.user.has_group(ADMIN):
                return False
            if self.twilio_company_id and self.twilio_company_id not in self.env.companies:
                return False
            if self.res_model or self.res_id:
                if not self.res_model or self.res_model not in self.env or not self.res_id:
                    return False
                target = self.env[self.res_model].browse(self.res_id).exists()
                if not target or not compat.has_access(target, 'read'):
                    return False
                if 'company_id' in target and target.company_id and target.company_id not in self.env.companies:
                    return False
            return True
        except (AccessError, MissingError):
            return False

    def _twilio_files(self):
        self.ensure_one()
        # Twilio may transcode or reorder outgoing media. Do not equate the
        # reviewed upload to a particular remote SID by its position alone.
        rows = self.sudo().twilio_media_ids
        return rows.filtered('upload') or rows

    @api.depends_context('uid', 'company')
    @api.depends('account_sid', 'num_media', 'res_model', 'res_id', 'twilio_company_id', 'twilio_unmatched',
                 'twilio_media_ids.state', 'twilio_media_ids.removed')
    def _compute_twilio_files(self):
        status = dict(STATES)
        for msg in self:
            parts = []
            if msg.id and msg.num_media and msg._twilio_can_read_files():
                for item in msg._twilio_files():
                    label = item.filename
                    if item.state == 'ready':
                        label = Markup('<a href="/twilio/media/file/%s/%s">%s</a>') % (msg.id, item.id, label)
                    parts.append(Markup('<li>%s — %s%s</li>') % (
                        label, status[item.state], ' (removed from Twilio)' if item.removed and item.state == 'ready' else ''))
            msg.twilio_files = Markup('<ul>%s</ul>') % Markup('').join(parts) if parts else False

    @api.model
    def _twilio_document(self, model, res_id):
        """Never pass an unchecked caller-provided record into a sudo chatter post."""
        if not res_id and not model:
            return False
        if not res_id or model not in self.env or type(res_id) is not int or res_id <= 0:
            raise ValidationError('Open a valid document before sending.')
        target = self.env[model].browse(res_id).exists()
        if not target:
            raise ValidationError('The linked document no longer exists.')
        compat.check_access(target, 'write')
        if 'company_id' in target and target.company_id and target.company_id not in self.env.companies:
            raise AccessError('Use a document in an active company.')
        return target

    @api.model
    def _twilio_identity_scope(self, values, trusted):
        sender = values['from_number']
        ids = {values['twilio_external_user_id'], values['twilio_parent_external_user_id']} - {False}
        if (not is_phone(values['to_number']) or any(not is_bsuid(value) for value in ids)
                or not is_phone(sender) and (not is_bsuid(sender) or ids and sender not in ids)):
            return set(), []
        if not trusted:
            return {sender}, []
        if is_bsuid(sender):
            ids.add(sender)
        if not ids:
            return {sender}, []
        history = [
            ('account_sid', '=', values['account_sid']), ('message_type', '=', 'WhatsApp'),
            ('twilio_message_region', 'in', [False, 'us1']),
            ('direction', '=', 'incoming'), ('to_number', '=', values['to_number']),
            ('twilio_identity_verified', '=', True),
            ('twilio_wa_registration', '=', values['twilio_wa_registration']),
            '|', '|', ('twilio_external_user_id', 'in', sorted(ids)),
            ('twilio_parent_external_user_id', 'in', sorted(ids)), ('from_number', 'in', sorted(ids)),
        ]
        # Bound the distinct address set, not the number of messages. Never
        # traverse another account, business sender or a chain of aliases.
        aliases = compat.read_group(self, history, ['from_number', 'twilio_external_user_id',
                                             'twilio_parent_external_user_id'], ['__count'], limit=10)
        if len(aliases) == 10:
            return set(), []
        addresses = ids | {sender}
        for source, external, parent, _count in aliases:
            addresses.update(filter(None, (source, external, parent)))
        if len({a for a in addresses if is_phone(a)}) > 1:
            return set(), []
        values['twilio_identity_verified'] = True
        return addresses, history + [('res_id', '!=', False), ('twilio_unmatched', '=', False)]

    @api.model
    def _twilio_conversation(self, values, domain, quoted, opaque, history=None):
        """A quoted message identifies a thread. Otherwise require a single target."""
        messages = self.sudo()
        if quoted:
            previous = messages.search(domain + [('message_sid', '=', quoted)], limit=2)
            if not previous:
                # Customers can also quote a message they sent themselves.
                own = {'from_number': 'to_number', 'to_number': 'from_number'}
                previous = messages.search([
                    (own.get(field, field), operator, 'incoming' if field == 'direction' else value)
                    for field, operator, value in domain
                ] + [('message_sid', '=', quoted), ('twilio_unmatched', '=', False)], limit=2)
            if len(previous) != 1:
                return False
            values['parent_message'] = previous.id
        else:
            # Receipts from before company scoping and sends from the web phone
            # carry no company or no document. They cannot contradict a target.
            linked = [('res_model', '!=', False), ('res_id', '>', 0)]
            documents, companies = set(), messages.env['res.company']
            for scope in filter(None, (domain, history)):
                documents.update(row[:2] for row in compat.read_group(
                    messages, scope + linked, ['res_model', 'res_id'], ['__count'], limit=2))
                for company, _count in compat.read_group(
                        messages, scope + [('twilio_company_id', '!=', False)], ['twilio_company_id'], ['__count'], limit=2):
                    companies |= company
            if len(documents) > 1 or len(companies) > 1:
                return False
            previous = messages.browse()
            for scope in filter(None, (domain + linked, history, domain)):
                previous = messages.search(scope, order='id desc', limit=1)
                if previous:
                    break
        known = previous.twilio_company_id if quoted else companies
        if previous and previous.res_model and previous.res_id:
            if previous.res_model not in self.env:
                return False
            target = self.env[previous.res_model].sudo().browse(previous.res_id).exists()
            if not target:
                return False
            company = target.company_id if 'company_id' in target else False
            if company and known and company != known:
                return False
            values.update(res_model=target._name, res_id=target.id, partner=previous.partner.id,
                          twilio_company_id=(company or known or self.env.company).id)
            return True
        if known and known != self.env.company:
            return False
        if opaque:
            return True
        number = values['from_number']
        partners = self.env['res.partner'].sudo()
        operation = self.env['connect.settings'].get_param('number_search_operation') or '='
        candidates = partners.search([('phone_mobile_search', operation, number)], limit=2)
        if len(candidates) > 1:
            return False
        partner = candidates or partners.get_partner_by_number(number)
        if partner.company_id and partner.company_id != self.env.company:
            return False
        values['partner'] = partner.id
        return True
