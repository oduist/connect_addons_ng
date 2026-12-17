# -*- coding: utf-8 -*-
import logging
from urllib.parse import quote, urljoin

from markupsafe import escape

from odoo import fields, models, api, release
from odoo.exceptions import AccessError, UserError

from odoo.addons.connect.models.settings import debug

from .texml_response import VoiceResponse
from .utils import dial_outcome, format_telnyx_debug_payload

logger = logging.getLogger(__name__)


class Channel(models.Model):
    _inherit = 'connect.channel'

    telnyx_forward_to = fields.Char(string='Transferred to', readonly=True, copy=False)
    telnyx_forward_status = fields.Selection([
        ('requested', 'Requested'), ('returned', 'Returned to operator'),
        ('answered', 'Answered'), ('ended', 'Ended'),
    ], string='Transfer Status', readonly=True, copy=False)

    @api.model
    def _softphone_forward_telnyx(self, payload):
        """Replace the caller's TeXML while the operator still owns the bridge."""
        if not (self.env.user.has_group('connect.group_user')
                or self.env.user.has_group('connect.group_admin')):
            raise AccessError('Only Connect users can transfer calls.')
        channel = self._softphone_recording_channel(payload)
        parent = channel.parent_channel
        operator = channel.called_pbx_user
        if (not operator or operator.user != self.env.user or not operator.telnyx_client_enabled
                or not operator.telnyx_client_username
                or (channel.called or '').removeprefix('sip:').partition('@')[0]
                != operator.telnyx_client_username):
            raise AccessError('Transfer is available only on your own web phone.')
        if (not parent or not channel.call or parent.call != channel.call
                or channel.status != 'in-progress' or parent.status != 'in-progress'
                or channel.call.direction != 'incoming' or channel.telnyx_forward_status):
            raise UserError('Select an active incoming call that has not already been transferred.')
        number = str(payload.get('number') or '').strip()
        exten = self.env['connect.telnyx.exten'].sudo().search([
            ('number', '=', number), ('model', '=', 'connect.user')], limit=1)
        target = exten and exten._stored_dst()
        if (not target or target == operator or not target.active or not target.user.active
                or target.user.share or target.user.company_id not in self.env.companies):
            raise UserError('Select another employee’s Telnyx extension in an active company.')
        response = channel._telnyx_transfer_dial(target)
        if not response:
            raise UserError('The employee has no available phone. The original call is still connected.')
        settings = self.env['connect.settings'].sudo()
        account = settings._ensure_telnyx_account_sid()
        if not account:
            raise UserError('Configure the Telnyx account first.')
        channel.write({'telnyx_forward_to': number, 'telnyx_forward_status': 'requested'})
        try:
            settings._telnyx_api_request(
                'POST', f'texml/Accounts/{quote(account, safe="")}/Calls/{quote(parent.sid, safe="")}',
                payload={'Texml': str(response)}, timeout=6)
        except UserError as exc:
            raise UserError('Telnyx did not confirm the transfer. Check the call before retrying.') from exc
        return True

    def _telnyx_transfer_dial(self, employee, returning=False):
        self.ensure_one()
        parent = self.parent_channel
        adapter = self.env['connect.telnyx.callflow']
        if returning:
            if not employee.active or not employee.user.active or not employee.telnyx_client_enabled or (
                    not employee.telnyx_client_username or employee._telnyx_dnd_active()):
                return None
            uris = [employee._telnyx_credential_uri(employee.telnyx_client_username)]
            action = 'telnyx/webhook/callaction'
            timeout = employee.telnyx_client_ring_timeout
        else:
            uris = adapter._get_ring_uris(employee, parent.caller, check_registration=True)
            action = f'telnyx/webhook/transfer/{self.id}'
            timeout = employee.telnyx_parallel_timeout
            if len(uris) == 1:
                timeout = (employee.telnyx_sip_ring_timeout if uris[0] ==
                           employee._telnyx_credential_uri(employee.telnyx_sip_username)
                           else employee.telnyx_client_ring_timeout)
        if not uris:
            return None
        api_url = self.env['connect.settings'].sudo().get_param('api_url')
        attrs = {}
        if employee.record_calls:
            attrs.update(record='record-from-answer-dual',
                         recordingStatusCallback=urljoin(api_url, 'telnyx/webhook/recordingstatus'))
        response = VoiceResponse()
        response.append(adapter._build_dial(api_url, parent.caller, uris, action, timeout=timeout, **attrs))
        return response

    @api.model
    def _telnyx_transfer_result(self, channel_id, params):
        source = self.sudo().browse(channel_id).exists()
        response = VoiceResponse()
        response.hangup()
        if (not source or source.telnyx_forward_status != 'requested'
                or not source.parent_channel or source.parent_channel.sid != params.get('CallSid')):
            return response
        parent = source.parent_channel
        if (dial_outcome(params) and parent.status == 'in-progress'
                and source.called_pbx_user and not parent.call.channels.filtered(
                    lambda leg: leg.parent_channel == parent and leg.id > source.id
                    and leg.status in ('completed', 'in-progress'))):
            retry = source._telnyx_transfer_dial(source.called_pbx_user, returning=True)
            if retry:
                source.telnyx_forward_status = 'returned'
                return retry
        source.telnyx_forward_status = (
            'answered' if params.get('DialCallStatus') == 'completed' else 'ended')
        return response

    @api.model
    def _on_telnyx_call_status(self, params):
        """Telnyx TeXML webhook adapter: map params and delegate to core."""
        debug(
            self,
            'On channel status: %s' % format_telnyx_debug_payload(params),
        )
        generic = self._map_telnyx_params(params)
        return self.process_channel_event(generic)

    def _map_telnyx_params(self, params):
        """Map Telnyx TeXML webhook params (Twilio-compatible) to the
        generic channel event dict.

        Only the application webhook carries `Caller`/`Called`; the
        call-progress callbacks that follow report the same parties as
        `From`/`To` (plus `CallerId`). Without the fallbacks every event
        after the first one stored an empty number, leaving calls in the
        history with no caller and no callee.
        """
        existing = self.sudo().search(
            [('sid', '=', params['CallSid'])], limit=1)
        caller = (params.get('Caller') or params.get('From')
                  or params.get('CallerId') or existing.caller)
        called = params.get('Called') or params.get('To') or existing.called
        caller_user = self.env['connect.user']
        if caller and '@' in caller:
            # A SIP credential URI means nothing in the call history;
            # store the extension of the user it belongs to instead.
            caller_user = self.env['connect.user'].sudo(
            ).get_user_by_telnyx_uri(caller)
            if caller_user and caller_user.telnyx_exten.number:
                caller = caller_user.telnyx_exten.number
        return {
            'sid': params['CallSid'],
            'caller': caller,
            'caller_pbx_user_id': caller_user.id,
            'called': called,
            'to': params.get('To') or existing.to or called,
            'technical_direction': (
                params.get('Direction') or existing.technical_direction),
            'status': params.get('CallStatus') or existing.status,
            'duration': int(
                params.get('CallDuration') or existing.duration or 0),
            'call_type': 'phone',
            'parent_sid': params.get('ParentCallSid') or existing.parent_sid,
        }

    def telnyx_connect_notify(
        self, title='Connect', sticky=False, warning=False
    ):
        """Notify user about incoming call."""
        # The message is rendered as trusted HTML (markup()) on the
        # client, and self.caller / self.partner.name are attacker-
        # controlled (inbound caller-id, partner name), so every dynamic
        # value is HTML-escaped before interpolation to prevent XSS.
        caller = escape(self.caller or '')
        caller_avatar = '/web/static/img/placeholder.png'
        if self.partner:
            caller = """
                <p class="text-center"><strong>Partner:</strong>
                <a href='/web#id={}&model={}&view_type=form'>
                    {}
                </a>
                </p>
            """.format(self.partner.id, 'res.partner', escape(self.partner.name or ''))
            caller_avatar = '/web/image/res.partner/{}/image_1024'.format(
                self.partner.id
            )
        elif self.caller_user:
            caller_avatar = '/web/image/res.users/{}/image_1024'.format(
                self.caller_user.id
            )

        message = """
        <div class="d-flex align-items-center justify-content-center">
            <div>
                <img style="max-height: 100px; max-width: 100px;"
                        class="rounded-circle"
                        src="{}"/>
            </div>
            <div>
                <p class="text-center">Incoming call</p>
                {}
            </div>
        </div>
        """.format(caller_avatar, caller)

        if release.version_info[0] < 15:
            self.env['bus.bus'].sendone(
                'connect_actions_{}'.format(self.called_user.id),
                {
                    'action': 'notify',
                    'message': message,
                    'title': title,
                    'sticky': sticky,
                    'warning': warning,
                },
            )
        else:
            self.env['bus.bus']._sendone(
                'connect_actions_{}'.format(self.called_user.id),
                'connect_notify',
                {
                    'message': message,
                    'title': title,
                    'sticky': sticky,
                    'warning': warning,
                },
            )
        return True
