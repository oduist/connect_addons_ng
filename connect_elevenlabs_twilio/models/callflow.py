# -*- coding: utf-8 -*-

import logging

from odoo import models, fields, release, api
from odoo.exceptions import ValidationError

logger = logging.getLogger(__name__)


class ElevenLabsCallflow(models.Model):
    _inherit = 'connect.twilio.callflow'

    elevenlabs_enabled = fields.Boolean(compute='_get_elevenlabs_enabled')
    prompt_message_file = fields.Many2one('connect.elevenlabs_file', ondelete='set null', copy=False)
    invalid_input_message_file = fields.Many2one('connect.elevenlabs_file', ondelete='set null', copy=False)
    voicemail_prompt_file = fields.Many2one('connect.elevenlabs_file', ondelete='set null', copy=False)
    if release.version_info[0] >= 17.0:
        prompt_message_widget = fields.Html(related='prompt_message_file.preview_audio', string='prompt_message_widget')
        invalid_input_message_widget = fields.Html(
            related='invalid_input_message_file.preview_audio', string='invalid_input_message_widget')
        voicemail_prompt_widget = fields.Html(
            related='voicemail_prompt_file.preview_audio', string='voicemail_prompt_widget')
    else:
        prompt_message_widget = fields.Char(related='prompt_message_file.preview_audio', string='prompt_message_widget')
        invalid_input_message_widget = fields.Char(
            related='invalid_input_message_file.preview_audio', string='invalid_input_message_widget')
        voicemail_prompt_widget = fields.Char(
            related='voicemail_prompt_file.preview_audio', string='voicemail_prompt_widget')

    def _get_elevenlabs_enabled(self):
        elevenlabs_enabled = self.env['connect.settings'].sudo().get_param('elevenlabs_enabled')
        for rec in self:
            rec.elevenlabs_enabled = elevenlabs_enabled

    @api.constrains('prompt_message')
    def _generate_elevenlabs_prompt_message(self):
        if not self.env['connect.settings'].sudo().get_param('elevenlabs_enabled'):
            return
        for rec in self:
            rec._generate_elevenlabs_file('prompt_message', 'prompt_message_file')

    @api.constrains('invalid_input_message')
    def _generate_elevenlabs_invalid_input_message(self):
        if not self.env['connect.settings'].sudo().get_param('elevenlabs_enabled'):
            return
        for rec in self:
            rec._generate_elevenlabs_file('invalid_input_message', 'invalid_input_message_file')

    @api.constrains('voicemail_prompt')
    def _generate_elevenlabs_voicemail_prompt(self):
        if not self.env['connect.settings'].sudo().get_param('elevenlabs_enabled'):
            return
        for rec in self:
            rec._generate_elevenlabs_file('voicemail_prompt', 'voicemail_prompt_file')

    def _generate_elevenlabs_file(self, prompt_field, file_field):
        self.ensure_one()
        self.env['connect.elevenlabs_file']._store_prompt(self, file_field, self[prompt_field])

    def unlink(self):
        flows = self.sudo()
        files = flows.prompt_message_file | flows.invalid_input_message_file | flows.voicemail_prompt_file
        result = super().unlink()
        files._remove_unused_prompts()
        return result

    def _elevenlabs_audio(self, prompt_field, file_field):
        """Return the audio only if it speaks the current text."""
        file = self[file_field]
        return file if file.filename and file.file and file.text == self[prompt_field] else file.browse()

    def get_prompt_message(self, gather):
        try:
            self = self.sudo()
            if not self.env['connect.settings'].sudo().get_param('elevenlabs_enabled'):
                return super().get_prompt_message(gather)
            audio = self._elevenlabs_audio('prompt_message', 'prompt_message_file')
            if not audio:
                return super().get_prompt_message(gather)
            gather.play(audio.get_file_url())
        except Exception as error:
            logger.warning('Prompt unavailable (%s)', type(error).__name__)
            return super().get_prompt_message(gather)

    def get_gather_invalid_input_message(self, response):
        try:
            self = self.sudo()
            if not self.env['connect.settings'].sudo().get_param('elevenlabs_enabled'):
                return super().get_gather_invalid_input_message(response)
            audio = self._elevenlabs_audio('invalid_input_message', 'invalid_input_message_file')
            if not audio:
                return super().get_gather_invalid_input_message(response)
            response.play(audio.get_file_url())
        except Exception as error:
            logger.warning('Prompt unavailable (%s)', type(error).__name__)
            return super().get_gather_invalid_input_message(response)

    def get_voicemail_prompt_message(self, response):
        try:
            self = self.sudo()
            if not self.env['connect.settings'].sudo().get_param('elevenlabs_enabled'):
                return super().get_voicemail_prompt_message(response)
            audio = self._elevenlabs_audio('voicemail_prompt', 'voicemail_prompt_file')
            if not audio:
                return super().get_voicemail_prompt_message(response)
            response.play(audio.get_file_url())
        except Exception as error:
            logger.warning('Prompt unavailable (%s)', type(error).__name__)
            return super().get_voicemail_prompt_message(response)

    def elevenlabs_regenerate_prompts(self):
        self.env["connect.settings"]._check_elevenlabs_admin()
        skipped = []
        for callflow in self.env['connect.twilio.callflow'].sudo().search([]):
            try:
                with self.env.cr.savepoint():
                    callflow._generate_elevenlabs_prompt_message()
                    callflow._generate_elevenlabs_invalid_input_message()
                    callflow._generate_elevenlabs_voicemail_prompt()
            except ValidationError:
                # One prompt on hold must not block the others.
                skipped.append(callflow.name)
                continue
            files = (callflow.prompt_message_file | callflow.invalid_input_message_file
                     | callflow.voicemail_prompt_file)
            if files._needs_attention():
                skipped.append(callflow.name)
        return skipped
