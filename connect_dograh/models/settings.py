import logging
import re
import secrets
import uuid

import requests

from odoo import api, fields, models
from odoo.exceptions import AccessError

from odoo.addons.connect.models.settings import PROTECTED_FIELDS

PROTECTED_FIELDS.append('display_dograh_service_token')

logger = logging.getLogger(__name__)


def valid_run_id(value):
    return value is None or bool(re.fullmatch(r'[1-9][0-9]{0,18}', str(value)))


def valid_media_url(value):
    return isinstance(value, str) and bool(re.fullmatch(
        r'wss?://[A-Za-z0-9._-]+(?::[0-9]+)?(?:[/?][A-Za-z0-9\-._~:/?=&%]*)?', value))


class Settings(models.Model):
    _inherit = 'connect.settings'

    dograh_api_url = fields.Char(
        string='Dograh API URL',
        help='Base URL of the self-hosted Dograh API, reachable from Odoo '
             '(e.g. https://dograh-api.example.com). FreeSWITCH must also '
             'reach the media WebSocket URL that Dograh advertises via its '
             'BACKEND_API_ENDPOINT setting.')
    dograh_account_id = fields.Char(
        default='odoo',
        help='Sent as account_id in inbound webhooks; must equal the '
             'Account ID of the FreeSWITCH telephony provider configured '
             'in Dograh.')
    # Shared secret for both control-plane directions: Odoo -> Dograh
    # inbound webhooks and Dograh -> Odoo /dograh/api/* callbacks (ADR-041).
    dograh_service_token = fields.Char(
        string='Dograh Service Token',
        groups='connect.group_admin',
        default=lambda self: secrets.token_urlsafe(32))
    display_dograh_service_token = fields.Char(
        string='Masked Dograh Service Token', groups='connect.group_admin')
    dograh_status = fields.Char(readonly=True)

    def write(self, vals):
        # Older forms write the masked twin. Core only copies nonempty values.
        if not self.env.context.get('skip_protected_fields'):
            vals = self._drop_masked_secrets(vals)
            for key in ('display_dograh_service_token', 'dograh_service_token'):
                if key in vals:
                    token = (vals[key] or '').strip()
                    self._validate_firewall_secret(token, label='Dograh Service Token')
                    vals = dict(vals, **{key: token or False})
                    if not token:
                        vals.update(dograh_service_token=False,
                                    display_dograh_service_token=False)
        return super().write(vals)

    @api.private
    def get_dograh_api_url(self):
        """Normalized Dograh API base URL (scheme required, no trailing /)."""
        url = (self.sudo().get_param('dograh_api_url') or '').strip()
        if not url:
            return ''
        if not url.startswith(('http://', 'https://')):
            url = 'https://' + url
        return url.rstrip('/')

    @api.model
    @api.private
    def dograh_originate(self, to_number, websocket_url, from_number=None,
                         run_id=None, media_watchdog=False):
        """Originate an outbound leg and fork its audio to Dograh.

        Called by Dograh's freeswitch provider (``initiate_call``) for
        campaign/test calls. Dials ``to_number`` through the matching
        outgoing route and hunts the answered leg into the
        ``dograh_outbound`` dialplan, which attaches mod_audio_fork to
        ``websocket_url`` and parks.

        Returns ``(result_dict, None)`` on success or
        ``(error_dict, http_status)`` on failure.
        """
        if not isinstance(to_number, str):
            return {'error': 'invalid to_number'}, 400
        if from_number is not None and not isinstance(from_number, str):
            return {'error': 'invalid from_number'}, 400
        if not valid_run_id(run_id):
            return {'error': 'invalid workflow_run_id'}, 400
        to_number = re.sub(r'[\s()\-.]', '', to_number)
        # Both values are interpolated into the FreeSWITCH originate
        # dialstring, so they must not carry originate metacharacters
        # ({}[]<>,&'|" etc. — ADR-140).
        if not re.fullmatch(r'\+?[0-9*#]{1,20}', to_number):
            return {'error': 'invalid to_number'}, 400
        if not valid_media_url(websocket_url):
            return {'error': 'invalid websocket_url'}, 400
        caller_number = re.sub(r'[\s()\-.]', '', from_number or '')
        CallerID = self.env['connect.freeswitch.outgoing_callerid'].sudo()
        Exten = self.env['connect.freeswitch.exten'].sudo()
        # Campaigns draw from every Dograh phone number, including the agent
        # extensions, which a trunk cannot present as caller ID. Dograh lowers
        # their case and adds a + to extensions of eight or more digits.
        if not re.fullmatch(r'\+?[0-9*#]{1,20}', caller_number) or (
                not CallerID.search_count([('number', '=', caller_number)], limit=1)
                and (Exten._find_by_dialed_number(caller_number)
                     or Exten.search_count(
                         [('number', '=', caller_number.lstrip('+'))], limit=1))):
            caller_number = ''
        if not caller_number:
            default_cid = CallerID.search([('is_default', '=', True)], limit=1)
            caller_number = default_cid.number or '' if default_cid else ''

        route = self.env['connect.freeswitch.outgoing_route'].sudo()._matching_route(to_number)
        if not route:
            return {'error': 'no outgoing route for {}'.format(
                to_number)}, 404
        dial_string = route._build_bridge_data(
            route.gateway.name, to_number,
            strip=route.strip, prefix=route.prefix or '')

        call_uuid = str(uuid.uuid4())
        variables = [
            'origination_uuid={}'.format(call_uuid),
            'ignore_early_media=true',
            'originate_timeout=25',
            # Never disclose a name on the PSTN leg (ADR-139).
            "origination_caller_id_name=''",
            'odoo_call_direction=outgoing',
            # The answered leg moves to dograh_outbound, which replaces the
            # destination in its CDR. Keep the dialed number for the call log.
            'odoo_destination_number={}'.format(to_number),
            'absolute_codec_string=PCMU,PCMA',
            'dograh_ws_url={}'.format(websocket_url),
            # Without a number FreeSWITCH would present 0000000000.
            'origination_caller_id_number={}'.format(caller_number or 'anonymous'),
        ]
        if caller_number:
            variables.append('odoo_caller_id_number={}'.format(caller_number))
        if run_id:
            variables.append('odoo_dograh_run_id={}'.format(run_id))
        if media_watchdog is True:
            variables.append('dograh_media_watchdog=true')
        # The originate API strips quotes, so another delimiter has to protect
        # the comma of the codec list. None of the values can contain it.
        cmd = '{{^^;{}}}{} dograh_outbound XML default'.format(
            ';'.join(variables), dial_string)
        logger.info('Dograh originate %s for run %s', call_uuid, run_id)
        result = self.sudo().freeswitch_api('originate', cmd)
        if result is False:
            return {'error': 'freeswitch unreachable'}, 502
        if result.startswith('-ERR'):
            logger.error('Dograh originate failed: %s', result)
            return {'error': result.strip()}, 502
        return {'call_uuid': call_uuid,
                'status': 'answered',
                'from_number': caller_number}, None

    def check_dograh_status(self):
        self.ensure_one()
        if not self.env.su and not self.env.user.has_group('connect.group_admin'):
            raise AccessError('Connect administrator access is required.')
        api_url = self.get_dograh_api_url()
        if not api_url:
            self.dograh_status = 'NOT CONFIGURED'
            return
        try:
            response = requests.get(
                '{}/api/v1/health'.format(api_url), timeout=5)
            if response.status_code == 200:
                version = response.json().get('version') or ''
                self.dograh_status = 'UP {}'.format(version).strip()
            else:
                self.dograh_status = 'DOWN (HTTP {})'.format(
                    response.status_code)
        except Exception as e:
            logger.warning('Dograh health check failed: %s', e)
            self.dograh_status = 'DOWN'
