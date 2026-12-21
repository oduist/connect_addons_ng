import base64
from contextlib import contextmanager
from urllib.parse import urlsplit

from telnyx import Telnyx

from odoo import api, models
from odoo.exceptions import AccessError, ValidationError
from odoo.tools.convert import convert_file

from ..models.settings import DEFAULT_AI_SUMMARY_INSTRUCTIONS, TELNYX_SYSTEM_VOICE_DEFAULT


@contextmanager
def _account_savepoint(env):
    try:
        with env.cr.savepoint():
            yield
    except Exception:
        # Reinstalling the standard TeXML apps caches their new XML ID
        # mappings outside the ORM record cache restored by the savepoint.
        env.registry.clear_cache()
        raise


class TelnyxAccountChange(models.Model):
    """Keep pending credentials in the dialog, never in a transient table."""

    _inherit = 'connect.settings'

    @api.model
    def _check_telnyx_admin(self):
        if not self.env.user.has_group('connect.group_admin'):
            raise AccessError(self.env._('Only Connect administrators can change Telnyx accounts.'))

    def action_change_telnyx_account(self):
        self._check_telnyx_admin()
        return {'type': 'ir.actions.client', 'tag': 'connect_telnyx.change_account'}

    def _telnyx_identity(self, key):
        data = self._telnyx_api_request('GET', 'whoami', api_key=key).get('data') or {}
        identity = data.get('organization_id') or data.get('user_id')
        if not identity:
            raise ValidationError(self.env._('Telnyx did not return an account ID.'))
        return str(identity)

    def _telnyx_account_preview(self, key, public):
        self.ensure_one()
        if not key or not key.strip('*') or any(c.isspace() for c in key):
            raise ValidationError(self.env._('Enter the new Telnyx API key.'))
        try:
            valid = len(base64.b64decode(public, validate=True)) == 32
        except ValueError:
            valid = False
        if not valid:
            raise ValidationError(self.env._('Enter the base64 public key from Telnyx Mission Control.'))
        if not (self.get_param('api_url') or '').startswith('https://') or self.check_api_url():
            raise ValidationError(self.env._('Configure a public HTTPS API URL before switching.'))
        try:
            target = self._telnyx_identity(key)
            client = Telnyx(api_key=key, public_key=public, timeout=20, max_retries=0)
            inventory = list(client.phone_numbers.list())
            numbers = sorted(item.phone_number for item in inventory)
            if (len(set(numbers)) != len(numbers)
                    or not all(item.id and item.phone_number for item in inventory)):
                raise ValueError('Incomplete number inventory')
        except Exception:
            # Never reflect a provider response, request body or secret to the browser.
            raise ValidationError(self.env._(
                'Cannot verify the new Telnyx account. Check its API key, connectivity '
                'and permission to read account details and phone numbers.'
            )) from None

        current = self.telnyx_account_sid or ''
        if self.telnyx_api_key == key:
            current = target
        elif not current and self.telnyx_api_key:
            try:
                current = self._telnyx_identity(self.telnyx_api_key)
            except Exception:
                # A revoked key must not prevent recovery using a replacement.
                pass
        switching = target != current
        env = self.with_context(active_test=False).env
        local = env['connect.telnyx.number'].search([])
        recordings = self.env['connect.recording']
        voicemails = self.env['connect.call']
        if switching:
            recordings = recordings.search([
                ('telnyx_recording_id', '!=', False),
                ('recording_attachment', '=', False),
            ])
            voicemails = voicemails.search([
                ('telnyx_voicemail_recording_id', '!=', False), ('telnyx_voicemail_audio', '=', False),
            ])
        preview = {
            'current': current, 'target': target, 'switching': switching,
            'numbers': numbers,
            'missing': sorted(set(local.mapped('phone_number')) - set(numbers)),
            'recordings': len(recordings),
            'voicemails': len(voicemails),
            'erase': {
                name: env['connect.telnyx.' + name].search_count([])
                for name in ('number', 'domain', 'exten', 'callflow', 'ai_assistant',
                             'texml', 'whatsapp_template', 'whatsapp_sender', 'rcs_agent',
                             'message_configuration', 'outgoing_callerid')
            } if switching else {},
        }
        return preview, inventory, recordings, voicemails

    def _telnyx_save_recordings(self, recordings, voicemails):
        for rec in [*recordings, *voicemails]:
            voicemail = rec._name == 'connect.call'
            try:
                sid = rec.telnyx_voicemail_recording_id if voicemail else rec.telnyx_recording_id
                url = self._telnyx_get_recording_download_url(sid)
                extension = 'wav' if urlsplit(url).path.lower().endswith('.wav') else 'mp3'
                if voicemail:
                    rec.write({
                        'telnyx_voicemail_audio': recordings._telnyx_download_audio(url),
                        'voicemail_url': '/web/content?model=connect.call&id={}&field='
                                         'telnyx_voicemail_audio&filename=voicemail.{}'.format(
                                             rec.id, extension),
                        'telnyx_voicemail_recording_id': False,
                    })
                else:
                    rec._telnyx_store_audio(url, sid, extension)
            except Exception:
                raise ValidationError(self.env._(
                    'Could not save recording %(number)s (%(kind)s). The account has not changed. '
                    'Restore access to the audio in the old account before switching.',
                    number=rec.id, kind='voicemail' if voicemail else 'call',
                )) from None

    def _telnyx_reset_bindings(self):
        """Only change local bindings. Never revoke or delete old provider resources."""
        self.ensure_one()
        self.with_context(skip_protected_fields=True).write({
            # Disable unlink hooks before removing anything. Drop the key as
            # well so an unexpected sync cannot reach the old account.
            'telnyx_auto_sync': False, 'telnyx_api_key': False,
            'display_telnyx_api_key': False, 'telnyx_public_key': False,
            'telnyx_account_sid': False, 'telnyx_balance': False,
            'telnyx_fetch_call_prices': False,
            'telnyx_ai_summary_instructions': DEFAULT_AI_SUMMARY_INSTRUCTIONS,
            'telnyx_outbound_voice_profile_id': False, 'telnyx_outbound_destinations': False,
            'telnyx_messaging_profile_id': False, 'telnyx_tts_voices': False,
            'telnyx_system_voice': TELNYX_SYSTEM_VOICE_DEFAULT,
            'telnyx_system_voice_language': 'en-US', 'telnyx_system_voice_provider': 'aws',
            'telnyx_ai_summary_insight_id': False, 'telnyx_ai_summary_group_id': False,
        })
        env = self.with_context(active_test=False, skip_telnyx_sync=True, skip_telnyx_ai_sync=True).env
        users = env['connect.user'].search([])
        for field in ('originate_provider', 'message_provider'):
            users.filtered(lambda user: user[field] == 'telnyx').write({field: False})
        bindings = {
            'telnyx_client_enabled': False, 'telnyx_sip_enabled': False,
            'telnyx_client_credential_sid': False, 'telnyx_client_username': False,
            'telnyx_sip_credential_sid': False, 'telnyx_sip_username': False,
            'telnyx_sip_password': False, 'telnyx_domain': False,
            'telnyx_fallback_assistant': False, 'telnyx_unavailable_action': False,
            'telnyx_whatsapp_sender_id': False, 'telnyx_outgoing_callerid': False,
            'telnyx_exten': False,
        }
        configured = users.filtered(lambda user: any(user[field] for field in bindings))
        configured.write({
            **bindings,
            'telnyx_sip_priority': '2', 'telnyx_client_priority': '1',
            'telnyx_sip_ring_timeout': 30, 'telnyx_client_ring_timeout': 10,
        })

        # Rules restrict number/extension deletion. Unlink extensions while
        # their destinations still exist, and domains before their applications.
        for name in ('message_configuration', 'whatsapp_sender', 'whatsapp_template',
                     'rcs_agent', 'number', 'outgoing_callerid', 'callflow_choice',
                     'exten', 'user_callflow', 'ai_assistant', 'callflow', 'domain', 'texml'):
            records = env['connect.telnyx.' + name].search([])
            if name == 'domain':
                records = records.with_context(force_delete=True)
            records.unlink()

        # Reinstall just the four stock applications, with fresh local IDs
        # and no user edits or remote links. Sync runs after the new key is set.
        convert_file(env, 'connect_telnyx', 'data/texml.xml', {}, mode='init')

    @api.model
    def telnyx_change_account(self, api_key, public_key, preview=None, *, confirmed=False):
        self._check_telnyx_admin()
        # Do not inherit client-supplied sync bypass flags or active_test=False.
        settings = self.with_context({}, lang=self.env.lang).sudo().search([], limit=1)
        settings.ensure_one()
        key, public = (api_key or '').strip(), (public_key or '').strip()
        if preview is not None:
            self.env.cr.execute('SELECT id FROM connect_settings WHERE id = %s FOR UPDATE NOWAIT',
                                [settings.id])
        verified, inventory, recordings, voicemails = settings._telnyx_account_preview(key, public)
        if preview is None:
            return verified
        if preview != verified:
            raise ValidationError(self.env._('Account details changed. Test the connection again.'))
        if verified['switching'] and confirmed is not True:
            raise ValidationError(self.env._('Select “Are you sure?” to confirm erasing the old Telnyx setup from Odoo.'))

        with _account_savepoint(self.env):
            if verified['switching']:
                settings._telnyx_save_recordings(recordings, voicemails)
                settings._telnyx_reset_bindings()
            settings.with_context(skip_protected_fields=True).write({
                'telnyx_api_key': key, 'display_telnyx_api_key': '*' * len(key),
                'telnyx_public_key': public, 'telnyx_account_sid': verified['target'],
                'telnyx_verify_requests': True,
            })
            try:
                warnings = settings.with_context(telnyx_switch_account=True)._sync_telnyx_account(
                    inventory=inventory)
            except Exception:
                raise ValidationError(self.env._(
                    'Telnyx sync failed. Odoo will keep its previous settings. Check voice, '
                    'messaging and application permissions. '
                    'Resources already created on the new account may remain there.'
                )) from None
        return {'saved': len(recordings) + len(voicemails), 'warnings': warnings}
