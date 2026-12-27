from odoo.addons.connect import compat
import base64
import binascii
import hmac
import re
import time

from markupsafe import Markup
from odoo import api, fields, models, tools
from odoo.exceptions import AccessError, ValidationError
from odoo.addons.connect_telnyx.models.ai_results import IDENTIFIER
from odoo.addons.connect_telnyx.models.message import check_message_destination, matches_text_receipt, text_target
from odoo.addons.connect_telnyx.models.utils import has_errors
from odoo.addons.connect_telnyx.models.mms import media_base


CHOICES = [('yes', 'Interested'), ('details', 'Need details'), ('no', 'Not now')]
TOKEN = re.compile(r'offer\.([0-9a-f]{32})\.(?:([1-9]|10)\.)?(yes|details|no)\.([0-9a-f]{24})')
PREFIX = 'telnyx_offer_'


class Message(models.Model):
    _inherit = 'connect.message'

    telnyx_offer_company = fields.Many2one('res.company', readonly=True, copy=False, index=True)
    telnyx_offer_product = fields.Many2one('product.product', readonly=True, copy=False)
    telnyx_offer_title = fields.Char('Product', readonly=True, copy=False)
    telnyx_offer_price = fields.Char('Catalog price', readonly=True, copy=False)
    telnyx_offer_mode = fields.Selection(
        [('card', 'RCS card'), ('carousel', 'RCS carousel'), ('text', 'RCS text'), ('sms', 'SMS')],
        string='Submitted as', readonly=True, copy=False)
    telnyx_offer_key = fields.Char(index='btree_not_null', copy=False, groups='base.group_no_one')
    telnyx_offer_reply = fields.Selection(CHOICES, string='Customer reply', readonly=True, copy=False)
    telnyx_offer_at = fields.Datetime(string='Replied at', readonly=True, copy=False)
    telnyx_offer_items = compat.Json(copy=False, readonly=True, groups='base.group_no_one')
    telnyx_offer_answers = compat.Json(copy=False, readonly=True, groups='base.group_no_one')
    telnyx_offer_breakdown = fields.Html(string='Products and replies', compute='_compute_offer_breakdown')

    @api.depends('telnyx_offer_items', 'telnyx_offer_answers', 'telnyx_offer_title', 'telnyx_offer_price',
                 'telnyx_offer_reply', 'telnyx_offer_mode')
    def _compute_offer_breakdown(self):
        labels = dict(CHOICES)
        for row in self:
            row.telnyx_offer_breakdown = False
            if not row.telnyx_offer_mode:
                continue
            items = row.sudo().telnyx_offer_items or [
                {'title': row.telnyx_offer_title, 'price': row.telnyx_offer_price}]
            answers = row.sudo().telnyx_offer_answers or {}
            lines = []
            for index, item in enumerate(items, 1):
                reply = row.telnyx_offer_reply if len(items) == 1 else answers.get(str(index), {}).get('choice')
                label = (Markup('<span class="badge rounded-pill text-bg-info">{}</span>').format(labels[reply])
                         if reply in labels else '')
                lines.append(Markup(
                    '<div class="d-flex flex-wrap gap-1 align-items-center mb-1">'
                    '<strong class="text-break">{}</strong> <span class="text-muted">{}</span> {}</div>'
                ).format(item['title'], item['price'], label))
            row.telnyx_offer_breakdown = Markup('').join(lines)

    @api.model_create_multi
    def create(self, vals_list):
        if not self.env.su and (
                any(key.startswith('default_' + PREFIX) for key in self.env.context) or
                any(key.startswith(PREFIX) for vals in vals_list for key in vals)):
            raise AccessError('Create offers from CRM.')
        return super().create(vals_list)

    def write(self, vals):
        if not self.env.su and (any(k.startswith(PREFIX) for k in vals) or self.filtered('telnyx_offer_mode')):
            raise AccessError('Product offer receipts are read-only.')
        return super().write(vals)

    def copy_data(self, default=None):
        compat.check_access(self, 'read')
        if self.filtered('telnyx_offer_mode'):
            raise ValidationError('Product offer receipts cannot be duplicated. Prepare a new offer in CRM.')
        return super().copy_data(default=default)

    def action_retry(self):
        if self.filtered('telnyx_offer_mode'):
            raise ValidationError('Review the delivery in Telnyx before preparing a new offer in CRM.')
        return super().action_retry()

    def _choice_signature(self, choice, position=None):
        context = (
            self.id, self.telnyx_offer_key, self.res_id, self.telnyx_offer_company.id,
            self.from_number, self.to_number, self.telnyx_sms_profile_sid, choice)
        if position:
            item = self.telnyx_offer_items[position - 1]
            context += (position, item['id'], item['title'], item['price'])
        return tools.hmac(self.env, 'connect.telnyx.rcs.offer', context)[:24]

    def _suggestion(self, choice, label, position=None):
        prefix = '%d.' % position if position else ''
        raw = 'offer.%s.%s%s.%s' % (self.telnyx_offer_key, prefix, choice, self._choice_signature(choice, position))
        return {'reply': {'text': label, 'postback_data': base64.b64encode(raw.encode()).decode()}}

    def _rich_cards(self, base, text):
        items = self.telnyx_offer_items or []
        single = self.telnyx_offer_mode == 'card'
        if (self.telnyx_mms_until <= int(time.time()) or len(items) != self.num_media
                or not 1 <= len(items) <= 10 or single != (len(items) == 1)):
            raise ValidationError('Prepare a new offer with a photo for every product.')
        cards = []
        urls = self._mms_urls(media_base(base))
        for index, (item, url) in enumerate(zip(items, urls), 1):
            if not self._mms_file(index):
                raise ValidationError('Prepare a new offer with an available image for each card.')
            cards.append({
                'title': item['title'], 'description': item['price'] + '\n' + text,
                'media': {'height': 'MEDIUM', 'content_info': {'file_url': url}},
                'suggestions': [self._suggestion(*option, position=None if single else index) for option in CHOICES],
            })
        if single:
            return {'standalone_card': {
                'card_orientation': 'VERTICAL', 'thumbnail_image_alignment': 'LEFT', 'card_content': cards[0]}}
        return {'carousel_card': {'card_width': 'MEDIUM', 'card_contents': cards}}

    def _post_telnyx_offer(self, base, text, sender):
        self.ensure_one()
        payload = {'to': self.to_number, 'messaging_profile_id': self.telnyx_sms_profile_sid}
        if self.telnyx_offer_mode == 'sms':
            path = 'messages'
            payload.update({'from': self.from_number, 'text': self.body, 'type': 'SMS'})
        else:
            path = 'messages/rcs'
            content = {'text': self.body}
            if self.telnyx_offer_mode in ('card', 'carousel'):
                content = {'rich_card': self._rich_cards(base, text)}
            payload.update(type='RCS', agent_id=self.from_number, agent_message={'content_message': content})
            if sender:
                payload['sms_fallback'] = {'from': sender, 'text': self.body}
        result = self.env['connect.settings']._telnyx_api_request(
            'POST', path, payload=payload, idempotency_key=self.telnyx_offer_key)
        data = result.get('data') if isinstance(result, dict) else None
        if (not isinstance(data, dict) or has_errors(result)
                or not isinstance(data.get('id'), str)
                or not IDENTIFIER.fullmatch(data['id'])
                or data.get('messaging_profile_id', self.telnyx_sms_profile_sid) != self.telnyx_sms_profile_sid
                or self._pending_delivery_target(data['id'])
                or compat.search_count(self, [('message_sid', '=', data['id'])], limit=1)):
            raise ValidationError('Review the unconfirmed offer in Telnyx.')
        if payload['type'] == 'SMS':
            if not matches_text_receipt(data, 'SMS', self.from_number, self.to_number, self.telnyx_sms_profile_sid):
                raise ValidationError('Review the unconfirmed offer in Telnyx.')
        else:
            check_message_destination(data, 'RCS', self.from_number, self.to_number)
        self.write({'message_sid': data['id'], 'status': text_target(data).get('status', 'queued')})

    def _current_offer_lead(self):
        self.ensure_one()
        lead = self.env['crm.lead'].sudo().browse(self.res_id).exists()
        return (lead and lead.active and lead.company_id == self.telnyx_offer_company
                and lead.phone_normalized == self.to_number and lead.partner_id == self.partner
                and (not self.telnyx_offer_items or self.telnyx_offer_items[0].get(
                    'partner_id', self.partner.id) == lead.partner_id.id))

    def _telnyx_allow_reply_fallback(self):
        # Never rematch a stale offer to the lead via general CRM routing.
        return not self.telnyx_offer_mode and super()._telnyx_allow_reply_fallback()

    def _telnyx_document_exists(self):
        return super()._telnyx_document_exists() and (not self.telnyx_offer_mode or self._current_offer_lead())

    def _receive_offer_reply(self, payload, matched):
        if not self.env['connect.call']._telnyx_signed_event() or not matched:
            return
        key, slot, choice, signature = matched.groups()
        position = int(slot) if slot else None
        row = self.sudo().search([('telnyx_offer_key', '=', key)], limit=2)
        origin, dest = payload.get('from'), payload.get('to')
        if (len(row) != 1 or row.telnyx_offer_mode != ('carousel' if position else 'card')
                or (position and position > len(row.telnyx_offer_items or []))
                or row.res_model != 'crm.lead' or row.message_type != 'RCS'
                or row.direction != 'outgoing' or payload.get('direction') != 'inbound'
                or payload.get('record_type', 'message') != 'message' or payload.get('id') == row.message_sid
                or not isinstance(payload.get('id'), str) or not IDENTIFIER.fullmatch(payload['id'])
                or payload.get('messaging_profile_id') != row.telnyx_sms_profile_sid
                or not isinstance(origin, dict) or origin.get('phone_number') != row.to_number
                or not isinstance(dest, list) or len(dest) != 1 or not isinstance(dest[0], dict)
                or dest[0].get('agent_id') != row.from_number
                or not hmac.compare_digest(signature, row._choice_signature(choice, position))):
            return
        if not row._current_offer_lead():
            return
        # The submitting worker holds the message lock during the carrier request.
        # Store validated choices independently, without the phone or message body.
        pending = self.env['connect.telnyx.delivery'].sudo()
        installation = self.env['connect.settings']._telnyx_installation_key()
        if not row.message_sid:
            pending.with_context({}).create({
                'event_type': 'offer.reply', 'sid': key, 'installation': installation,
                'payload': {'id': payload['id'], 'token': matched.group(0)}})
            return
        for earlier in pending.search([('event_type', '=', 'offer.reply'), ('sid', '=', key),
                                       ('installation', '=', installation)], order='id'):
            earlier._apply_pending(self)
            earlier.unlink()
        row._record_offer_choice(slot, choice)

    def _record_offer_choice(self, slot, choice):
        row = self
        position = int(slot) if slot else None
        # A concurrent write retries under Odoo's transaction isolation.
        row.flush(['telnyx_offer_reply', 'telnyx_offer_answers'])
        row.env.cr.execute('SELECT id FROM connect_message WHERE id=%s FOR UPDATE', (row.id,))
        if not row.env.cr.fetchone():
            return
        compat.invalidate_recordset(row, ['telnyx_offer_reply', 'telnyx_offer_answers'])
        answers = row.telnyx_offer_answers or {}
        if (position and slot in answers) or (not position and row.telnyx_offer_reply):
            return
        now = fields.Datetime.now()
        values = {}
        if position:
            values['telnyx_offer_answers'] = {
                **answers, slot: {'choice': choice, 'at': fields.Datetime.to_string(now)}}
        if not row.telnyx_offer_reply:
            values.update(telnyx_offer_reply=choice, telnyx_offer_at=now)
        row.write(values)

    @api.model
    def _telnyx_receive(self, event):
        data = event.get('data') if isinstance(event, dict) else None
        payload = data.get('payload') if isinstance(data, dict) else None
        channel = payload.get('type') if isinstance(payload, dict) else None
        is_rcs = isinstance(channel, str) and channel.isascii() and channel.upper() == 'RCS'
        if is_rcs and data.get('event_type') == 'message.received':
            body = payload.get('body')
            suggestion = body.get('suggestion_response') if isinstance(body, dict) else None
            value = suggestion.get('postback_data') if isinstance(suggestion, dict) else None
            if isinstance(value, str) and len(value) <= 2048:
                if not value.startswith('offer.'):
                    try:
                        value = base64.b64decode(value, validate=True).decode('ascii')
                    except (binascii.Error, ValueError):
                        value = ''
                if value.startswith('offer.'):
                    self._receive_offer_reply(payload, TOKEN.fullmatch(value))
                    return ''
        if (isinstance(payload, dict) and data.get('event_type') in ('message.sent', 'message.finalized', 'message.read')
                and isinstance(payload.get('id'), str) and payload['id']):
            offer = self.sudo().search([
                ('message_sid', '=', payload['id']), ('telnyx_offer_mode', '!=', False)], limit=1)
            # The shared delivery handlers validate channel, direction and every
            # supplied address for both single-object and list recipients.
            if offer and (not self.env['connect.call']._telnyx_signed_event()
                          or payload.get('messaging_profile_id') != offer.telnyx_sms_profile_sid):
                return ''
        return super()._telnyx_receive(event)


class PendingOfferReply(models.Model):
    _inherit = 'connect.telnyx.delivery'

    event_type = fields.Selection(selection_add=[('offer.reply', 'Offer reply')], ondelete={'offer.reply': 'cascade'})

    def _apply_pending(self, messages):
        if self.event_type != 'offer.reply':
            return super()._apply_pending(messages)
        row = messages.sudo().search([('telnyx_offer_key', '=', self.sid)], limit=2)
        if len(row) != 1 or not row.message_sid:
            return False
        if not row._current_offer_lead():
            return True
        # Earlier arrivals might already be scheduled for a later cron pass.
        for event in self.search([('event_type', '=', 'offer.reply'), ('sid', '=', self.sid),
                                  ('installation', '=', self.installation), ('id', '<=', self.id)], order='id'):
            if row.message_sid == event.payload['id']:
                continue
            key, slot, choice, signature = TOKEN.fullmatch(event.payload['token']).groups()
            expected = row._choice_signature(choice, int(slot) if slot else None)
            if key == self.sid and hmac.compare_digest(expected, signature):
                row._record_offer_choice(slot, choice)
        return True
