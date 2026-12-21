import re

from odoo import api, fields, models, tools
from odoo.exceptions import AccessError, UserError

from ..models.texml_response import Dial, VoiceResponse
from ..models.whatsapp_call import CHECK, MISSING, VOICE_FIELDS, country


class Composer(models.TransientModel):
    _inherit = 'connect.telnyx.whatsapp_composer'

    voice_state = fields.Selection([
        ('granted', 'Permitted now'), ('pending', 'Waiting for customer'), ('denied', 'Customer declined'),
        ('revoked', 'Permission revoked'), ('expired', 'Permission expired or expiring'),
        ('limited', 'Calling restricted'), ('disabled', 'Calling disabled by Telnyx'),
        ('unknown', 'Permission unavailable'), ('review', 'Check the call in Telnyx before trying again'),
        ('submitted', 'Submitted')], readonly=True, copy=False, string='Call permission')
    voice_checked = fields.Datetime('Checked at', readonly=True, copy=False)
    voice_review = fields.Char(copy=False, groups='base.group_no_one')

    @api.model_create_multi
    def create(self, vals_list):
        if (any(VOICE_FIELDS.intersection(vals) for vals in vals_list)
                or any('default_' + key in self.env.context for key in VOICE_FIELDS)):
            raise AccessError(CHECK)
        return super().create(vals_list)

    def write(self, vals):
        if VOICE_FIELDS.intersection(vals) or self.filtered('voice_state'):
            raise AccessError(CHECK)
        return super().write(vals)

    def _voice_action(self):
        return {'type': 'ir.actions.act_window', 'name': 'WhatsApp voice call',
                'res_model': self._name, 'res_id': self.id, 'target': 'new',
                'views': [(self.env.ref('connect_telnyx.view_wa_voice_composer').id, 'form')]}

    def _voice_route(self):
        self.ensure_one()
        self.check_access('write')
        if (self.create_uid != self.env.user or self.res_model != 'res.partner' or not self.res_id
                or not self.env.user.has_group('connect.group_user') or self.sudo().ai_profile_id
                or self.body or self.template_id or self.voice_state in ('review', 'submitted')):
            raise AccessError(CHECK)
        partner = self.env['res.partner'].browse(self.res_id).exists()
        if not partner or partner._wa_number() != self.phone:
            raise UserError(CHECK)
        sender = self.whatsapp_sender_id
        sender.check_access('read')
        line = sender._voice_number()
        settings = self.env['connect.settings']
        actor = self.env.user.connect_user
        if (not actor or settings._get_originate_provider() != 'telnyx' or actor.telnyx_whatsapp_sender_id != sender
                or actor.telnyx_outgoing_callerid.number != sender.number or self.phone == sender.number
                or 'client' not in actor._telnyx_call_methods() or not settings.sudo().get_param('telnyx_verify_requests')):
            raise UserError(MISSING)
        self.env['oduist.license'].check_license('connect', silent=False)
        self.env['connect.telnyx.ai.messaging']._check_manual_sender('whatsapp', sender)
        regions = settings.sudo().get_param('telnyx_outbound_destinations') or ''
        allowed = {r.strip().upper() for r in re.split('[,;]', regions) if r.strip()}
        if allowed and '*' not in allowed and country(self.phone) not in allowed:
            raise UserError('This destination is outside the configured outbound countries.')
        return tools.hmac(self.sudo().env, 'connect.telnyx.wa.voice', (
            self.id, self.env.uid, partner.id, self.phone, self.env.company.id, actor.id, actor.telnyx_client_username,
            sender.id, sender.number, sender.phone_number_id, line.id))

    def _lock_voice(self):
        self.ensure_one()
        self.check_access('write')
        self.env.cr.execute('SELECT id FROM connect_telnyx_whatsapp_composer WHERE id=%s FOR UPDATE', [self.id])
        if not self.env.cr.fetchone():
            raise UserError(CHECK)

    def _check_voice(self, confirm=False):
        review = self._voice_route()
        if confirm and (self.voice_state != 'granted' or not self.voice_checked
                        or (fields.Datetime.now() - self.voice_checked).total_seconds() > 120
                        or review != self.sudo().voice_review):
            raise UserError(CHECK)
        try:
            result = self.whatsapp_sender_id._voice_permission(self.phone)
        except UserError:
            result = 'unknown'
        super(Composer, self.sudo()).write({
            'voice_state': result, 'voice_review': review if result == 'granted' else False,
            'voice_checked': fields.Datetime.now()})
        return result == 'granted'

    def action_check_voice_permission(self):
        self._lock_voice()
        self._check_voice()
        return self._voice_action()

    def action_start_voice(self):
        self._lock_voice()
        if not self._check_voice(confirm=True):
            return self._voice_action()
        result = self.env['connect.settings']._originate_telnyx(
            self.phone, self.res_model, self.res_id, self.env.user, {'telnyx_method': 'client'}, voice=self)
        super().write({'voice_state': 'submitted' if result else 'review'})
        return {'type': 'ir.actions.act_window_close'} if result else self._voice_action()

    def _voice_xml(self, status_url, seconds):
        response = VoiceResponse()
        sender = self.whatsapp_sender_id.number
        dial = response.append(Dial(callerId=sender, timeLimit=seconds))
        dial.sip('sip:%s@whatsapp-%s.sip.telnyx.com' % (self.phone, sender[1:]),
                 statusCallback=status_url, statusCallbackEvent='initiated answered completed')
        return str(response)
