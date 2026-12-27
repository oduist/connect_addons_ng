from odoo.addons.connect import compat
import base64
import hashlib
import logging
import math
import time
import uuid
from typing import NamedTuple
from datetime import timedelta

from markupsafe import Markup
from odoo import api, fields, models, tools
from odoo.exceptions import ValidationError
from odoo.tools.mimetypes import guess_mimetype
from odoo.addons.connect_telnyx.models.flow_graph import E164
from odoo.addons.connect_telnyx.models.mms import LIFETIME, media_base, pack
from odoo.addons.connect_telnyx.models.ai_service_photos import MAX_BYTES, MAX_FILES


_log = logging.getLogger(__name__)
RECHECK = 'Check Device again and review the current product and delivery method.'
ACCESS = 'connect.group_user,connect.group_admin'
CHECKED = {'telnyx_offer_review', 'telnyx_offer_sent'}


class OfferData(NamedTuple):
    lead: models.Model
    title: str
    price: str
    text: str
    items: list
    images: list
    base: str
    profile: str
    sender: str
    review: str


class Lead(models.Model):
    _inherit = 'crm.lead'

    telnyx_offers = fields.Many2many(
        'connect.message', string='Product offers', compute='_compute_telnyx_offers', groups=ACCESS)

    @api.depends('company_id', 'partner_id', 'phone_normalized', 'active')
    @api.depends_context('uid', 'company', 'allowed_company_ids')
    def _compute_telnyx_offers(self):
        rows = self.env['connect.message'].search([
            ('res_model', '=', 'crm.lead'), ('res_id', 'in', self.ids), ('direction', '=', 'outgoing'),
            ('telnyx_offer_company', '=', self.env.company.id), ('telnyx_offer_mode', '!=', False)])
        for lead in self:
            lead.telnyx_offers = rows.filtered(
                lambda row: row.res_id == lead._origin.id and row.sudo()._current_offer_lead())

    def _offer_phone(self):
        self.ensure_one()
        compat.check_access(self, 'write')
        if (not self.active or self.company_id != self.env.company
                or not E164.fullmatch(self.phone_normalized or '')):
            raise ValidationError('Use an active CRM record in this company with an international phone number.')
        return self.phone_normalized

    def action_telnyx_offer(self):
        compat.check_access(self.env['connect.telnyx.rcs_composer'], 'create')
        phone = self._offer_phone()
        action = self.env['ir.actions.actions']._for_xml_id('connect_telnyx.action_telnyx_rcs_composer')
        action.update(name='Share products', context={
            'active_model': self._name, 'active_id': self.id, 'default_res_model': self._name,
            'default_res_id': self.id, 'default_phone': phone, 'default_sms_fallback': False,
            'default_telnyx_offer': True})
        return action


