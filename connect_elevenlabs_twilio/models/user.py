# -*- coding: utf-8 -*-

import logging

from jinja2.exceptions import TemplateError

from odoo import models, fields, release, api
from odoo.exceptions import UserError

logger = logging.getLogger(__name__)


class ElevenLabsUser(models.Model):
    _inherit = 'connect.user'

    elevenlabs_enabled = fields.Boolean(compute='_get_elevenlabs_enabled')
    voicemail_prompt_file = fields.Many2one('connect.elevenlabs_file', ondelete='set null', copy=False)
    if release.version_info[0] >= 17.0:
        voicemail_prompt_widget = fields.Html(related='voicemail_prompt_file.preview_audio')
    else:
        voicemail_prompt_widget = fields.Char(related='voicemail_prompt_file.preview_audio')

    def _get_elevenlabs_enabled(self):
        elevenlabs_enabled = self.env['connect.settings'].sudo().get_param('elevenlabs_enabled')
        for rec in self:
            rec.elevenlabs_enabled = elevenlabs_enabled

    @api.constrains('voicemail_prompt', 'voicemail_enabled')
    def _generate_elevenlabs_voicemail_prompt(self):
        elevenlabs_enabled = self.env['connect.settings'].sudo().get_param('elevenlabs_enabled')
        for rec in self:
            if elevenlabs_enabled and rec.voicemail_enabled:
                try:
                    voicemail_prompt = rec.render_voicemail_prompt()
                except (TemplateError, UserError, ArithmeticError, AttributeError, LookupError,
                        TypeError, ValueError) as error:
                    # Twilio records after the tone if the prompt is broken. Saving must stay possible.
                    logger.warning('Voicemail prompt of Connect user %s failed (%s)', rec.id, type(error).__name__)
                    voicemail_prompt = ''
                self.env['connect.elevenlabs_file']._store_prompt(rec, 'voicemail_prompt_file', voicemail_prompt)

    def unlink(self):
        files = self.sudo().voicemail_prompt_file
        result = super().unlink()
        files._remove_unused_prompts()
        return result

    def get_voicemail_prompt(self, response):
        try:
            self = self.sudo()
            if not self.env['connect.settings'].sudo().get_param('elevenlabs_enabled'):
                return super().get_voicemail_prompt(response)
            audio = self.voicemail_prompt_file
            # The text also depends on the user's name and other fields.
            if not audio.filename or not audio.file or audio.text != self.render_voicemail_prompt():
                return super().get_voicemail_prompt(response)
            response.play(audio.get_file_url())
        except Exception as error:
            logger.warning('Prompt unavailable (%s)', type(error).__name__)
            return super().get_voicemail_prompt(response)
