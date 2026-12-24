"""Short links are opt-in. Track only the first observation of each event type."""

import re
from datetime import datetime, timedelta, timezone

from odoo import api, fields, models
from odoo.exceptions import ValidationError

from .catalog import ADMIN
from .twilio_api import valid_sid

OBSERVED = {'link-preview': 'twilio_link_previewed', 'link-click': 'twilio_link_clicked'}


class ShortLinks(models.Model):
    _inherit = 'connect.message'

    twilio_shorten_urls = fields.Boolean('Shortening requested', readonly=True, copy=False)
    twilio_link_domain_sid = fields.Char('Short link domain SID', readonly=True, copy=False, groups=ADMIN)
    twilio_link_previewed = fields.Datetime('First link preview', readonly=True, copy=False)
    twilio_link_clicked = fields.Datetime('First link click', readonly=True, copy=False)

    @api.model
    def _check_shortening(self, company, whatsapp, service_sid, body, content_sid, send_at=None):
        service = self.env['connect.settings'].sudo().with_company(company)._delivery_service(whatsapp)
        if (not service or not service_sid or service.sid != service_sid or content_sid
                or not re.search(r'https?://[^\s]+', body or '', re.IGNORECASE)):
            raise ValidationError('Use a linked service and a message body with a link for URL shortening.')
        service._check_delivery_service(company)
        return service._shortening_domain(send_at)

    def _check_retry_service(self):
        super()._check_retry_service()
        for msg in self.filtered('twilio_shorten_urls'):
            choice = self.env['connect.settings'].sudo().with_company(
                msg.twilio_company_id or self.env.company)._delivery_service(msg.message_type == 'WhatsApp')
            if not choice or choice.link_domain_verified != msg.sudo().twilio_link_domain_sid:
                raise ValidationError('The link domain changed. Review the link in a new message.')

    def _twilio_matchable(self):
        # The Message resource does not prove which shortening policy was requested.
        return not self.twilio_shorten_urls and super()._twilio_matchable()


class LinkEvent(models.Model):
    _inherit = 'connect.twilio.message.event'

    link_time = fields.Datetime()

    @api.model
    def _ingest_link(self, data):
        account = data.get('account_sid')
        sid = data.get('sms_sid')
        service = data.get('messaging_service_sid')
        kind = 'link-' + str(data.get('event_type'))
        if (not valid_sid(account, 'AC') or account != self.env['connect.settings'].get_param('account_sid')
                or not valid_sid(sid, '(?:SM|MM)') or not valid_sid(service, 'MG') or kind not in OBSERVED
                or any(not isinstance(data.get(k), str) or not 1 <= len(data[k]) <= 160
                       for k in ('from', 'to', 'click_time'))):
            return False
        try:
            when = datetime.fromisoformat(data['click_time'].replace('Z', '+00:00'))
            if not when.tzinfo:
                return False
            when = when.astimezone(timezone.utc).replace(tzinfo=None, microsecond=0)
        except (ValueError, OverflowError):
            return False
        if when > fields.Datetime.now() + timedelta(minutes=5):
            return False
        event = self._claim(account, sid, kind)
        if event:
            event.write({'verified': True, 'sender': data['from'], 'recipient': data['to'],
                         'service_sid': service, 'link_time': when})
            event._apply()
        return True

    def _apply_link(self, msg):
        self.ensure_one()
        try:
            if (not self.verified or not self.link_time or not msg.twilio_shorten_urls or msg.twilio_deleted
                    or self.service_sid != msg.messaging_service_sid
                    or self.link_time < msg.create_date - timedelta(minutes=5)):
                raise ValidationError('Unexpected link callback.')
            data = msg._service_identity(self.service_sid, self.sender, self.recipient, signed=True)
        except ValidationError:
            self.unlink()
            return
        field = OBSERVED[self.status]
        if not msg[field]:
            msg.write(dict(data, **{field: self.link_time}))
            self.env['connect.settings'].connect_reload_view('connect.message')
        self.write({'processed': True, 'sender': False, 'recipient': False})