class Offer(models.TransientModel):
    _inherit = 'connect.telnyx.rcs_composer'

    telnyx_offer = fields.Boolean(default=False)
    product_id = fields.Many2one('product.product', string='Product variant', domain=[('sale_ok', '=', True)])
    additional_product_ids = fields.Many2many(
        'product.product', 'telnyx_rcs_offer_extra_rel', 'composer_id', 'product_id',
        string='More variants', help='Add up to nine other variants to send one selection.')
    capability = fields.Selection(selection_add=[('carousel', 'RCS carousel')])
    preview_image = fields.Image(related='product_id.image_256')
    preview_cards = fields.Html(compute='_compute_preview', string='Product selection')
    preview_text = fields.Text(compute='_compute_preview', string='Text version')
    offer_consent = fields.Boolean(string='I have permission to send this offer on the selected channels')
    telnyx_offer_sent = fields.Boolean(readonly=True, copy=False)
    telnyx_offer_review = fields.Char(readonly=True, copy=False, groups='base.group_no_one')

    def _catalog(self):
        self.ensure_one()
        extras = self.with_context(active_test=False).additional_product_ids
        if not self.product_id or self.product_id in extras or len(extras) >= MAX_FILES:
            raise ValidationError('Choose a first product and up to nine other distinct variants.')
        # Unsaved many2many rows carry a NewId. Odoo cannot name them before 17, and it is not an image URL.
        products = (self.product_id | extras)._origin.with_context(
            {}, allowed_company_ids=[self.env.company.id], lang=self.env.lang, display_default_code=False)
        compat.check_access(products, 'read')
        items = []
        for product in products:
            if (not product.active or not product.product_tmpl_id.active or not product.sale_ok
                    or (product.company_id and product.company_id != self.env.company)):
                raise ValidationError('Choose active products for sale in this company.')
            currency = product.currency_id
            title = product.display_name.strip()
            if (not 1 <= len(title) <= 200 or not currency.active
                    or not math.isfinite(product.lst_price) or product.lst_price < 0):
                raise ValidationError('Use public names of up to 200 characters and valid catalog prices.')
            price = '%.*f %s' % (currency.decimal_places, currency.round(product.lst_price), currency.name)
            items.append({'id': product.id, 'title': title, 'price': price})
        return items[:1] + sorted(items[1:], key=lambda item: (item['title'].casefold(), item['id']))

    def _offer_text(self, items):
        note = (self.body or '').strip()
        if len(items) == 1:
            return '\n'.join([items[0]['title'], items[0]['price'], note]).strip()
        lines = ['%d. %s — %s' % (n, item['title'], item['price']) for n, item in enumerate(items, 1)]
        return '\n'.join(lines + [note]).strip()

    @api.depends('product_id', 'body', 'product_id.lst_price', 'product_id.display_name',
                 'additional_product_ids', 'additional_product_ids.lst_price', 'additional_product_ids.display_name')
    def _compute_preview(self):
        for wizard in self:
            wizard.preview_text = False
            wizard.preview_cards = False
            if wizard.product_id:
                items = wizard._catalog()
                wizard.preview_text = wizard._offer_text(items)
                if len(items) > 1:
                    cards = Markup('').join(Markup(
                        '<div class="col"><div class="border rounded p-2 h-100">'
                        '<img class="img-fluid rounded mb-2" src="/web/image/product.product/{}/image_128" '
                        'alt="" width="96" height="96"/><div class="fw-bold text-break">{}. {}</div>'
                        '<div class="text-muted">{}</div></div></div>'
                    ).format(item['id'], n, item['title'], item['price']) for n, item in enumerate(items, 1))
                    wizard.preview_cards = Markup('<div class="row row-cols-2 row-cols-md-3 g-2">{}</div>').format(cards)

    @api.model
    def default_get(self, fields_list):
        values = super().default_get(fields_list)
        if values.get('telnyx_offer') and values.get('res_model') == 'crm.lead' and values.get('res_id'):
            values['phone'] = self.env['crm.lead'].browse(values['res_id'])._offer_phone()
        return values

    @api.model_create_multi
    def create(self, vals_list):
        if any('telnyx_offer_review' in vals for vals in vals_list) or 'default_telnyx_offer_review' in self.env.context:
            raise ValidationError(RECHECK)
        return super().create([dict(vals, telnyx_offer_sent=False) for vals in vals_list])

    def write(self, vals):
        if CHECKED.intersection(vals) or self.filtered('telnyx_offer_sent'):
            raise ValidationError('An offer is read-only once submitted.')
        if {'res_id', 'res_model', 'product_id', 'additional_product_ids', 'body', 'rcs_agent_id', 'phone',
                'sms_fallback_from', 'sms_fallback', 'telnyx_offer'}.intersection(vals):
            vals = dict(vals, offer_consent=False)
            reviewed = self.filtered('telnyx_offer').sudo().filtered('telnyx_offer_review')
            if reviewed:
                compat.check_access(self, 'write')
                super(Offer, reviewed).write({'telnyx_offer_review': False})
        return super().write(vals)

    @api.onchange('product_id', 'additional_product_ids', 'body', 'rcs_agent_id', 'phone',
                  'sms_fallback', 'sms_fallback_from')
    def _onchange_offer(self):
        if self.telnyx_offer:
            self.capability = False
            self.offer_consent = False

    def _lock_offer(self):
        self.ensure_one()
        compat.check_access(self, 'write')
        self.env.cr.execute('SELECT id FROM connect_telnyx_rcs_composer WHERE id=%s FOR UPDATE', (self.id,))
        if not self.env.cr.fetchone() or self.telnyx_offer_sent:
            raise ValidationError('Open a new offer.')

    def _offer_data(self):
        if self.res_model != 'crm.lead' or not self.res_id:
            raise ValidationError('Open an offer from CRM.')
        lead = self.env['crm.lead'].browse(self.res_id).exists()
        if not lead or lead._offer_phone() != self.phone:
            raise ValidationError('Reopen the offer from the matching CRM record.')
        items = self._catalog()
        # Both live partner links can be cleared or reassigned together.
        items[0]['partner_id'] = lead.partner_id.id
        title, price = items[0]['title'], items[0]['price']
        if len(items) > 1:
            title = '%s + %d' % (title, len(items) - 1)
            price = 'See selection'
        text = (self.body or '').strip()
        if not text or len(self._offer_text(items)) > 1600:
            raise ValidationError('Enter a note and keep the complete text version within 1600 characters.')
        agent = self.rcs_agent_id
        sender = self.sms_fallback_from if self.sms_fallback else False
        if self.sms_fallback and not E164.fullmatch(sender or ''):
            raise ValidationError('Choose an international SMS sender or disable fallback.')
        profile = agent._check_fallback(self.phone, sender) if sender else agent._checked_route(self.phone)
        settings = self.env['connect.settings'].sudo()
        settings._telnyx_check_binding()
        if not settings.get_param('telnyx_verify_requests'):
            raise ValidationError('Enable Telnyx webhook verification before sharing products.')
        base = settings.get_param('api_url') or ''
        if self.capability in ('card', 'carousel'):
            media_base(base)
        images = []
        size = 0
        for item in items:
            product = self.env['product.product'].browse(item['id']).with_context(bin_size=False)
            raw = base64.b64decode(product.image_1024 or b'')
            size += len(raw)
            if size > MAX_BYTES:
                raise ValidationError('Keep product photos within 5 MiB combined.')
            images.append((guess_mimetype(raw) if raw else '', raw))
        signed = tuple((item['id'], item['title'], item['price'], hashlib.sha256(raw).hexdigest())
                       for item, (_, raw) in zip(items, images))
        review = tools.hmac(self.sudo().env, 'connect.telnyx.review', (
            self.env.uid, self.env.company.id, lead.id, lead.partner_id.id, self.phone, signed,
            text, agent.agent_id, profile, sender, base))
        return OfferData(lead, title, price, text, items, images, base, profile, sender, review)

    def _device_mode(self):
        if self.telnyx_offer and self.additional_product_ids:
            return self.rcs_agent_id._device_mode(self.phone, carousel=True)
        return super()._device_mode()

    def action_check_device(self):
        if not self.telnyx_offer:
            return super().action_check_device()
        self._lock_offer()
        review = self._offer_data().review
        result = super().action_check_device()
        super(Offer, self.sudo()).write({'telnyx_offer_review': review, 'offer_consent': False})
        result['name'] = 'Review product offer'
        return result

    def action_send_rcs(self):
        if not self.telnyx_offer:
            return super().action_send_rcs()
        self._queue_offer()
        return {'type': 'ir.actions.act_window_close'}

    def _queue_offer(self):
        self._lock_offer()
        mode = self.capability
        if (not self.telnyx_offer or not self.offer_consent or mode not in ('sms', 'card', 'text', 'carousel')
                or not self.checked_at or fields.Datetime.now() - self.checked_at > timedelta(minutes=5)):
            raise ValidationError(RECHECK)
        details = self._offer_data()
        if details.review != self.sudo().telnyx_offer_review:
            raise ValidationError(RECHECK)
        if mode == 'sms' and not details.sender:
            raise ValidationError('No RCS support. Enable SMS fallback and check again, or cancel.')
        vals = {
            'res_model': details.lead._name, 'res_id': details.lead.id, 'partner': details.lead.partner_id.id,
            'telnyx_offer_product': self.product_id.id, 'telnyx_offer_company': self.env.company.id,
            'telnyx_offer_mode': mode, 'telnyx_offer_title': details.title, 'telnyx_offer_price': details.price,
            'telnyx_offer_key': uuid.uuid4().hex, 'telnyx_sms_profile_sid': details.profile,
            'telnyx_offer_items': details.items,
            'message_type': 'sms' if mode == 'sms' else 'RCS', 'body': self._offer_text(details.items),
            'sender_user': self.env.uid, 'to_number': self.phone, 'status': 'unconfirmed',
            'from_number': details.sender if mode == 'sms' else self.rcs_agent_id.agent_id,
        }
        if mode in ('card', 'carousel'):
            if (mode == 'card') != (len(details.items) == 1):
                raise ValidationError(RECHECK)
            if any(mime not in ('image/jpeg', 'image/png') for mime, raw in details.images):
                raise ValidationError('Add a JPEG or PNG photo to each product before sending cards.')
            vals.update(num_media=len(details.images), telnyx_mms_until=int(time.time()) + LIFETIME,
                        telnyx_mms_state='saved', telnyx_mms_data=pack(details.images))
        row = self.env['connect.message'].with_context({}).sudo().create(vals)
        compat.invalidate_recordset(details.lead, ['telnyx_offers'])
        super().write({'telnyx_offer_sent': True})
        registry, uid, company = self.env.registry, self.env.uid, self.env.company.id
        receipt, wizard, lang = row.id, self.id, self.env.lang

        @self.env.cr.postcommit.add
        def submit():
            try:
                with registry.cursor() as cr:
                    env = api.Environment(cr, uid, {'allowed_company_ids': [company], 'lang': lang})
                    env['connect.telnyx.rcs_composer'].browse(wizard)._submit_offer(receipt)
            except Exception:
                _log.warning('Review unconfirmed Telnyx product offer %d', receipt)

        return row

    def _submit_offer(self, receipt):
        self._lock_submission(receipt)
        row = self.env['connect.message'].browse(receipt)
        compat.check_access(row, 'read')
        details = self._offer_data()
        if (not self.telnyx_offer_sent or not self.offer_consent or self.create_uid != self.env.user
                or details.review != self.sudo().telnyx_offer_review or row.sender_user != self.env.user
                or row.telnyx_offer_company != self.env.company or row.res_id != details.lead.id
                or row.telnyx_offer_product != self.product_id or row.telnyx_offer_mode != self.capability
                or row.status != 'unconfirmed' or row.message_sid or row.to_number != self.phone
                or row.sudo().telnyx_sms_profile_sid != details.profile or row.body != self._offer_text(details.items)
                or row.sudo().telnyx_offer_items != details.items
                or row.telnyx_offer_title != details.title or row.telnyx_offer_price != details.price
                or fields.Datetime.now() - self.checked_at > timedelta(minutes=5)):
            raise ValidationError(RECHECK)
        row.sudo()._post_telnyx_offer(details.base, details.text, details.sender)

    def _lock_submission(self, receipt):
        self.ensure_one()
        compat.check_access(self, 'read')
        self.env.cr.execute('SELECT id FROM connect_message WHERE id=%s FOR UPDATE', (receipt,))
        if not self.env.cr.fetchone():
            raise ValidationError(RECHECK)
