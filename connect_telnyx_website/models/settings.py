"""Guest credentials always belong to an isolated, parked connection."""
from odoo.addons.connect import compat
import re
import secrets

from odoo import _ as translate
from odoo import fields, models
from odoo.exceptions import UserError
from odoo.addons.connect_telnyx.models.utils import has_errors

ADMIN = 'connect.group_admin'


class Settings(models.Model):
    _inherit = 'connect.settings'

    telnyx_website_connection = fields.Char(
        'Guest connection ID', groups=ADMIN, copy=False,
        help='Use a separate Telnyx credential connection for website calls. '
             'Enable outbound call parking and leave the outbound voice profile and webhooks empty.')

    def _telnyx_rotate_pending(self, previous, current):
        super()._telnyx_rotate_pending(previous, current)
        self.env['connect.telnyx.website.session'].sudo().search([
            ('installation', '=', previous), ('credential_id', '!=', False)]).write({'installation': current})

    def _telnyx_reset_bindings(self):
        # The old key may be revoked, so cleanup could never release these guests.
        # They expire at the provider within ten minutes. Drop only the local
        # reference, otherwise it prevents deleting the old account's numbers.
        self.env['connect.telnyx.website.session'].sudo().search([
            ('credential_id', '!=', False)]).write({'credential_id': False})
        result = super()._telnyx_reset_bindings()
        self.telnyx_website_connection = False
        return result

    def _website_application_sid(self):
        return (self._telnyx_binding_state() == 'ready'
                and self.get_param('telnyx_verify_requests')
                and self.get_param('telnyx_public_key')
                and self.get_param('telnyx_account_sid')
                and (self.get_param('api_url') or '').startswith('https://')
                and self.env['connect.telnyx.number'].get_number_app(create_if_missing=False).sid)

    def _check_guest_connection(self):
        connection = self.get_param('telnyx_website_connection')
        if (not self._website_application_sid() or not re.fullmatch(r'[0-9]{1,32}', connection or '')
                or compat.search_count(self.env['connect.telnyx.domain'].with_context(active_test=False),
                    [('sid', '=', connection)], limit=1)):
            raise UserError(translate('Check your Telnyx account, webhook verification and guest connection.'))
        result = self._telnyx_api_request('GET', 'credential_connections/' + connection, timeout=5)
        if has_errors(result) or not isinstance(result.get('data'), dict):
            raise UserError(translate('Could not verify the guest connection.'))
        data = result['data']
        outbound = data.get('outbound') or {}
        if (data.get('id') != connection or data.get('active') is not True
                or data.get('sip_uri_calling_preference') != 'unrestricted'
                or outbound.get('call_parking_enabled') is not True or outbound.get('outbound_voice_profile_id')
                or data.get('webhook_event_url') or data.get('webhook_event_failover_url')):
            raise UserError(translate('Use an active, separate connection with SIP URI calling unrestricted, '
                                      'outbound calls parked, and empty outbound profile and webhook fields.'))
        return connection

    def action_setup_website_calls(self):
        self.ensure_one()
        self._telnyx_require_admin()
        compat.check_access(self, 'write')
        settings = self.sudo()
        if not settings._website_application_sid():
            raise UserError(translate('Authorize this database and configure HTTPS, signed webhooks and Number Calls.'))
        created = not self.telnyx_website_connection
        if created:
            # One connection per installation. Never adopt or patch an employee connection.
            settings.env.cr.execute('SELECT id FROM connect_settings WHERE id = %s FOR UPDATE', [self.id])
            name = 'Odoo website ' + secrets.token_hex(6)
            result = settings._telnyx_api_request('POST', 'credential_connections', payload={
                'connection_name': name,
                'user_name': 'web' + secrets.token_hex(8),
                'password': 'Aa7' + secrets.token_hex(10),
                'sip_uri_calling_preference': 'unrestricted',
                'outbound': {'call_parking_enabled': True},
            }, timeout=10)
            data = result.get('data') if not has_errors(result) else None
            if not isinstance(data, dict) or not re.fullmatch(r'[0-9]{1,32}', str(data.get('id'))):
                raise UserError(translate('Check the guest connection in Telnyx before trying again.'))
            self.telnyx_website_connection = data['id']
        try:
            settings._check_guest_connection()
        except UserError:
            if not created:
                raise
            # Rolling back would lose the only reference to the new connection
            # and create another one on retry. Each guest call checks it again.
            return {'type': 'ir.actions.client', 'tag': 'display_notification', 'params': {
                'title': translate('Website calls'),
                'message': translate('Guest connection created but not verified. Choose Verify connection.'),
                'type': 'warning', 'sticky': True,
                'next': {'type': 'ir.actions.client', 'tag': 'reload'},
            }}
        return {'type': 'ir.actions.client', 'tag': 'display_notification', 'params': {
            'title': translate('Website calls'),
            'message': translate('Guest connection verified. Assign a website on the Telnyx number.'),
            'type': 'success', 'next': {'type': 'ir.actions.client', 'tag': 'reload'},
        }}
