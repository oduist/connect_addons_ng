"""RCS Content permissions, fallback representations and operator preview."""

import json
import re

from odoo.addons.connect.compat import check_access
from odoo import api, fields, models
from odoo.exceptions import ValidationError

from .catalog import TEMPLATE
from .content_types import parsed, representations
from .message_content_template import language_subtag
from .twilio_api import account_sid, messaging_client, request, revision, valid_sid

VARIABLE = re.compile(r'{{\s*([\w.-]+)\s*}}')
TYPES = ('twilio/card', 'twilio/carousel', 'twilio/media', 'twilio/text')


def display(text, variables):
    return VARIABLE.sub(lambda m: variables.get(m.group(1)) or m[0], text or '')


class RcsContent(models.Model):
    _inherit = TEMPLATE

    twilio_for_rcs = fields.Boolean('Offer for RCS', copy=False,
        help='Allow agents to send this template over RCS with an SMS or MMS alternative.')

    @api.constrains('twilio_for_rcs', 'sender_id')
    def _check_rcs_content(self):
        for rec in self.filtered('twilio_for_rcs'):
            rec._rcs_representations()

    def write(self, vals):
        if 'twilio_for_rcs' not in vals and any(key in vals for key in ('sid', 'twilio_account_sid')):
            # Catalog imports include unchanged IDs. Keep the opt-in only for an identical binding.
            changed = self.filtered(lambda rec: rec.twilio_for_rcs and (
                vals.get('sid', rec.sid) != rec.sid
                or vals.get('twilio_account_sid', rec.twilio_account_sid) != rec.twilio_account_sid))
            if changed:
                super(RcsContent, changed).write(dict(vals, twilio_for_rcs=False))
                self -= changed
        return super().write(vals) if self else True

    def _rcs_representations(self):
        self.ensure_one()
        check_access(self, 'read')
        if (not self.twilio_for_rcs or not valid_sid(self.sid, 'HX') or self.sender_id
                or self.twilio_account_sid != account_sid(self.env)
                or self.content_type not in TYPES or self.status == 'missing'):
            raise ValidationError('Select a published RCS template from the active account with no WhatsApp sender.')
        types = representations(self.sudo())
        if set(types) - set(TYPES) or not {'twilio/text', 'twilio/media'}.intersection(types):
            raise ValidationError('Use RCS content with an SMS text or MMS media alternative.')
        if 'twilio/card' in types and 'twilio/carousel' in types:
            raise ValidationError('Choose a single rich representation for this template.')
        return types

    def _rcs_preview(self, raw=None, *, submit=False):
        types = self._rcs_representations()
        names = sorted(set(VARIABLE.findall(json.dumps(types, ensure_ascii=False))))
        values = parsed(raw, 'Content variables')
        if any(not isinstance(value, str) for value in values.values()) or set(values) - set(names):
            raise ValidationError('Use only the named text variables of this RCS template.')
        if submit and any(not values.get(key, '').strip() for key in names):
            raise ValidationError('Fill in each RCS template variable. Sample values are never sent.')
        text = types.get('twilio/text', {}).get('body')
        media = types.get('twilio/media', {})
        rich = types.get('twilio/card') or types.get('twilio/carousel') or media
        parts = [rich.get(field) for field in ('title', 'body', 'subtitle') if rich.get(field)]
        if rich.get('actions'):
            parts.append(' · '.join(a['title'] for a in rich['actions'] if a.get('title')))
        primary = display('\n'.join(filter(None, parts)) or text or self.friendly_name, values)
        alternatives = []
        if text:
            alternatives.append('SMS   ' + display(text, values))
        if media:
            alternatives.append('MMS   ' + display(media.get('body') or 'Media', values))
        return {
            'primary': primary, 'fallback': '\n'.join(alternatives), 'media': bool(media),
            'keys': names, 'revision': revision(self.sid, self.content_type, types),
            'variables': json.dumps(values, ensure_ascii=False, sort_keys=True) if values else False,
        }

    def _rcs_verify_content(self, client):
        types = self._rcs_representations()
        row = request('RCS Content check', client.content.v1.contents(self.sid).fetch)
        tag = self.twilio_language_tag or language_subtag(self.language.code)
        if (row.sid != self.sid or row.account_sid != self.twilio_account_sid or row.types != types
                or row.language != tag):
            raise ValidationError('The RCS template changed in Twilio. Refresh Content and review the message.')


class RcsTemplateSend(models.Model):
    _inherit = 'connect.message'

    @api.model
    def _rcs_content(self, sid, variables, model, expected):
        if not valid_sid(sid, 'HX'):
            raise ValidationError('Select a valid RCS Content SID.')
        template = self.env[TEMPLATE].search([
            ('sid', '=', sid), ('twilio_account_sid', '=', account_sid(self.env))], limit=2)
        if len(template) != 1 or template.model_id and template.model_name != model:
            raise ValidationError('Choose one RCS template for this document type.')
        data = template._rcs_preview(variables, submit=True)
        if expected and expected != data['revision']:
            raise ValidationError('The RCS template changed. Review it in a new message.')
        template._rcs_verify_content(messaging_client(self.env['connect.settings']))
        return data
