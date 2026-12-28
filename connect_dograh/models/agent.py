import logging
import re
from xml.sax.saxutils import escape

import requests

from odoo import api, fields, models

from .settings import valid_media_url, valid_run_id

logger = logging.getLogger(__name__)


class DograhAgent(models.Model):
    _name = 'connect.dograh.agent'
    _description = 'Dograh AI Agent'
    _order = 'name'

    name = fields.Char(required=True)
    active = fields.Boolean(default=True)
    # Informational only: the called number -> workflow mapping lives in
    # Dograh (Phone Numbers page), exactly like its Asterisk ARI provider.
    workflow_id = fields.Char(
        string='Dograh Workflow',
        help='Dograh workflow this extension routes to. Informational: the '
             'actual mapping is configured in Dograh under Phone Numbers by '
             'assigning an inbound workflow to this extension number.')
    exten = fields.Many2one('connect.freeswitch.exten', readonly=True,
                            ondelete='set null', copy=False)
    exten_number = fields.Char(related='exten.number', store=True)
    record_calls = fields.Boolean(
        default=True,
        help='Record the call with the standard FreeSWITCH recording '
             'webhook. Dograh keeps its own run recording independently.')
    notes = fields.Text()

    def create_extension(self):
        self.ensure_one()
        return self.env['connect.freeswitch.exten'].create_extension(
            self, 'connect.dograh.agent')

    def _dograh_start_inbound_run(self, params, number):
        """POST the inbound webhook to Dograh and return its JSON reply.

        Returns a dict with ``websocket_url`` (and ``workflow_run_id``) on
        success, or ``None`` when Dograh is unreachable, rejects the call
        (no phone number / workflow / quota) or replies with an
        unexpected body.
        """
        settings = self.env['connect.settings'].sudo()
        api_url = settings.get_dograh_api_url()
        token = settings.get_param('dograh_service_token')
        account_id = settings.get_param('dograh_account_id')
        if not api_url or not token or not account_id:
            logger.error(
                'Dograh settings incomplete (URL, service token or account '
                'ID missing), cannot route call to agent %s.', self.name)
            return None
        from_number = params.get('Caller-Caller-ID-Number') or ''
        internal_number = ''
        if params.get('variable_odoo_connect_user_id') or params.get('variable_odoo_endpoint_id'):
            # The user directory knows the extension of a phone, which can
            # present its SIP login instead.
            internal_number = params.get('variable_effective_caller_id_number') or ''
        if params.get('variable_odoo_destination_number'):
            # A click-to-call leg presents the dialed number, or its own address
            # after a menu. The user can also have no number to report.
            from_number = params.get('variable_odoo_caller_id_number') or ''
        elif re.fullmatch(r'\+?[0-9]+', internal_number):
            from_number = internal_number
        elif params.get('Channel-HIT-Dialplan') == 'false':
            # A handset transferred the party it had called. FreeSWITCH swaps the
            # numbers of that leg only after this request.
            callee = params.get('Caller-Callee-ID-Number') or ''
            if re.fullmatch(r'\+?[0-9]+', callee):
                from_number = callee
        payload = {
            'provider': 'freeswitch',
            'account_id': account_id,
            'call_id': params.get('Caller-Unique-ID') or '',
            'from_number': from_number,
            'to_number': number,
            'direction': 'inbound',
            'call_status': 'ringing',
        }
        url = '{}/api/v1/telephony/inbound/run'.format(api_url)
        try:
            response = requests.post(
                url, json=payload,
                headers={'Authorization': 'Bearer {}'.format(token)},
                timeout=5)
        except requests.RequestException as e:
            logger.error('Dograh inbound run request failed: %s', e)
            return None
        try:
            data = response.json()
        except ValueError:
            logger.error(
                'Dograh inbound run: non-JSON reply (HTTP %s): %s',
                response.status_code, response.text[:200])
            return None
        if (response.status_code != 200 or not isinstance(data, dict)
                or not valid_media_url(data.get('websocket_url'))
                or not valid_run_id(data.get('workflow_run_id'))):
            # Validation errors come back as {"error": ..., "message": ...}.
            logger.error(
                'Dograh inbound run rejected (HTTP %s): %s',
                response.status_code,
                (data.get('error') if isinstance(data, dict) else None)
                or 'unexpected reply')
            return None
        return data

    @api.private
    def generate_dialplan(self, params, exten=None):
        """Render the FreeSWITCH dialplan routing this call into Dograh."""
        self.ensure_one()
        exten = exten or self.exten
        number = exten._dialed_number(params) if exten else ''
        settings = self.env['connect.settings'].sudo()
        run = self.active and self._dograh_start_inbound_run(params, number)
        if not run:
            # Fail with a busy signal so the caller is not left hanging. Verto ignores
            # "respond", and the call would end and be logged as a normal one.
            return (
                '<extension name="dograh_agent_{agent_id}_error">'
                '<condition field="destination_number" '
                'expression="^{number}$">'
                '<action application="hangup" data="USER_BUSY"/>'
                '</condition></extension>').format(
                    agent_id=self.id, number=escape(re.escape(number), {'"': '&quot;'}))
        recording_url = segment_url = ''
        if self.env['connect.freeswitch.exten']._already_recording(params):
            # A menu or queue left its own recording running. FreeSWITCH feeds
            # recordings in the order they were attached, so that one would miss
            # the agent's audio, which mod_audio_fork adds after it.
            base_url = settings.get_recording_webhook_url()
            segment_url = base_url and base_url + '/${uuid}__dograh.wav'
        elif self.record_calls:
            recording_url = settings.get_recording_webhook_url()
        return self.env['connect.freeswitch.template'].sudo().render(
            'dialplan_dograh_agent', {
                'agent_id': self.id,
                'number': re.escape(number),
                'ws_url': run['websocket_url'],
                'run_id': run.get('workflow_run_id') or '',
                'media_watchdog': run.get('media_watchdog') is True,
                'record_calls': self.record_calls,
                'recording_url': recording_url,
                'segment_url': segment_url,
            })
