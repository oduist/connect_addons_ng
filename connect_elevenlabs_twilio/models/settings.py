from odoo import models


class ElevenLabsSettings(models.Model):
    _inherit = 'connect.settings'

    def elevenlabs_regenerate_prompts(self):
        self._check_elevenlabs_admin()
        self.env['connect.twilio.callflow'].elevenlabs_regenerate_prompts()
