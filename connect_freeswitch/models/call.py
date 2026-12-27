import logging
import re
from contextlib import contextmanager
from datetime import datetime, timezone
from odoo import fields, models, api, _
from odoo.exceptions import UserError
from odoo.addons.connect.models.settings import debug
from odoo.addons.connect.models.call import CALL_END_STATUSES

logger = logging.getLogger(__name__)

# FreeSWITCH hangup causes → connect call statuses
HANGUP_CAUSE_MAP = {
    'NORMAL_CLEARING': 'completed',
    'ORIGINATOR_CANCEL': 'canceled',
    'USER_BUSY': 'busy',
    'NO_ANSWER': 'no-answer',
    'NO_USER_RESPONSE': 'no-answer',
    'CALL_REJECTED': 'busy',
    'NORMAL_TEMPORARY_FAILURE': 'failed',
    'RECOVERY_ON_TIMER_EXPIRE': 'no-answer',
    'ALLOTTED_TIMEOUT': 'no-answer',
    'PROGRESS_TIMEOUT': 'no-answer',
    'LOSE_RACE': 'canceled',
    'PICKED_OFF': 'canceled',
    'BLIND_TRANSFER': 'completed',
    'ATTENDED_TRANSFER': 'completed',
    'UNALLOCATED_NUMBER': 'failed',
    'SUBSCRIBER_ABSENT': 'failed',
    'DESTINATION_OUT_OF_ORDER': 'failed',
    'INVALID_NUMBER_FORMAT': 'failed',
    'NORMAL_UNSPECIFIED': 'completed',
}


def clean_dialstring_name(name):
    """Drop originate metacharacters from a display name (ADR-140).

    The colon is one of them: ":_:" starts another originate target, even
    inside a quoted variable.
    """
    return re.sub(r"""[${}\[\]<>,&|'"\\:]""", '', name or '')


