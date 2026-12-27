from odoo import _ as translate
from urllib.parse import parse_qsl, quote, urlencode
from xml.etree import ElementTree as ET

from odoo import api, fields, models
from odoo.exceptions import UserError

from .session import HANGUP, VISITOR


class Call(models.Model):
    _inherit = 'connect.call'

    telnyx_website_id = fields.Many2one(
        'website', string='Website', readonly=True, copy=False, ondelete='set null', index=True)
    telnyx_website_visitor = fields.Boolean('Website visitor', compute='_compute_website_visitor')

    @api.model
    def _telnyx_scoped_partner(self, party, company):
        if party == VISITOR:
            return self.env['res.partner']
        return super()._telnyx_scoped_partner(party, company)

    @api.depends('telnyx_website_id', 'telnyx_logged', 'direction', 'caller')
    def _compute_website_visitor(self):
        # The website link is cleared when an administrator deletes the site.
        for call in self:
            call.telnyx_website_visitor = bool(call.telnyx_website_id or (
                call.telnyx_logged and call.direction == 'incoming' and call.caller == VISITOR))

    def _get_contact_number(self):
        if self.telnyx_website_visitor:
            return False
        return super()._get_contact_number()

    @api.model
    def _flow_step(self, token, request):
        params = self.env['connect.telnyx.website.session']._route_callback(request)
        if params is None:
            return HANGUP
        return super()._flow_step(token, params)

    def _website_dial(self, content):
        """Present the DID on SIP and the non-dialable visitor label on the web phone."""
        self.ensure_one()
        root = ET.fromstring(str(content))
        for dial in root.iter('Dial'):
            if dial.get('callerId') == VISITOR:
                dial.set('callerId', self.called)
            for sip in dial.findall('Sip'):
                dial.set('fromDisplayName', VISITOR)
                uri, _, query = (sip.text or '').partition('?')
                if not uri.endswith('@sip.telnyx.com'):
                    continue
                headers = [(key, value) for key, value in parse_qsl(query)
                           if key.lower() not in ('x-from', 'x-partner', 'x-callername')]
                headers.append(('X-From', VISITOR))
                sip.text = uri + '?' + urlencode(headers, quote_via=quote)
        return ET.tostring(root, encoding='unicode')

    def redial(self):
        if self.telnyx_website_visitor:
            raise UserError(translate('A browser visitor has no return phone number.'))
        return super().redial()


class Channel(models.Model):
    _inherit = 'connect.channel'

    def _telnyx_notification_caller(self):
        # The SIP leg presents our published number, not the visitor.
        if self.call.telnyx_website_visitor:
            return VISITOR
        return super()._telnyx_notification_caller()

    def _replace_leg(self, leg, response):
        # Blind transfers update the parent via REST, outside the webhook controller.
        call = leg.call
        if call.telnyx_website_visitor and call.telnyx_call_sid == leg.sid and '<Sip' in str(response):
            response = call._website_dial(response)
        return super()._replace_leg(leg, response)


class User(models.Model):
    _inherit = 'connect.user'

    @api.model
    def telnyx_caller(self, number):
        if number == VISITOR:
            self._telnyx_operator()
            return {}
        return super().telnyx_caller(number)


class Callflow(models.Model):
    _inherit = 'connect.telnyx.callflow'

    @api.model
    @api.private
    def gather_action(self, flow_id, request):
        params = self.env['connect.telnyx.website.session']._route_callback(request)
        if params is None:
            return HANGUP
        return super().gather_action(flow_id, params)
