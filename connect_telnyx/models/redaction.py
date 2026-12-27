"""Request Telnyx filtering separately from the decision to record."""
from odoo import api, fields, models
from odoo.exceptions import AccessError, ValidationError

from .ai_assistant import ASSISTANT_CONFIG


CATEGORIES = [
    ('pci', 'Card details'), ('pii', 'Personal details'), ('phi', 'Health details'),
    ('pci,pii', 'Card and personal details'), ('pci,phi', 'Card and health details'),
    ('pii,phi', 'Personal and health details'), ('pci,pii,phi', 'Card, personal and health details'),
]
OPTIONS = [('off', 'Disabled')] + CATEGORIES


def selection(values):
    if not values:
        return 'off'
    if (not isinstance(values, list) or not all(isinstance(item, str) and item in ('pci', 'pii', 'phi')
                                                for item in values)):
        raise ValidationError('Review the unsupported recording redaction settings in Telnyx.')
    return ','.join(key for key in ('pci', 'pii', 'phi') if key in values)


class Settings(models.Model):
    _inherit = 'connect.settings'

    telnyx_recording_redaction = fields.Selection(
        OPTIONS, default='off', groups='connect.group_admin', string='English recording redaction',
        help='Paid, English only. Applies to generated phone and voicemail recordings. '
             'Configure AI assistants separately. Protected calls skip transcription and archiving.')

    @api.constrains('telnyx_recording_redaction', 'telnyx_verify_requests')
    def _ensure_signed_redaction(self):
        for record in self.sudo():
            if record.telnyx_recording_redaction not in ('off', False) and not record.telnyx_verify_requests:
                raise ValidationError('Enable signed Telnyx requests before using recording redaction.')

    def _redaction(self):
        value = self.sudo().get_param('telnyx_recording_redaction')
        return value if value in dict(CATEGORIES) else False

    def _record_attributes(self, sid):
        # Inline voicemail has no SID yet. Once a leg exists, an empty
        # scope on its recording policy is an explicit choice of no filtering.
        legs = self.env['connect.channel'].sudo()
        leg = legs.search([('sid', '=', sid)], limit=1) if sid else legs
        scope = leg.telnyx_redaction_scope if leg.telnyx_capture_policy else self._redaction()
        return {'redaction': scope} if scope else {}


class Receipt(models.Model):
    _inherit = 'connect.recording'

    telnyx_redaction_scope = fields.Selection(
        CATEGORIES, string='Redaction policy', readonly=True, copy=False)


class Channel(models.Model):
    _inherit = 'connect.channel'

    telnyx_redaction_scope = fields.Selection(CATEGORIES, copy=False, readonly=True, groups='connect.group_admin')

    def write(self, vals):
        if ('telnyx_redaction_scope' in vals and any(
                row.telnyx_redaction_scope and row.telnyx_redaction_scope != vals['telnyx_redaction_scope']
                for row in self.sudo())):
            raise AccessError('A recording policy cannot be replaced on an existing call leg.')
        return super().write(vals)


