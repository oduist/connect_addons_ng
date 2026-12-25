from odoo.addons.connect import compat
import base64
from contextlib import contextmanager

import secrets
import time

from odoo import _ as translate
from odoo import api, fields, models
from odoo.exceptions import AccessError, ValidationError
from odoo.tools.convert import convert_file

from ..models.ai_release import PENDING
from ..models.device import LINKED
from ..models.inventory import confirmed_account_id
from ..models.number_order import FINAL, INTERNAL, LINE, ORDER
from ..models.port import PORT, TERMINAL
from ..models.settings import DEFAULT_AI_SUMMARY_INSTRUCTIONS, TELNYX_SYSTEM_VOICE_DEFAULT


@contextmanager
def _account_savepoint(env):
    try:
        with env.cr.savepoint():
            yield
    except Exception:
        # Reinstalling the standard TeXML apps caches their new XML ID
        # mappings outside the ORM record cache restored by the savepoint.
        env.registry.clear_caches()
        raise


class TelnyxAccountChange(models.Model):
    """Keep pending credentials in the dialog, never in a transient table."""

    _inherit = 'connect.settings'

    @api.model
    def _check_telnyx_admin(self):
        if not self.env.user.has_group('connect.group_admin'):
            raise AccessError(translate('Only Connect administrators can change Telnyx accounts.'))

    def action_change_telnyx_account(self):
        self._check_telnyx_admin()
        return {'type': 'ir.actions.client', 'tag': 'connect_telnyx.change_account'}

    def _candidate_identity(self, key):
        result = self._telnyx_api_request('GET', 'whoami', api_key=key)
        identity = confirmed_account_id(result)
        if not identity:
            raise ValidationError(translate('Telnyx did not return an account ID.'))
        return identity

    def _telnyx_account_preview(self, key, public):
        self.ensure_one()
        if self._telnyx_binding_state() == 'disabled':
            raise ValidationError(translate('This database is neutralized.'))
        if not key or not key.strip('*') or any(c.isspace() for c in key):
            raise ValidationError(translate('Enter the new Telnyx API key.'))
        try:
            valid = len(base64.b64decode(public, validate=True)) == 32
        except ValueError:
            valid = False
        if not valid:
            raise ValidationError(translate('Enter the base64 public key from Telnyx Mission Control.'))
        if not (self.get_param('api_url') or '').startswith('https://') or self.check_api_url():
            raise ValidationError(translate('Configure a public HTTPS API URL before switching.'))
        try:
            target = self._candidate_identity(key)
            inventory = self._telnyx_number_inventory(api_key=key)
            numbers = sorted(item['phone_number'] for item in inventory.values())
        except Exception:
            # Never reflect a provider response, request body or secret to the browser.
            raise ValidationError(translate(
                'Cannot verify the new Telnyx account. Check its API key, connectivity '
                'and permission to read account details and phone numbers.'
            )) from None

        current = self.telnyx_account_sid or ''
        if not current and self.telnyx_api_key == key:
            current = target
        elif not current and self.telnyx_api_key:
            try:
                current = self._candidate_identity(self.telnyx_api_key)
            except Exception:
                # A revoked key must not prevent recovery using a replacement.
                pass
        env = self.with_context(active_test=False).env
        local = env['connect.telnyx.number'].search([])
        missing_profile = stale_setup = False
        profile = self.telnyx_outbound_voice_profile_id
        if current == target and profile:
            # The administrator may already have replaced the key in Settings.
            # Check ownership before passing a cached profile ID to TeXML.
            try:
                remote = self._telnyx_api_request(
                    'GET', 'outbound_voice_profiles/{}'.format(profile),
                    api_key=key, allow_missing=True)
                missing_profile = remote is None
                if missing_profile:
                    linked = local.filtered('active').mapped('phone_number')
                    apps = set(env['connect.telnyx.texml'].search([('sid', '!=', False)]).mapped('sid'))
                    if (linked or apps) and set(linked).isdisjoint(numbers):
                        stale_setup = not apps or apps.isdisjoint(
                            self._telnyx_inventory('texml_applications', api_key=key))
            except Exception:
                raise ValidationError(translate(
                    'Cannot verify the saved Telnyx setup. Check API access and try again.'
                )) from None
        switching = target != current or stale_setup
        recordings = self.env['connect.recording']
        voicemails = self.env['connect.call']
        if switching:
            # Respect history and in-flight operation guards before offering a reset.
            # Both purchase and special orders stop polling on a final mixed result.
            if compat.search_count(env[ORDER], [
                    ('state', 'not in', FINAL), '|', ('state', '!=', 'partial'),
                    ('next_check', '!=', False)], limit=1):
                raise ValidationError(translate('Finish or cancel outstanding number orders before switching.'))
            # A pending draft can already exist remotely without a local carrier ID.
            if compat.search_count(env[PORT], [
                    '|', ('pending', '!=', False), '&', ('carrier_id', '!=', False),
                    ('state', 'not in', tuple(TERMINAL))], limit=1):
                raise ValidationError(translate('Resolve outstanding number ports before switching accounts.'))
            if compat.search_count(env['connect.telnyx.ai.messaging'], [('state', '=', 'active')], limit=1):
                raise ValidationError(translate('Disconnect active assistant messaging profiles before switching.'))
            if compat.search_count(env['connect.telnyx.ai.test'], [
                    '|', ('deployment', '!=', False), ('state', 'in', PENDING + ('review',))], limit=1):
                raise ValidationError(translate('Resolve active assistant tests and rollouts before switching.'))
            if compat.search_count(env['connect.telnyx.scheduled_call'], [], limit=1):
                raise ValidationError(translate('Scheduled call records require their assistant and caller ID. '
                                                  'Resolve linked scheduled events before switching.'))
            if compat.search_count(env['connect.telnyx.callflow'], [('published_version_id', '!=', False)], limit=1):
                raise ValidationError(translate('Published call flows must be kept for history. '
                                                  'Account switching is unavailable in this database.'))
            recordings = recordings.search([
                ('telnyx_recording_id', '!=', False),
                ('media_url', '!=', False),
                ('recording_attachment', '=', False),
            ])
            voicemails = voicemails.search([
                ('telnyx_voicemail_recording_id', '!=', False), ('voicemail_url', '!=', False),
                ('telnyx_voicemail_audio', '=', False),
            ])
        try:
            plan = self._telnyx_sync_snapshot(candidate=(target, key, inventory), reset=switching)
        except Exception:
            raise ValidationError(translate(
                'Cannot verify the Telnyx routes. Check access to applications and messaging profiles.'
            )) from None
        preview = {
            'plan': plan,
            'current': current, 'target': target, 'switching': switching,
            'stale_setup': stale_setup, 'missing_profile': missing_profile,
            'numbers': numbers,
            'missing': sorted(set(local.mapped('phone_number')) - set(numbers)),
            'recordings': len(recordings),
            'voicemails': len(voicemails),
            'erase': {
                name: env['connect.telnyx.' + name].search_count([])
                for name in ('number', 'domain', 'exten', 'callflow', 'ai_assistant',
                             'texml', 'whatsapp_template', 'whatsapp_sender', 'rcs_agent',
                             'message_configuration', 'outgoing_callerid', 'ai.messaging',
                             'knowledge_article', 'ai.test')
            } if switching else {},
        }
        return preview, recordings, voicemails

    def _telnyx_reset_bindings(self):
        """Only change local bindings. Never revoke or delete old provider resources."""
        self.ensure_one()
        self.with_context(skip_protected_fields=True).write({
            # Disable unlink hooks before removing anything. Drop the key as
            # well so an unexpected sync cannot reach the old account.
            'telnyx_auto_sync': False, 'telnyx_api_key': False,
            'telnyx_meta_access_token': False, 'display_telnyx_meta_access_token': False,
            'telnyx_intake_group_id': False, 'telnyx_intake_insight_id': False,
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
        # Local retirement only. The previous account may no longer be accessible.
        devices = env['connect.telnyx.device'].search([('state', 'in', LINKED)])
        devices._change(state='revoked', revoked_at=fields.Datetime.now(), revoked_by=env.uid,
                        invitation=False, expires_at=False, username=False, credential_sid=False)
        lines = env[LINE].with_context(telnyx_order_internal=INTERNAL)
        lines.search([('number_id', '!=', False)]).write({'number_id': False})
        # Successful purchases can hold a unique phone even before DID setup.
        # Keep temporary carrier reservations until their usual expiry.
        lines.search([('carrier_status', '=', 'success'), ('reserved_phone', '!=', False)]).write({
            'reserved_phone': False})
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
        for outcome in ('busy', 'no_answer', 'unreachable'):
            bindings['telnyx_%s_action' % outcome] = 'default'
            bindings['telnyx_%s_exten' % outcome] = False
        configured = users.filtered(lambda user: any(user[field] != value for field, value in bindings.items()))
        configured.write({
            **bindings,
            'telnyx_sip_priority': '2', 'telnyx_client_priority': '1',
            'telnyx_sip_ring_timeout': 30, 'telnyx_client_ring_timeout': 10,
        })

        # Rules restrict number/extension deletion. Unlink extensions while
        # their destinations still exist, and domains before their applications.
        env['connect.telnyx.callflow'].search([]).write({
            'silence_action': 'continue', 'exhausted_action': 'continue',
            'silence_exten': False, 'invalid_exten': False, 'exhausted_exten': False, 'closed_exten': False,
        })
        env['connect.telnyx.queue'].search([]).write({
            'overflow_exten': False, 'timeout_exten': False, 'closed_exten': False,
        })
        env['connect.telnyx.ring_group'].search([]).write({'fallback_exten': False, 'closed_exten': False})
        for name in ('ai.messaging', 'ai.test', 'knowledge_article',
                     'message_configuration', 'whatsapp_sender', 'whatsapp_template',
                     'rcs_agent', 'number', 'outgoing_callerid', 'callflow_choice',
                     'exten', 'user_callflow', 'ai_assistant', 'callflow', 'domain', 'texml'):
            records = env['connect.telnyx.' + name].search([])
            if name == 'domain':
                records = records.with_context(force_delete=True)
            records.unlink()

        # Reinstall just the four stock applications, with fresh local IDs
        # and no user edits or remote links. Sync runs after the new key is set.
        convert_file(env.cr, 'connect_telnyx', 'data/texml.xml', {}, mode='init')

    def _telnyx_rotate_pending(self, previous, current):
        # Only verified rotations on this deployment can carry pending work forward.
        self.env['connect.telnyx.delivery'].sudo().search([
            ('installation', '=', previous)]).write({'installation': current})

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
        verified, recordings, voicemails = settings._telnyx_account_preview(key, public)
        # Bind the read-only preview to this installation, administrator and
        # candidate credentials, using the same expiry as the route review.
        signed = [verified, key, public]
        if preview is None:
            when = int(time.time())
            return dict(verified, when=when, signature=settings._telnyx_plan_signature(signed, when))
        preview = dict(preview)
        when = preview.pop('when', None)
        signature = preview.pop('signature', None)
        if (preview != verified or type(when) is not int or not 0 <= time.time() - when <= 300
                or not isinstance(signature, str) or not signature.isascii()
                or not secrets.compare_digest(signature, settings._telnyx_plan_signature(signed, when))):
            raise ValidationError(translate('Account details changed. Test the connection again.'))
        if verified['switching'] and confirmed is not True:
            raise ValidationError(translate('Select “Are you sure?” to confirm erasing the old Telnyx setup from Odoo.'))

        with _account_savepoint(self.env):
            previous = (settings._telnyx_installation_key() if not verified['switching']
                        and verified['current'] and settings.telnyx_api_key != key else False)
            if verified['switching']:
                # Retire only provider links. Keep the history, transcripts, IDs
                # and any local audio. Never request old media with the new key.
                recordings.with_context(skip_transcription=True).write({'media_url': False})
                voicemails.write({'voicemail_url': False})
                settings._telnyx_reset_bindings()
            elif verified['missing_profile']:
                # A deleted profile alone does not require a destructive reset.
                settings.with_context(skip_protected_fields=True).write({
                    'telnyx_outbound_voice_profile_id': False,
                    'telnyx_outbound_destinations': False,
                })
            settings.with_context(skip_protected_fields=True).write({
                'telnyx_api_key': key, 'display_telnyx_api_key': '*' * len(key),
                'telnyx_public_key': public, 'telnyx_account_sid': verified['target'],
            })
            try:
                plan = verified['plan']
                if verified['switching'] or settings._telnyx_binding_state() != 'ready':
                    settings._telnyx_authorize_installation(plan)
                # The document verification constraint checks the installation
                # binding. Validate only after authorizing the replacement key.
                settings.write({'telnyx_verify_requests': True})
                if previous:
                    settings._telnyx_rotate_pending(previous, settings._telnyx_installation_key())
                reviewed = settings._telnyx_reviewed_settings(plan)
                warnings = reviewed.with_context(telnyx_switch_account=True)._sync_telnyx_account()
            except Exception:
                raise ValidationError(translate(
                    'Telnyx sync failed. Odoo will keep its previous settings. Check voice, '
                    'messaging and application permissions. '
                    'Resources already created on the new account may remain there.'
                )) from None
        return {'warnings': warnings}
