"""Opt-in WhatsApp Business Calling on a Telnyx-owned TeXML line."""
from odoo.addons.connect import compat
import re
import time
from urllib.parse import quote

import phonenumbers
import requests

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError

from .flow_graph import E164


ADMIN = 'connect.group_admin'
CHECK = 'Check WhatsApp permission again from the current contact.'
MISSING = 'Use your assigned WhatsApp voice sender, matching caller ID and active Telnyx web phone.'
UNAVAILABLE = 'Unable to verify WhatsApp calling. Review the sender and Meta access with your administrator.'
VOICE_FIELDS = {'voice_state', 'voice_checked', 'voice_review'}
RESTRICTED = {'US', 'CA', 'EG', 'VN', 'NG'}


def country(number):
    if not E164.fullmatch(number or ''):
        return None
    try:
        return phonenumbers.region_code_for_number(phonenumbers.parse(number))
    except phonenumbers.NumberParseException:
        return None


def permission_state(reply):
    if not isinstance(reply, dict) or reply.get('messaging_product') != 'whatsapp':
        return 'unknown'
    permission = reply.get('permission')
    if not isinstance(permission, dict):
        return 'unknown'
    state = permission.get('status')
    if state in ('pending', 'expired', 'denied', 'revoked'):
        return state
    actions = reply.get('actions')
    if state != 'granted' or not isinstance(actions, list):
        return 'unknown'
    allowed = [action.get('can_perform_action') for action in actions
               if isinstance(action, dict) and action.get('action_name') == 'start_call']
    if len(allowed) != 1 or allowed[0] is not True:
        return 'limited' if len(allowed) == 1 and allowed[0] is False else 'unknown'
    expiry = permission.get('expiration_time')
    if 'expiration_time' in permission:
        if type(expiry) is not int:
            return 'unknown'
        if expiry <= time.time() + 60:
            return 'expired'
    return 'granted'


class Sender(models.Model):
    _inherit = 'connect.telnyx.whatsapp_sender'

    voice_pilot = fields.Boolean('Enable WhatsApp voice pilot', default=False, copy=False, groups=ADMIN)
    voice_checked = fields.Datetime('Calling checked', readonly=True, copy=False, groups=ADMIN)

    def _calling_status(self):
        self.ensure_one()
        settings = self.env['connect.settings'].sudo()
        settings._telnyx_check_binding()
        if not E164.fullmatch(self.number or ''):
            raise UserError(MISSING)
        path = 'whatsapp/phone_numbers/%s/calling_settings' % quote(self.number, safe='')
        reply = settings._telnyx_api_request('GET', path, timeout=6)
        data = reply.get('data') if isinstance(reply, dict) and not reply.get('errors') else None
        if (not isinstance(data, dict) or data.get('phone_number') != self.number
                or type(data.get('enabled')) is not bool):
            raise UserError(UNAVAILABLE)
        return data['enabled']

    def action_check_voice(self):
        self.ensure_one()
        compat.check_access(self, 'write')
        if not self.env.user.has_group(ADMIN):
            raise AccessError('Only a Connect administrator can review a voice sender.')
        enabled = self._calling_status()
        values = {'calling_enabled': enabled, 'voice_checked': fields.Datetime.now()}
        if not enabled:
            values['voice_pilot'] = False
        self.write(values)
        return True

    def _meta_get(self, endpoint, params):
        settings = self.env['connect.settings'].sudo()
        token = settings.get_param('telnyx_meta_access_token')
        version = settings.get_param('telnyx_meta_version')
        if (not token or not re.fullmatch(r'v[1-9][0-9]\.0', version or '')
                or not re.fullmatch(r'[0-9]{5,32}', self.phone_number_id or '')):
            raise UserError(UNAVAILABLE)
        url = 'https://graph.facebook.com/%s/%s%s' % (version, self.phone_number_id, endpoint)
        try:
            response = requests.get(url, headers={'Authorization': 'Bearer ' + token},
                                    params=params, timeout=(2, 5), allow_redirects=False)
            result = response.json() if response.status_code == 200 else None
        except (requests.RequestException, ValueError):
            result = None
        if not isinstance(result, dict) or result.get('error'):
            raise UserError(UNAVAILABLE)
        return result

    def _voice_permission(self, recipient):
        if not self._calling_status():
            return 'disabled'
        identity = self._meta_get('', {'fields': 'id,display_phone_number'})
        display = identity.get('display_phone_number')
        if (not isinstance(display, str) or identity.get('id') != self.phone_number_id or
                re.sub(r'[ ().-]', '', display) != self.number):
            return 'unknown'
        return permission_state(self._meta_get('/call_permissions', {'user_wa_id': recipient[1:]}))

    def _voice_number(self):
        line = self.sudo().number_id
        if (not self.sudo().voice_pilot or not self.calling_enabled or not line or not line.active
                or line.released_at or line.inbound_paused or line.is_ignored or not line.destination
                or line.phone_number != self.number or line.routing_company_id != self.env.company
                or self.env.company not in self.env.user.company_ids
                or compat.search_count(self.env['connect.telnyx.number'].sudo().with_context(active_test=True),
                    [('phone_number', '=', self.number)], limit=2) != 1):
            raise UserError(MISSING)
        source = country(self.number)
        if not source or source in RESTRICTED:
            raise UserError('This business number cannot place WhatsApp calls.')
        return line