class Call(models.Model):
    _inherit = 'connect.call'

    telnyx_ai_redaction = fields.Selection(CATEGORIES, copy=False, readonly=True, groups='connect.group_admin')

    def _redaction_scope(self):
        if not self:
            return False
        call = self.sudo()
        return (call.telnyx_ai_redaction or
                call.channels.filtered('telnyx_redaction_scope')[:1].telnyx_redaction_scope)

    @api.model_create_multi
    def create(self, vals_list):
        prepared = []
        for vals in vals_list:
            if vals.get('telnyx_ai_assistant'):
                assistant = self.env['connect.telnyx.ai_assistant'].sudo().browse(vals['telnyx_ai_assistant'])
                if assistant._redaction():
                    vals = dict(vals, telnyx_ai_redaction=assistant._redaction())
            prepared.append(vals)
        return super().create(prepared)

    def write(self, vals):
        if 'telnyx_ai_redaction' in vals and not vals['telnyx_ai_redaction']:
            raise AccessError('An assistant recording policy cannot be removed from a call.')
        if vals.get('telnyx_ai_assistant'):
            assistant = self.env['connect.telnyx.ai_assistant'].sudo().browse(vals['telnyx_ai_assistant'])
            if assistant._redaction():
                vals = dict(vals, telnyx_ai_redaction=assistant._redaction())
        if 'telnyx_ai_redaction' in vals:
            protected = self.filtered(lambda call: bool(call.sudo().telnyx_ai_redaction))
            if protected:
                # Polling the same conversation after a policy change must
                # preserve the categories requested when the call began.
                other = {key: value for key, value in vals.items() if key != 'telnyx_ai_redaction'}
                if other:
                    super(Call, protected).write(other)
                return super(Call, self - protected).write(vals) if self != protected else True
        return super().write(vals)

    def _restricted_ai_result(self, assistant, conversation_id, channel, scope):
        """Keep the conversation identity for reconciliation without fetching content."""
        self.ensure_one()
        model = self.env['connect.recording'].sudo()
        existing = model.search([('source', '=', 'telnyx-ai'), ('sid', '=', conversation_id)], limit=2)
        if existing and (len(existing) != 1 or existing.call != self):
            return False
        self.sudo().write({'telnyx_ai_assistant': assistant.id, 'telnyx_ai_redaction': scope,
                           'telnyx_ai_conversation_id': conversation_id, 'telnyx_ai_last_sync_at': fields.Datetime.now()})
        return existing or model.with_context(skip_transcription=True).create({
            'call': self.id, 'channel': channel.id, 'sid': conversation_id, 'call_sid': channel.sid,
            'source': 'telnyx-ai', 'status': 'completed', 'partner': self.partner.id,
            'called_user': self.telnyx_ai_fallback_user.user.id,
        })


class Assistant(models.Model):
    _inherit = 'connect.telnyx.ai_assistant'

    recording_redaction = fields.Selection(
        OPTIONS, default='off', string='English recording redaction', groups=ASSISTANT_CONFIG)

    def _redaction(self):
        return self.recording_redaction if self.recording_redaction in dict(CATEGORIES) else False

    @api.constrains('recording_redaction', 'record_calls', 'language_mode', 'default_lang',
                    'transcription_language', 'structured_intake', 'live_briefing', 'memory_enabled',
                    'dialogue_policy', 'delegation_policy', 'specialist_ids')
    def _check_redaction(self):
        for assistant in self.sudo():
            if not assistant._redaction():
                continue
            if (not assistant.record_calls or assistant.language_mode != 'fixed'
                    or (assistant.default_lang.code or '').split('_')[0] != 'en'
                    or (assistant.transcription_language or '').lower().replace('_', '-').split('-')[0] != 'en'):
                raise ValidationError('Enable recording, fixed English and English speech recognition before redaction.')
            if assistant.structured_intake or assistant.live_briefing or assistant.memory_enabled:
                raise ValidationError('Turn off intake, memory and live briefings for protected assistants.')
            if (assistant.specialist_ids or assistant.dialogue_policy != 'clear'
                    or assistant.delegation_policy != 'disabled'):
                raise ValidationError('Remove specialists, clear the workflow and disable delegation before redaction.')
            if assistant._messaging_profile():
                raise ValidationError('Use a dedicated voice assistant without messaging for redaction.')

    @api.model
    def _telnyx_remote_fields(self):
        return super()._telnyx_remote_fields() | {'recording_redaction'}

    def _remote_values(self, data, imported=False):
        vals = super()._remote_values(data, imported=imported)
        settings = (data.get('telephony_settings') or {}).get('recording_settings') or {}
        # Partial update acknowledgements sometimes omit the recording block.
        if 'redaction' in settings:
            vals['recording_redaction'] = selection(settings['redaction'])
        return vals

    def _remote_payload(self):
        payload = super()._remote_payload()
        scope = self._redaction()
        payload['telephony_settings']['recording_settings']['redaction'] = scope.split(',') if scope else []
        if scope:
            self._check_redaction()
            payload['telephony_settings']['send_message_history_updates'] = False
            payload.pop('insight_settings', None)
            payload['tools'] = [item for item in payload['tools'] if item.get('type') != 'webhook']
        return payload

    def _effective_instructions(self):
        if not self._redaction():
            return super()._effective_instructions()
        return (self.instructions or '') + (
            '\nSpeak in English only. Never request sensitive details or repeat them aloud. '
            'Do not promise to take notes, book a service or update any Odoo record. '
            'If needed, offer an available human transfer without repeating sensitive information.')
