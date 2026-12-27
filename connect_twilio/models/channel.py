# -*- coding: utf-8 -*-
import logging
from urllib.parse import urlencode, urlsplit, urlunsplit

from markupsafe import escape

from odoo import SUPERUSER_ID, models, api, fields, release
from odoo.exceptions import AccessError, UserError

from twilio.twiml.voice_response import VoiceResponse

from odoo.addons.connect.models.channel import CALL_END_STATUSES
from odoo.addons.connect.models.settings import debug
from .settings import MAX_EXTEN_LEN
from .twilio_api import paid_request, request as api_request, valid_sid

logger = logging.getLogger(__name__)

# Recording statuses that mean "audio is still being captured". Twilio's
# terminal states are 'completed', 'absent', 'deleted' and 'stopped'; a
# running recording shows up as 'processing' (or 'in-progress'/'paused'
# depending on how it was started), so all three count as live.
TWILIO_LIVE_RECORDING_STATUSES = ('in-progress', 'processing', 'paused')


class Channel(models.Model):
    _inherit = 'connect.channel'

    # A queue or conference leg must never repeat an unconfirmed paid POST.
    twilio_dispatched = fields.Boolean(copy=False, groups='connect.group_admin')
    twilio_queue_cancel_requested = fields.Boolean(copy=False, groups='connect.group_admin')
    twilio_queue_sequence = fields.Integer(copy=False, groups='connect.group_admin')
    twilio_queue_entry_id = fields.Many2one('connect.twilio.queue.entry', index=True, copy=False,
                                            groups='connect.group_admin')

    @api.model
    def on_call_status(self, params):
        """Twilio webhook adapter: map Twilio params and delegate to core."""
        # TwiML rendering may use sudo for PBX configuration, including
        # during an ordinary user's preview. That is not webhook authority.
        if self.env.uid != SUPERUSER_ID:
            if self.env.user != self.env.ref('connect.user_connect_webhook'):
                raise AccessError('Call status is accepted only from the Twilio webhook.')
            if not self.env['connect.settings'].get_param('twilio_verify_requests'):
                params = dict(params, AccountSid=None)
        return self.sudo()._twilio_status(params)

    # connect_voicetel extends the same model with its own version of the
    # helpers below. Keep Twilio names, or the last loaded module wins.
    def _twilio_strip_exten_plus(self, number):
        """Undo the E.164 prefix Twilio puts on an extension used as caller ID.

        Internal calls hand Twilio a bare extension (``100``) as the caller
        ID, and Twilio echoes it back in its webhooks as ``+100``. Map it back
        to the extension so the ledger shows ``100`` instead of a bogus
        phone number.
        """
        if not isinstance(number, str) or not number.startswith('+'):
            return number
        candidate = number[1:]
        if not candidate.isdigit() or len(candidate) > MAX_EXTEN_LEN:
            return number
        exten = self.env['connect.twilio.exten'].sudo().search(
            [('number', '=', candidate)], limit=1
        )
        return candidate if exten else number

    def _map_twilio_params(self, params):
        """Map Twilio webhook params to generic channel event dict."""
        def strip_whatsapp(v):
            return (
                v.split(':', 1)[1]
                if isinstance(v, str) and v.startswith('whatsapp:')
                else v
            )

        caller_raw = params.get('Caller')
        called_raw = params.get('Called')
        to_raw = params.get('To')
        call_type = (
            'whatsapp'
            if any(
                isinstance(x, str) and x.startswith('whatsapp:')
                for x in [caller_raw, called_raw, to_raw]
            )
            else 'phone'
        )

        return {
            'sid': params['CallSid'],
            'caller': self._twilio_strip_exten_plus(strip_whatsapp(caller_raw)),
            'called': self._twilio_strip_exten_plus(strip_whatsapp(called_raw)),
            'to': strip_whatsapp(to_raw),
            'technical_direction': params['Direction'],
            'status': params['CallStatus'],
            'duration': int(params.get('CallDuration', 0)),
            'call_type': call_type,
            'parent_sid': params.get('ParentCallSid'),
        }

    @api.model
    def _twilio_softphone_channel(self, payload):
        channel = self._softphone_recording_channel(payload)
        account = self.env['connect.settings'].get_param('account_sid')
        if (not channel.sid.startswith('CA') or channel.company_id and channel.company_id not in self.env.companies
                or channel.twilio_account_sid and (not valid_sid(channel.sid, 'CA')
                                                  or channel.twilio_account_sid != account)):
            raise AccessError('Select a call in the current Twilio account and an active company.')
        return channel

    def _check_twilio_recording(self, row, call_sid, recording_sid=None):
        if self.twilio_account_sid and (
                row.account_sid != self.twilio_account_sid or row.call_sid != call_sid
                or not valid_sid(row.sid, 'RE') or recording_sid and row.sid != recording_sid):
            raise UserError('Twilio did not confirm the requested recording. Check its state before retrying.')
        return row

    def _twilio_recording_call_sids(self):
        """Call SIDs that may carry a recording for this channel.

        A callflow records on the leg that runs ``<Dial record=...>`` — the
        parent — while manual softphone recording is created on this leg, so
        both have to be considered before reporting a state.
        """
        self.ensure_one()
        sids = []
        channel = self
        while channel:
            if channel.sid and channel.sid not in sids:
                sids.append(channel.sid)
            parent = channel.parent_channel
            if not parent and channel.parent_sid:
                parent = self.sudo().search(
                    [('sid', '=', channel.parent_sid)], limit=1)
            if not parent or not parent.sid or parent.sid in sids:
                break
            if (parent.twilio_account_sid != self.twilio_account_sid
                    or parent.company_id and parent.company_id not in self.env.companies):
                raise AccessError('Check the account and company of the parent call before controlling its recording.')
            if self.call != parent.call:
                # Earlier callflows can keep the parent on a separate call.
                # Require the same participant check on both records.
                parent._check_softphone_recording_access(self.env.user)
            channel = parent
        return sids

    def _twilio_active_recording(self, *, strict=False):
        """Return ``(call_sid, recording_sid)`` of a recording running now.

        Twilio is the only authority on this: recording may have been started
        by a callflow, by the per-user Record Calls option or manually from
        the softphone, and only the API knows which of them is live.
        """
        self.ensure_one()
        try:
            client = self.env['connect.settings'].sudo().get_client()
        except Exception as exc:
            logger.warning('Twilio client unavailable (%s)', type(exc).__name__)
            if strict:
                raise UserError('Could not verify the current recording. Check Twilio and try again.') from None
            return '', ''
        for call_sid in self._twilio_recording_call_sids():
            try:
                # The SDK cannot filter by status. A live call can also
                # report 'processing' while the recording is running.
                recordings = [
                    recording
                    for recording in client.calls(call_sid).recordings.list(
                        limit=20)
                    if getattr(recording, 'status', '')
                    in TWILIO_LIVE_RECORDING_STATUSES
                ]
            except Exception as exc:
                logger.warning('Twilio recording lookup failed (%s)', type(exc).__name__)
                if strict:
                    raise UserError('Could not verify the current recording. Check Twilio and try again.') from None
                continue
            if len(recordings) > 1:
                raise UserError('Several live recordings match this call. Check Twilio before choosing one.')
            if recordings:
                return call_sid, self._check_twilio_recording(recordings[0], call_sid).sid
        return '', ''

    @api.model
    def _softphone_recording_state_twilio(self, payload):
        channel = self._twilio_softphone_channel(payload)
        result = channel._softphone_recording_payload()
        if result['state'] in ('off', '') and not result['recording_ref']:
            call_sid, recording_sid = channel._twilio_active_recording()
            if call_sid:
                result['state'] = 'on'
                result['recording_ref'] = recording_sid
        return result

    @api.model
    def _softphone_recording_start_twilio(self, payload):
        channel = self._twilio_softphone_channel(payload)
        if channel.sudo().twilio_room_id:
            raise UserError('Use the conference controls on the call card.')
        channel._check_softphone_recording_active()
        if channel.recording_state == 'on':
            return channel._softphone_recording_payload()
        channel.sudo().write({
            'recording_state': 'starting',
            'recording_control_error': False,
        })
        try:
            settings = self.env['connect.settings'].sudo()
            kwargs = settings._twilio_capture_options()

            def start():
                resource = settings.get_client().calls(channel.sid).recordings
                row = api_request('starting the recording', resource.create, **kwargs)
                return {'sid': channel._check_twilio_recording(row, channel.sid).sid}

            receipt = paid_request(self.env, 'CreateCallRecording', (channel.id, channel.sid), kwargs, start)
            channel.sudo().write({
                'recording_state': 'on',
                'recording_control_ref': receipt['sid'],
                'recording_control_error': False,
            })
        except UserError as exc:
            channel.sudo().write({'recording_state': 'error', 'recording_control_error': str(exc)})
            raise
        return channel._softphone_recording_payload()

    @api.model
    def _softphone_recording_stop_twilio(self, payload):
        channel = self._twilio_softphone_channel(payload)
        if channel.sudo().twilio_room_id:
            raise UserError('Use the conference controls on the call card.')
        channel._check_softphone_recording_active()
        call_sid, recording_ref = channel._twilio_active_recording(strict=True)
        running = bool(call_sid)
        if not running:
            call_sid = channel.sid
            recording_ref = channel.recording_control_ref or 'Twilio.CURRENT'
        if recording_ref == 'manual-off':
            return channel._softphone_recording_payload()
        if channel.twilio_account_sid and recording_ref != 'Twilio.CURRENT' and not valid_sid(recording_ref, 'RE'):
            raise UserError('Check the recording identifier before stopping.')
        channel.sudo().write({
            'recording_state': 'stopping',
            'recording_control_error': False,
        })
        try:
            client = self.env['connect.settings'].sudo().get_client()
            ref = client.calls(call_sid).recordings(recording_ref)
            expected = None if recording_ref == 'Twilio.CURRENT' else recording_ref
            # The other party can stop a shared recording first. Twilio then
            # refuses this command and the phone would offer only Stop.
            finished = False
            if not running and valid_sid(recording_ref, 'RE'):
                row = api_request('recording lookup', ref.fetch, allow_missing=True)
                # A recording deleted in Twilio is no longer running either.
                finished = (row is None or channel._check_twilio_recording(row, call_sid, expected).status
                            not in TWILIO_LIVE_RECORDING_STATUSES)
            if not finished:
                row = api_request('stopping the recording', ref.update, status='stopped', allow_missing=not running)
                if row is not None:
                    channel._check_twilio_recording(row, call_sid, expected)
            if channel.call.sudo().twilio_paused_sid == recording_ref:
                channel.call.sudo().twilio_paused_sid = False
            channel.sudo().write({
                'recording_state': 'off',
                'recording_control_ref': 'manual-off',
                'recording_control_error': False,
            })
        except UserError as exc:
            channel.sudo().write({'recording_state': 'error', 'recording_control_error': str(exc)})
            raise
        return channel._softphone_recording_payload()

    def _softphone_forward_twilio(self, payload):
        """Blind-transfer the call this softphone leg belongs to.

        The other party's leg is pointed back at the same TwiML application
        that routes every outgoing call, with the destination carried in
        `forward_to`. Routing is therefore not reimplemented here: an
        extension resolves to the colleague's client or SIP phone and an
        external number is dialled with the usual caller ID, because
        `connect.twilio.domain.route_call()` does the deciding either way.

        Redirecting the *other* leg is what makes this work in both
        directions. On an inbound call that leg is the customer; on an
        outbound one it is the person we called. Either way it is the party
        who should end up talking to the forward target, and our own leg drops
        as soon as the bridge goes away.
        """
        channel = self._twilio_softphone_channel(payload)
        # Same resolution and ownership checks the recording controls use:
        # the helper answers "which live leg is this softphone on, and may
        # this user touch it?", which is not specific to recording.
        if channel.sudo().twilio_room_id:
            raise UserError('Use the conference controls on the call card.')
        channel._check_softphone_recording_active()
        # route_call() refuses WhatsApp and hangs up. Refuse before moving
        # the customer so the conversation stays connected.
        if 'whatsapp' in (channel.call_type, channel.call.call_type):
            raise UserError('WhatsApp calls cannot be forwarded.')
        number = (payload.get('number') or '').strip()
        if not number:
            raise UserError('No number to forward the call to.')

        client = self.env['connect.settings'].get_client()
        other_sid = channel._twilio_forward_target_sid(client)

        pbx_user = (
            channel.caller_pbx_user
            or channel.called_pbx_user
            or self.env.user.connect_user
        )
        application = pbx_user.domain.application or pbx_user.application
        account = self.env['connect.settings'].get_param('account_sid')
        if (not application or application.twilio_linked or not application.voice_url
                or application.twilio_account_sid and application.twilio_account_sid != account):
            raise UserError(
                'No Twilio application is configured to route the forwarded '
                'call. Set a SIP domain application in Connect settings.')

        # Announce before moving them. Being redirected mid-sentence with no
        # warning reads as a dropped call; a short line and a beat of silence
        # is what the other Connect generation plays here too.
        response = VoiceResponse()
        response.say('Transferring your call now.')
        response.pause(length=1)
        response.redirect(
            self._twilio_url_with_query(application.voice_url, {'forward_to': number}),
            method='POST',
        )

        options = {'twiml': str(response)}

        def forward():
            row = api_request('call transfer', client.calls(other_sid).update, **options)
            if channel.twilio_account_sid and (row.account_sid != channel.twilio_account_sid or row.sid != other_sid):
                raise UserError('Twilio did not confirm the transfer. Check the call before retrying.')
            return {'sid': other_sid}

        # The redirect interrupts <Dial> without its action callback, so the
        # finished walk stays recorded. Without this a transfer back to a
        # colleague who already took the call skips their phone.
        self.env['connect.twilio.user_callflow_call'].sudo().search(
            [('call', '=', channel.call.id)]).unlink()
        paid_request(self.env, 'UpdateCall', (channel.id, other_sid), options, forward)
        debug(self, 'Forwarded channel for call %s' % channel.call.id)
        return {'forwarded_to': number, 'channel_sid': other_sid}

    def _twilio_forward_target_sid(self, client):
        """The SID of the leg to move: the other party on this call.

        The ledger answers this without a round-trip, and answers it the same
        way in both directions -- the sibling of the softphone's leg is the
        customer on an inbound call and the callee on an outbound one, and is
        never our own leg, so the `<Dial>` we are running cannot be torn down
        underneath us.

        It only answers when the ledger is complete, though. A channel row
        still in flight, or a third leg left up by a ring group, and there is
        no single sibling to pick. Twilio knows regardless, so fall back to
        asking it rather than refusing a transfer the user can see is
        possible.
        """
        self.ensure_one()
        siblings = (self.call.channels - self).filtered(
            lambda c: c.status not in CALL_END_STATUSES)
        if len(siblings) == 1:
            if (siblings.twilio_account_sid != self.twilio_account_sid or not siblings.sid
                    or siblings.sid == self.sid or self.twilio_account_sid and not valid_sid(siblings.sid, 'CA')):
                raise UserError('Check the other call leg and its Twilio account before transferring.')
            return siblings.sid

        logger.info(
            'Ledger shows %s other live legs on call %s; asking Twilio which '
            'leg to forward', len(siblings), self.call.id)
        live = self._twilio_sibling_sid(client)
        if not live:
            raise UserError(
                'This call cannot be forwarded: there is no other party on '
                'the line.')
        return live

    def _twilio_sibling_sid(self, client):
        """Ask Twilio for the other leg: our parent, or failing that our child.

        A softphone leg is the child on an inbound call (the customer dialled
        in and the platform dialled us) and the parent on an outbound one (we
        dialled out), so the other party is whichever of the two we are not.
        """
        self.ensure_one()
        ours = api_request('call lookup', client.calls(self.sid).fetch)
        account = self.twilio_account_sid
        if account and (ours.account_sid != account or ours.sid != self.sid or ours.status != 'in-progress'):
            raise UserError('Twilio could not confirm your active call.')
        parent_sid = ours.parent_call_sid
        if parent_sid:
            if parent_sid == self.sid or account and not valid_sid(parent_sid, 'CA'):
                raise UserError('Twilio returned an unexpected parent call.')
            if account and self._twilio_fetch(client, parent_sid).status != 'in-progress':
                raise UserError('The parent call is no longer active.')
            return parent_sid
        children = api_request('call legs', client.calls.list, parent_call_sid=self.sid, limit=21, page_size=21)
        live = [child for child in children if child.status not in CALL_END_STATUSES]
        if len(live) > 1 or len(children) > 20:
            raise UserError('Several call legs may be active. Wait for one connected party before transferring.')
        if live:
            child = live[0]
            if child.sid == self.sid or account and (
                    child.account_sid != account or child.parent_call_sid != self.sid
                    or child.status != 'in-progress' or not valid_sid(child.sid, 'CA')):
                raise UserError('Twilio could not confirm the connected party.')
            return child.sid
        return None

    @api.model
    def _twilio_url_with_query(self, url, params):
        """Add query parameters to a URL that may already carry a fragment.

        TwiML voice URLs end in `#e=<edge>`, so appending `?x=y` naively would
        bury the query inside the fragment and Twilio would never send it.
        """
        parts = urlsplit(url)
        query = '&'.join(filter(None, [parts.query, urlencode(params)]))
        return urlunsplit(
            (parts.scheme, parts.netloc, parts.path, query, parts.fragment))

    def connect_notify(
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