class Partner(models.Model):
    _inherit = 'res.partner'

    telnyx_wa_voice = fields.Boolean(compute='_compute_wa_voice', groups='connect.group_user')

    @api.depends_context('uid', 'company')
    @api.depends('phone')
    def _compute_wa_voice(self):
        sender = self.env.user.sudo().connect_user.telnyx_whatsapp_sender_id
        for contact in self:
            contact.telnyx_wa_voice = bool(contact.phone and sender.voice_pilot and sender.calling_enabled
                                           and sender.number_id.routing_company_id == self.env.company)

    def _wa_number(self):
        self.ensure_one()
        compat.check_access(self, 'read')
        phone = self._normalize_phone(self.phone) if self.phone else ''
        if (not self.active or (self.company_id and self.company_id != self.env.company)
                or not E164.fullmatch(phone or '') or not country(phone)):
            raise UserError('Use a contact in this company with an international phone number.')
        return phone

    def action_telnyx_wa_call(self):
        self.ensure_one()
        actor = self.env.user.connect_user
        sender = actor.telnyx_whatsapp_sender_id
        if not sender or not self.env.user.has_group('connect.group_user'):
            raise AccessError(MISSING)
        wizard = self.env['connect.telnyx.whatsapp_composer'].with_context({}).create({
            'res_model': self._name, 'res_id': self.id, 'phone': self._wa_number(),
            'whatsapp_sender_id': sender.id})
        wizard._voice_route()
        return wizard._voice_action()


KINDS = [('outbound', 'WhatsApp voice'), ('inbound', 'WhatsApp inbound'),
         ('shared', 'Shared phone and WhatsApp line')]


class Channel(models.Model):
    _inherit = 'connect.channel'

    telnyx_wa_kind = fields.Selection(KINDS, string='WhatsApp routing', readonly=True, copy=False, groups=ADMIN)

    def _wa_mark_inbound_line(self):
        if (self.telnyx_wa_kind or self.technical_direction != 'inbound' or self.caller_pbx_user
                or self.call.direction != 'incoming' or not self.env['connect.call']._telnyx_signed_event()
                or not E164.fullmatch(self.called or '')):
            return
        sender = self.env['connect.telnyx.whatsapp_sender'].sudo().search([
            ('number', '=', self.called), ('voice_pilot', '=', True), ('calling_enabled', '=', True)], limit=1)
        if (sender and sender.number_id.active and sender.number_id.phone_number == self.called
                and sender.number_id.routing_company_id and sender.number_id.routing_company_id == self.call._telnyx_route_company()):
            self.telnyx_wa_kind = 'shared'


class Call(models.Model):
    _inherit = 'connect.call'

    telnyx_wa_kind = fields.Selection(KINDS, compute='_compute_wa_kind', store=True, copy=False,
                                       string='WhatsApp routing')

    @api.depends('channels.telnyx_wa_kind', 'channels.parent_sid')
    def _compute_wa_kind(self):
        for call in self:
            roots = call.channels.filtered(lambda leg: not leg.parent_sid and leg.telnyx_wa_kind)
            call.telnyx_wa_kind = roots.telnyx_wa_kind if len(roots) == 1 else False

    @api.model_create_multi
    def create(self, vals_list):
        if not self.env.su and ('default_telnyx_wa_kind' in self.env.context
                                or any('telnyx_wa_kind' in vals for vals in vals_list)):
            raise AccessError('WhatsApp routing is set by the telephone service.')
        return super().create(vals_list)

    def write(self, vals):
        if not self.env.su and 'telnyx_wa_kind' in vals:
            raise AccessError('WhatsApp routing is set by the telephone service.')
        return super().write(vals)
