from odoo import api, models


class ElevenlabsFile(models.Model):
    _inherit = 'connect.elevenlabs_file'

    def _prompt_owners(self):
        """Count the call flows and users that play this prompt."""
        self.ensure_one()
        flows = self.env['connect.twilio.callflow'].sudo()
        users = self.env['connect.user'].sudo().with_context(active_test=False)
        return sum(flows.search_count([(field, '=', self.id)]) for field in (
            'prompt_message_file', 'invalid_input_message_file', 'voicemail_prompt_file',
        )) + users.search_count([('voicemail_prompt_file', '=', self.id)])

    def _on_hold(self):
        return any(rec.state in ('sending', 'unknown') for rec in self.sudo())

    def _needs_attention(self):
        """Tell that a regeneration did not queue every prompt."""
        return self._on_hold() or any(rec.state == 'failed' for rec in self.sudo())

    def _remove_unused_prompts(self):
        # The worker still has to store the result of a submission in progress.
        self.sudo().filtered(lambda rec: rec.state != 'sending' and not rec._prompt_owners()).unlink()

    @api.model
    def _store_prompt(self, owner, file_field, text):
        """Keep the public audio of one call flow or user in line with its text."""
        owner = owner.sudo()
        file = owner[file_field]
        if not (text or '').strip():
            if file:
                owner[file_field] = False
                file._remove_unused_prompts()
        elif not file or file._prompt_owners() > 1:
            # Copies made by earlier versions share the file of the original.
            owner[file_field] = self.sudo().create({'text': text})
        elif file.text != text or not file._on_hold():
            file.text = text
