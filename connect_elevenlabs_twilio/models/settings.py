from odoo import models
from odoo.addons.connect_elevenlabs.models.settings import notice
from odoo.exceptions import ValidationError


class ElevenLabsSettings(models.Model):
    _inherit = 'connect.settings'

    def elevenlabs_regenerate_prompts(self):
        self._check_elevenlabs_admin()
        skipped = self.env['connect.twilio.callflow'].elevenlabs_regenerate_prompts()
        for user in self.env['connect.user'].sudo().search([('voicemail_enabled', '=', True)]):
            try:
                with self.env.cr.savepoint():
                    user._generate_elevenlabs_voicemail_prompt()
            except ValidationError:
                skipped.append(user.name)
                continue
            if user.voicemail_prompt_file._needs_attention():
                skipped.append(user.name)
        if skipped:
            return notice('Check the IVR prompts on hold or failed, then try again. Skipped: %s.'
                          % ', '.join(skipped), 'warning')
        return notice('Changed prompts queued.')
