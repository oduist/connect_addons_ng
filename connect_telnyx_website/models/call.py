from urllib.parse import parse_qsl, quote, urlencode
from xml.etree import ElementTree as ET

from odoo import api, fields, models
from odoo.exceptions import UserError

from .session import VISITOR


class Call(models.Model):
    _inherit = 'connect.call'

    telnyx_website_id = fields.Many2one(
        'website', string='Website', readonly=True, copy=False, ondelete='set null', index=True)

    @api.model
    def _telnyx_scoped_partner(self, party, company):
        if party == VISITOR:
            return self.env['res.partner']
        return super()._telnyx_scoped_partner(party, company)

    def create_partner_button(self):
        if self.telnyx_website_id and not self.partner:
            return {
                'type': 'ir.actions.act_window', 'res_model': 'res.partner', 'view_mode': 'form',
                'context': {'connect_call_id': self.id},
            }
        return super().create_partner_button()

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
        if self.telnyx_website_id:
            raise UserError(self.env._('A browser visitor has no return phone number.'))
        return super().redial()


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
        # Gather callbacks contain the transport From/To again. Resolve the
        # site from the signed root before an IVR branch looks up the caller.
        calls = self.env['connect.call']
        if calls._telnyx_signed_event():
            sid = request.get('CallSid')
            call = calls._telnyx_call_for_sid(sid)
            if call.telnyx_website_id and call.telnyx_call_sid == sid:
                request = self.env['connect.telnyx.website.session']._inbound(request, call.called)
        return super().gather_action(flow_id, request)