class Call(models.Model):
    _inherit = 'connect.call'

    fs_parked_slot = fields.Many2one(
        'connect.freeswitch.parking.slot',
        compute='_compute_fs_parked_slot', store=False,
        string='Parked On')
    fs_call = fields.Boolean(compute='_compute_fs_call', string='FreeSWITCH Call')

    @api.depends('channels.freeswitch_leg')
    def _compute_fs_call(self):
        for rec in self:
            rec.fs_call = any(rec.sudo().channels.mapped('freeswitch_leg'))

    def _compute_fs_parked_slot(self):
        Slot = self.env['connect.freeswitch.parking.slot']
        for rec in self:
            rec.fs_parked_slot = Slot.search(
                [('parked_call', '=', rec.id)], limit=1)

    def action_fs_park(self):
        """Park this call on the first available slot.

        Raises UserError if no free slot is configured.
        """
        self.ensure_one()
        if self.status in CALL_END_STATUSES:
            raise UserError(_("This call is already ended."))
        if self.fs_parked_slot:
            raise UserError(
                _("This call is already parked on slot %s.",
                  self.fs_parked_slot.exten))
        Slot = self.env['connect.freeswitch.parking.slot']
        slot = Slot.search(
            [('active', '=', True), ('parked_uuid', '=', False)],
            order='sequence, exten', limit=1)
        if not slot:
            raise UserError(
                _("No free parking slots available. Configure additional "
                  "slots under Connect → Configuration → Parking Slots."))
        return slot.action_park_call(self.id)

    @api.model
    def action_fs_park_by_uuid(self, uuid, slot_id=None):
        """Park a live call identified by a FreeSWITCH channel UUID.

        Invoked from the Verto phone widget which only knows its local
        Verto callId (the A-leg UUID). `connect.channel` records are
        only created at CDR (hangup), so we cannot rely on the DB
        during an active call — we ask FreeSWITCH directly for the
        bridged B-leg and caller identity, and park that leg on the
        requested slot (or the first free slot if none was specified).
        """
        Slot = self.env['connect.freeswitch.parking.slot']
        if slot_id:
            slot = Slot.browse(int(slot_id))
            if not slot.exists() or not slot.active:
                raise UserError(_("Selected parking slot is not available."))
        else:
            slot = Slot.search(
                [('active', '=', True), ('parked_uuid', '=', False)],
                order='sequence, exten', limit=1)
            if not slot:
                raise UserError(_("No free parking slots available."))
        return slot.action_park_channel_uuid(uuid)

    @api.model
    def _fs_callback_legs(self, connect_user, domain, display_name, display_number):
        """Build the user's callback for click-to-call and parking retrieval."""
        display_name = clean_dialstring_name(display_name)
        a_leg_parts = []
        # SIP endpoints with originate_ring enabled
        endpoints = self.env['connect.freeswitch.endpoint'].search([
            ('connect_user_id', '=', connect_user.id),
            ('active', '=', True),
            ('originate_ring', '=', True),
            ('auth_user', '!=', False),
        ])
        for ep in endpoints:
            leg_vars = [
                'leg_timeout=30',
                "origination_caller_id_name='{}'".format(display_name),
                'origination_caller_id_number={}'.format(display_number),
            ]
            if ep.auto_answer_header:
                # Parse header: "Alert-Info:answer-after=0" → sip_h_Alert-Info=answer-after=0
                header_name, _, header_value = ep.auto_answer_header.partition(':')
                if header_name and header_value:
                    # The originate API splits on spaces: quote the value, and
                    # a SIP header name cannot contain a space at all.
                    leg_vars.append("sip_h_{}='{}'".format(
                        header_name.strip().replace(' ', '-'), header_value.strip()))
            a_leg_parts.append(
                '[{}]user/fs_ep+{}+@{}'.format(','.join(leg_vars), ep.id, domain))

        # WebRTC (Verto) leg from user.
        # The Verto contact is addressed by the user's Verto login
        # (<login-local><res.users.id>), matching the FS XML directory. See
        # specs/decisions/016-verto-login-uses-user-id.md.
        if connect_user.webrtc_enabled and connect_user.originate_ring \
                and connect_user.user:
            verto_login = connect_user._get_verto_login()
            a_leg_parts.append(
                "[leg_timeout=30,origination_caller_id_name='{name}'"
                ",origination_caller_id_number={num}"
                ",verto_h_auto_answer=true]user/{login}@{domain}".format(
                    name=display_name,
                    num=display_number,
                    login=verto_login,
                    domain=domain))

        if not a_leg_parts:
            raise UserError("You don't have any ringable endpoints configured.")

        return ','.join(a_leg_parts), endpoints

    @api.model
    def originate_call(self, number, res_model=None, res_id=None):
        """Originate a call via FreeSWITCH.

        Rings the current user's endpoints (a-leg), then bridges to the
        target number via the matching outgoing route (b-leg).
        For internal extensions, bridges directly without a gateway.
        """
        settings = self.env['connect.settings']

        # Dots are separators too, as in 01.23.45.67.89. A slash is not: it
        # often separates two numbers, which must not be dialed as one.
        number = re.sub(r'[\s()\-.]', '', number or '')
        if not number:
            raise UserError("No phone number provided.")
        # The number is interpolated into the FreeSWITCH originate
        # dialstring (channel variables and bridge data) via str.format,
        # so it must not carry originate metacharacters ({}[]<>,&'|" etc.).
        # Restrict to an optional leading '+' followed by digits and the
        # DTMF feature-code characters '*'/'#' (ADR-140).
        if not re.fullmatch(r'\+?[0-9*#]{1,20}', number):
            raise UserError("Invalid phone number: {}".format(number))

        domain = settings.get_param('freeswitch_domain')
        if not domain:
            raise UserError("FreeSWITCH domain is not configured.")

        # Resolve partner
        partner_id = False
        caller_name = ''
        if res_model and res_id:
            obj = self.env[res_model].browse(res_id)
            if obj.exists():
                if res_model == 'res.partner':
                    partner_id = res_id
                    caller_name = obj.display_name
                elif hasattr(obj, 'partner_id') and obj.partner_id:
                    partner_id = obj.partner_id.id
                    caller_name = obj.partner_id.display_name
                elif hasattr(obj, 'partner') and obj.partner:
                    partner_id = obj.partner.id
                    caller_name = obj.partner.display_name

        # Get current user's connect_user and endpoints
        user = self.env.user
        connect_user = self.env['connect.user'].search([
            ('user', '=', user.id),
            ('active', '=', True),
        ], limit=1)
        if not connect_user:
            raise UserError("You don't have a Connect user configured.")

        a_leg, endpoints = self._fs_callback_legs(
            connect_user, domain, caller_name or number, number)

        # Check if target is an internal extension
        exten = self.env['connect.freeswitch.exten']._find_by_dialed_number(number)

        # Caller ID for b-leg (what the called party sees)
        first_ep = endpoints[:1]
        # A pattern such as 10(1|2) is no caller ID and would break the string.
        own_number = connect_user.freeswitch_exten_number or ''
        if not re.fullmatch(r'[0-9A-Za-z*#+]+', own_number):
            own_number = ''
        if exten:
            caller_number = own_number or first_ep.auth_user or ''
        else:
            # Per-user outgoing CallerID, else the system-wide default DID
            # (is_default), else the extension — symmetric with the Twilio
            # path and the UA-originated dialplan override (ADR-027, #96).
            default_cid = self.env['connect.freeswitch.outgoing_callerid'].sudo().search(
                [('is_default', '=', True)], limit=1)
            caller_number = (
                connect_user.freeswitch_outgoing_callerid.number
                or default_cid.number
                or own_number
                or first_ep.auth_user
                or ''
            )

        if not exten:
            route = self.env['connect.freeswitch.outgoing_route']._matching_route(number)
            if not route:
                raise UserError(
                    "No outgoing route found for number: {}".format(number))
            b_leg = route._build_bridge_data(
                route.gateway.name, number, strip=route.strip, prefix=route.prefix or '')

        # Build originate command
        cid_name = clean_dialstring_name(caller_name or caller_number)
        variables = [
            "origination_caller_id_name='{}'".format(cid_name),
            "origination_caller_id_number={}".format(caller_number),
            "odoo_caller_pbx_user_id={}".format(connect_user.id),
            # `originate user/<login>@<domain>` makes the A-leg's
            # caller_profile.destination_number the resolved user URI
            # (e.g. "u:<verto-uuid>"), not the dialled number. Stash
            # the real destination so the CDR parser can recover it.
            "odoo_destination_number={}".format(number),
            # The A-leg goes through the user directory, which seeds
            # effective_caller_id_* from the user's extension and
            # silently overrides any globals we try to set. Stash the
            # intended caller-id on a custom variable that the CDR
            # parser can pick up — symmetric with the dialplan SET
            # that UA-originated calls do via ADR-021.
            "odoo_caller_id_name='{}'".format(cid_name),
            "odoo_caller_id_number={}".format(caller_number),
        ]
        if partner_id:
            variables.append("odoo_partner_id={}".format(partner_id))

        if exten:
            # Hand off to the same XML routing as a handset call. This covers
            # queues, IVRs and agent extensions without reading another user's
            # private endpoint records under the initiating user's account.
            destination = '{} XML default'.format(number)
        else:
            # Never disclose the internal display name to the PSTN (ADR-139).
            # The originate API strips quotes before `bridge` runs, so another
            # delimiter has to protect the comma of the codec list. An empty
            # number would fall back to the one of the user directory, which is
            # the user's name for a web phone without an extension.
            destination = (
                "&bridge([^^:origination_caller_id_name=_undef_:origination_caller_id_number={}:"
                "absolute_codec_string=PCMU,PCMA]{})".format(caller_number or 'anonymous', b_leg))
        cmd = '{{{}}}{} {}'.format(','.join(variables), a_leg, destination)

        result = settings.freeswitch_api('originate', cmd)
        if not result or result.startswith('-ERR'):
            logger.error("FreeSWITCH originate failed: %s", result)
            raise UserError(
                "Failed to originate call: {}".format(result or 'no response'))

        return True

    @api.model
    @api.private
    def on_freeswitch_cdr(self, cdr_data):
        """Process a FreeSWITCH CDR event.

        Args:
            cdr_data: dict parsed from mod_xml_cdr XML with keys:
                uuid (str): FreeSWITCH channel UUID
                caller (str): Caller ID number
                called (str): Destination number
                direction (str): 'inbound' or 'outbound'
                hangup_cause (str): FreeSWITCH hangup cause
                duration (int): Call duration in seconds (billsec)
                caller_pbx_user_id (int): connect.user ID from channel variable (optional)
                called_pbx_user_id (int): connect.user ID (optional)
                other_leg_uuid (str): Other leg UUID for linking (optional)
                odoo_call_direction (str): dialplan-stamped business
                    direction, 'inbound' or 'outgoing' (optional; preferred
                    over the native FreeSWITCH `direction` when present)
                start_epoch (int): UTC start of the leg (optional)

        Returns:
            call id or False
        """
        self = self.sudo()
        uuid = cdr_data['uuid']
        if (cdr_data.get('hangup_cause') == 'LOSE_RACE'
                and not cdr_data.get('other_leg_uuid')):
            # Another device or browser tab of the user answered the callback.
            # An API originate has no parent leg, so every loser posts a CDR.
            return False
        # Trunk, IVR and queue legs carry no chain variable, but their parent is
        # the leg whose own CDR locks the same key.
        chain_id = cdr_data.get('chain_id') or cdr_data.get('other_leg_uuid') or uuid
        with self._freeswitch_event_locks(uuid, chain_id):
            return self._process_cdr_locked(cdr_data)

    @contextmanager
    def _freeswitch_event_locks(self, uuid, chain_id=None):
        """Serialize sibling CDRs and same-leg audio uploads (ADR-137).

        Webhooks run in their own request transaction. With REPEATABLE READ
        a waiting SELECT already has a stale snapshot when it acquires a
        lock. Session locks let us refresh that snapshot after acquisition
        and publish all changes before releasing the locks.
        """
        cr = self.env.cr
        # Separate lock namespaces and fixed acquisition order prevent an
        # upload or another bridge from creating a dependency cycle.
        keys = [(1, chain_id)] if chain_id else []
        keys.append((2, uuid))
        acquired = []
        try:
            for key in keys:
                cr.execute("SELECT pg_advisory_lock(%s, hashtext(%s))", key)
                acquired.append(key)
            cr.commit()
            self.env.invalidate_all()
            yield
            cr.commit()
        except BaseException:
            # SQL errors leave the transaction unusable, even for unlocks.
            cr.rollback()
            raise
        finally:
            for key in reversed(acquired):
                cr.execute("SELECT pg_advisory_unlock(%s, hashtext(%s))", key)

    @api.model
    def _cdr_technical_direction(self, cdr_data):
        """Resolve the Twilio-compatible technical_direction for a CDR.

        Prefer the business-logic direction the dialplan stamps on the
        channel (`odoo_call_direction`) over FreeSWITCH's per-leg native
        direction. originate-launched legs and the UA leg of an outgoing
        call are `inbound` from FreeSWITCH's own perspective and would
        otherwise be mislabelled as incoming (issue #43). Fall back to the
        native direction when the variable is absent (e.g. a raw originate
        that bypasses the dialplan).
        """
        odoo_direction = cdr_data.get('odoo_call_direction')
        if odoo_direction == 'outgoing':
            return 'outbound-api'
        if odoo_direction == 'inbound':
            return 'inbound'
        return (
            'outbound-api'
            if cdr_data.get('direction') == 'outbound'
            else 'inbound'
        )

    def register_call(self, channel, params):
        # CDRs only arrive after hangup. A child joining an ended parent would
        # post the call again: the parent has registered it already.
        if channel.freeswitch_leg and channel.parent_channel:
            return None
        return super().register_call(channel, params)

    @api.model
    def _cdr_started_at(self, cdr_data):
        """Start of the call. The CDR itself only arrives after hangup."""
        if not cdr_data.get('start_epoch'):
            return None
        started = datetime.fromtimestamp(
            cdr_data['start_epoch'], timezone.utc).replace(tzinfo=None)
        # The clock of the FreeSWITCH host can be ahead.
        return min(started, fields.Datetime.now())

    @api.model
    def _adopt_leg_parties(self, channel, leg):
        """Give the call what an earlier leg knows about its parties."""
        call = channel.call
        call.called_users |= leg.called_user
        call.called_pbx_users |= leg.called_pbx_user
        if not call.partner:
            call.partner = leg.partner
        if leg.called_pbx_user and channel.caller_pbx_user:
            call.direction = 'internal'

    @api.model
    def _process_cdr_locked(self, cdr_data):
        """Inner CDR processing, called while holding the chain lock."""
        # mod_xml_cdr sends the CDR again when the reply is late or lost. The
        # marker is committed with the results, so nothing is left to do, and
        # a second pass would post the call and notify users again.
        processed = self.env['connect.channel'].search([
            ('sid', '=', cdr_data['uuid']), ('freeswitch_leg', '=', True)], limit=1)
        if processed:
            return processed.call.id
        duration = int(cdr_data.get('duration', 0))
        # Once answered, a timeout or transport cause only says how the
        # conversation ended.
        status = 'completed' if duration > 0 else HANGUP_CAUSE_MAP.get(
            cdr_data.get('hangup_cause', ''), 'failed')

        # Map the call direction to a Twilio-compatible technical_direction,
        # preferring the dialplan-stamped odoo_call_direction (issue #43).
        technical_direction = self._cdr_technical_direction(cdr_data)

        generic_params = {
            'sid': cdr_data['uuid'],
            'caller': cdr_data.get('caller', ''),
            'called': cdr_data.get('called', ''),
            'technical_direction': technical_direction,
            'status': status,
            'duration': duration,
            'call_type': 'phone',
            'parent_sid': cdr_data.get('other_leg_uuid'),
        }

        # Override called with DID number for inbound calls
        odoo_number_id = cdr_data.get('odoo_number_id')
        if odoo_number_id:
            number = self.env['connect.freeswitch.number'].browse(odoo_number_id).exists()
            if number:
                generic_params['called'] = number.phone_number

        # Pass direct user IDs from FreeSWITCH channel variables
        for key in ('caller_pbx_user_id', 'called_pbx_user_id'):
            # A user deleted during the call must not lose the whole CDR.
            user = self.env['connect.user'].browse(
                int(cdr_data.get(key) or 0)).exists()
            if user:
                generic_params[key] = user.id

        channel = self.env['connect.channel'].process_channel_event(
            generic_params)
        if channel:
            channel.freeswitch_leg = True
            # Reverse orphan check: legs that arrived before this one and name
            # it as parent. Linking them first defers the call registration
            # until they have joined this call.
            orphan_channels = self.env['connect.channel'].search([
                ('parent_sid', '=', cdr_data['uuid']),
                ('parent_channel', '=', False),
                ('id', '!=', channel.id),
            ])
            orphan_channels.write({'parent_channel': channel.id})
        dialed = channel.parent_channel.call.called
        call = self.process_call_event(
            channel, started_at=self._cdr_started_at(cdr_data))

        if channel:
            for orphan in orphan_channels:
                if orphan.call and channel.call and orphan.call != channel.call:
                    old_call = orphan.call
                    orphan.call = channel.call
                    self._adopt_leg_parties(channel, orphan)
                    self.env['connect.recording'].search([
                        ('channel', '=', orphan.id), ('call', '=', old_call.id),
                    ]).write({'call': channel.call.id})
                    if old_call.voicemail_url and not channel.call.voicemail_url:
                        channel.call.write({
                            'voicemail_url': old_call.voicemail_url,
                            'voicemail_duration': old_call.voicemail_duration,
                        })
                    # Use a fresh DB count instead of `old_call.channels`
                    # because the One2many cache is not invalidated by
                    # the inverse-side write above and still reports the
                    # moved channel as belonging to old_call.
                    remaining = self.env['connect.channel'].sudo().search_count(
                        [('call', '=', old_call.id)])
                    if not remaining:
                        old_call.unlink()
                debug(self, 'Linked orphan channel %s to parent %s' % (
                    orphan.id, channel.id))
            if orphan_channels:
                # The answered leg is known only now. Recompute and register.
                call = self.process_call_event(channel)
            if dialed:
                # The core takes the number from the second leg, which here may
                # be a SIP login or a rewritten trunk number.
                channel.call.called = dialed

            # Link any recording that arrived before the CDR created the channel
            orphan_recordings = self.env['connect.recording'].search([
                ('call_sid', '=', cdr_data['uuid']),
                ('channel', '=', False),
            ])
            if orphan_recordings:
                orphan_recordings.write({
                    'channel': channel.id,
                    'call': channel.call.id if channel.call else False,
                    'partner': channel.partner.id if channel.partner else False,
                    'caller_number': channel.caller_number,
                    'called_number': channel.called_number,
                })
                # The upload stores the length of the audio when it can read it.
                orphan_recordings.filtered(lambda rec: not rec.duration).write({
                    'duration': channel.duration})
                voicemail_recordings = orphan_recordings.filtered(
                    lambda rec: rec.source == 'freeswitch_voicemail'
                    and rec.recording_attachment
                    and rec.call)
                if voicemail_recordings:
                    recording = max(voicemail_recordings, key=lambda rec: rec.id)
                    recording.call.write({
                        'voicemail_url': recording.get_attachment_media_url(),
                        'voicemail_duration': recording.duration or 0,
                    })
                logger.info('Linked %d orphan recording(s) to channel %s',
                    len(orphan_recordings), cdr_data['uuid'])

        return call
