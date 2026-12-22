from urllib.parse import parse_qsl, quote, urlencode
from xml.etree import ElementTree as ET

from odoo import api, fields, models
from odoo.exceptions import UserError

from .session import VISITOR


class Call(models.Model):
    _inherit = 'connect.call'

    telnyx_website_id = fields.Many2one(
        'website', string='Website', readonly=True, copy=False, ondelete='set null', index=True)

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
            return {}
        return super().telnyx_caller(number)
