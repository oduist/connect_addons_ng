import base64
import binascii
import hmac
import re
import time

from odoo import api, fields, models, tools
from odoo.exceptions import AccessError, ValidationError
from odoo.addons.connect_telnyx.models.ai_results import IDENTIFIER
from odoo.addons.connect_telnyx.models.mms import media_base


CHOICES = [('yes', 'Interested'), ('details', 'Need details'), ('no', 'Not now')]
TOKEN = re.compile(r'offer\.([0-9a-f]{32})\.(yes|details|no)\.([0-9a-f]{24})')
PREFIX = 'telnyx_offer_'


class Message(models.Model):
    _inherit = 'connect.message'

    telnyx_offer_company = fields.Many2one('res.company', readonly=True, copy=False, index=True)
    telnyx_offer_product = fields.Many2one('product.product', readonly=True, copy=False)
    telnyx_offer_title = fields.Char('Product', readonly=True, copy=False)
    telnyx_offer_price = fields.Char('Catalog price', readonly=True, copy=False)
    telnyx_offer_mode = fields.Selection(
        [('card', 'RCS card'), ('text', 'RCS text'), ('sms', 'SMS')],
        string='Submitted as', readonly=True, copy=False)
    telnyx_offer_key = fields.Char(index='btree_not_null', copy=False, groups='base.group_no_one')
    telnyx_offer_reply = fields.Selection(CHOICES, string='Customer reply', readonly=True, copy=False)
    telnyx_offer_at = fields.Datetime(string='Replied at', readonly=True, copy=False)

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

    def action_retry(self):
        if self.filtered('telnyx_offer_mode'):
            raise ValidationError('Review the delivery in Telnyx before preparing a new offer in CRM.')
        return super().action_retry()

    def _choice_signature(self, choice):
        return tools.hmac(self.env, 'connect.telnyx.rcs.offer', (
            self.id, self.telnyx_offer_key, self.res_id, self.telnyx_offer_company.id,
            self.from_number, self.to_number, self.telnyx_sms_profile_sid, choice))[:24]

    def _suggestion(self, choice, label):
        raw = 'offer.%s.%s.%s' % (self.telnyx_offer_key, choice, self._choice_signature(choice))
        return {'reply': {'text': label, 'postback_data': base64.b64encode(raw.encode()).decode()}}

    def _post_telnyx_offer(self, base, text, sender):
        self.ensure_one()
        payload = {'to': self.to_number, 'messaging_profile_id': self.telnyx_sms_profile_sid}
        if self.telnyx_offer_mode == 'sms':
            path = 'messages'
            payload.update({'from': self.from_number, 'text': self.body, 'type': 'SMS'})
        else:
            path = 'messages/rcs'
            content = {'text': self.body}
            if self.telnyx_offer_mode == 'card':
                if self.telnyx_mms_until <= int(time.time()) or not self._mms_file(1):
                    raise ValidationError('Prepare a new card with an available image.')
                card = {
                    'title': self.telnyx_offer_title, 'description': self.telnyx_offer_price + '\n' + text,
                    'media': {'height': 'MEDIUM', 'content_info': {'file_url': self._mms_urls(media_base(base))[0]}},
                    'suggestions': [self._suggestion(*item) for item in CHOICES],
                }
                content = {'rich_card': {'standalone_card': {
                    'card_orientation': 'VERTICAL', 'thumbnail_image_alignment': 'LEFT', 'card_content': card}}}
            payload.update(type='RCS', agent_id=self.from_number, agent_message={'content_message': content})
            if sender:
                payload['sms_fallback'] = {'from': sender, 'text': self.body}
        result = self.env['connect.settings']._telnyx_api_request(
            'POST', path, payload=payload, idempotency_key=self.telnyx_offer_key)
        data = result.get('data') if isinstance(result, dict) else None
        if (not isinstance(data, dict) or data.get('errors') or not isinstance(data.get('id'), str)
                or not IDENTIFIER.fullmatch(data['id'])
                or data.get('messaging_profile_id', self.telnyx_sms_profile_sid) != self.telnyx_sms_profile_sid):
            raise ValidationError('Review the unconfirmed offer in Telnyx.')
        self.write({'message_sid': data['id'], 'status': 'queued'})

    def _receive_offer_reply(self, payload, matched):
        if not self.env['connect.call']._telnyx_signed_event() or not matched:
            return
        key, choice, signature = matched.groups()
        row = self.sudo().search([('telnyx_offer_key', '=', key)], limit=2)
        origin, dest = payload.get('from'), payload.get('to')
        if (len(row) != 1 or row.telnyx_offer_mode != 'card' or row.telnyx_offer_reply
                or row.res_model != 'crm.lead' or row.message_type != 'RCS' or not row.message_sid
                or row.direction != 'outgoing' or payload.get('direction') != 'inbound'
                or not isinstance(payload.get('id'), str) or not IDENTIFIER.fullmatch(payload['id'])
                or payload.get('messaging_profile_id') != row.telnyx_sms_profile_sid
                or not isinstance(origin, dict) or origin.get('phone_number') != row.to_number
                or not isinstance(dest, list) or len(dest) != 1 or not isinstance(dest[0], dict)
                or dest[0].get('agent_id') != row.from_number
                or not hmac.compare_digest(signature, row._choice_signature(choice))):
            return
        lead = self.env['crm.lead'].sudo().browse(row.res_id).exists()
        if (not lead or not lead.active or lead.company_id != row.telnyx_offer_company
                or lead.phone_normalized != row.to_number or lead.partner_id != row.partner):
            return
        # A concurrent write retries under Odoo's transaction isolation.
        row.env.cr.execute('SELECT telnyx_offer_reply FROM connect_message WHERE id=%s FOR UPDATE', (row.id,))
        result = row.env.cr.fetchone()
        if result and not result[0]:
            row.write({'telnyx_offer_reply': choice, 'telnyx_offer_at': fields.Datetime.now()})

    @api.model
    def _telnyx_receive(self, event):
        data = event.get('data') if isinstance(event, dict) else None
        payload = data.get('payload') if isinstance(data, dict) else None
        if isinstance(payload, dict) and data.get('event_type') == 'message.received' and payload.get('type') == 'RCS':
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
        if (isinstance(payload, dict) and data.get('event_type') in ('message.sent', 'message.finalized')
                and isinstance(payload.get('id'), str) and payload['id']):
            offer = self.sudo().search([
                ('message_sid', '=', payload['id']), ('telnyx_offer_mode', '!=', False)], limit=1)
            if offer and (not self.env['connect.call']._telnyx_signed_event()
                          or payload.get('messaging_profile_id') != offer.telnyx_sms_profile_sid):
                return ''
        return super()._telnyx_receive(event)
