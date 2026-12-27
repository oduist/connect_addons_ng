# -*- coding: utf-8 -*-
from contextlib import contextmanager
import logging

from psycopg2.errors import UniqueViolation
from markupsafe import escape

from odoo import fields, models, api, release
from odoo.exceptions import UserError

if release.version_info[0] >= 19:
    from odoo.exceptions import ConcurrencyError
    from odoo.models import Constraint

from odoo.addons.connect.models.settings import debug
from odoo.addons.connect.models.call import CALL_END_STATUSES

from .texml_response import VoiceResponse
from .utils import dial_outcome, format_telnyx_debug_payload

logger = logging.getLogger(__name__)


class Channel(models.Model):
    _inherit = 'connect.channel'

    # Only the Telnyx adapter reserves a SID. Other providers and historical
    # ledger entries may legitimately share identifiers.
    telnyx_api_sid = fields.Char(copy=False, readonly=True, groups='connect.group_admin')
    if release.version_info[0] >= 19:
        _telnyx_api_unique = Constraint('UNIQUE(telnyx_api_sid)', 'Telnyx call already received.')
    else:
        _sql_constraints = [('telnyx_api_unique', 'UNIQUE(telnyx_api_sid)', 'Telnyx call already received.')]

    @contextmanager
    def _telnyx_api_creation(self):
        # The other transaction can commit after this snapshot was taken.
        # Retry with a fresh snapshot to join its channel.
        try:
            with self.env.cr.savepoint():
                yield
        except UniqueViolation as exc:
            if exc.diag.constraint_name != 'connect_channel_telnyx_api_unique':
                raise
            if release.version_info[0] >= 19:
                raise ConcurrencyError('Concurrent Telnyx call status') from exc
            raise UserError('Check the Telnyx call in history before dialing again.') from exc

    def _telnyx_dialed_extension(self):
        self.ensure_one()
        digits = (self.called or '').removeprefix('sip:').partition('@')[0]
        return bool(self.caller_pbx_user and digits.isdigit()
                    and self.env['connect.user']._dial_extension(digits, strict=False))

    @api.model
    def _telnyx_bind_originate(self, target, values):
        sid = values['sid']
        leg = self.search([('sid', '=', sid)], limit=2)
        if not leg:
            with self._telnyx_api_creation():
                return self.create(dict(values, telnyx_api_sid=sid))
        if (len(leg) != 1 or leg.telnyx_api_sid != sid or leg.telnyx_origin_company_id
                or leg.parent_sid or leg.parent_channel or leg.technical_direction != 'outbound-api'
                or leg.caller != values['caller']
                or (leg.to or '').partition('?')[0].removeprefix('sip:') != target.partition('?')[0].removeprefix('sip:')
                or leg.call.routing_company_id or leg.caller_pbx_user):
            raise UserError('Conflicting Telnyx call ID. Check the call log before dialing again.')
        # The first callback describes the transport to the employee. Keep
        # its progress but restore the business destination and employee.
        pending = leg._telnyx_pending_callback()
        device, user = leg.called_pbx_user, leg.called_user
        leg.write(dict(values, called_pbx_user=False, called_user=False))
        if leg.call:
            partner = leg.partner
            if not partner and not leg._telnyx_dialed_extension():
                partner = self.env['connect.call']._telnyx_scoped_partner(leg.called, leg.telnyx_origin_company_id)
            leg.partner = partner
            if device and leg.call.answered_pbx_user == device:
                # A completed callback to our own phone is not a customer answer.
                leg.call.write({'answered_user': False, 'answered_pbx_user': False})
            leg.call.write({
                'caller_user': leg.caller_user.id, 'caller_pbx_user': leg.caller_pbx_user.id,
                'called_users': [fields.Command.unlink(user.id)] if user else [],
                'called_pbx_users': [fields.Command.unlink(device.id)] if device else [],
                'direction': 'outgoing', 'partner': partner.id, 'called': leg.called_number,
                'call_type': leg.call_type, 'routing_company_id': leg.telnyx_origin_company_id.id,
            })
            if pending:
                # Process a terminal first callback only after restoring the
                # document. Repeated carrier statuses are already suppressed.
                leg.call.process_call_event(leg)
            else:
                leg.call._assign_originate_origin()
        return leg

    telnyx_origin_company_id = fields.Many2one(
        'res.company', readonly=True, copy=False, groups='connect.group_admin', ondelete='restrict')
    telnyx_pending_company_id = fields.Many2one(
        'res.company', string='Unconfirmed inbound company', readonly=True, copy=False,
        groups='connect.group_admin', ondelete='set null')
    telnyx_forward_to = fields.Char(string='Transferred to', readonly=True, copy=False)
    telnyx_forward_status = fields.Selection([
        ('requested', 'Requested'), ('returned', 'Returned to operator'),
        ('answered', 'Answered'), ('ended', 'Ended'),
    ], string='Transfer Status', readonly=True, copy=False)

    def _telnyx_api_origin(self):
        return self.telnyx_api_sid and self.technical_direction == 'outbound-api' and not self.parent_sid

    def _telnyx_pending_callback(self):
        return bool(self._telnyx_api_origin() and not self.caller_pbx_user and '@' in (self.to or ''))

    def _ready_for_registration(self):
        return (super()._ready_for_registration() and not self.sudo().telnyx_pending_company_id
                and not self.sudo()._telnyx_pending_callback())

    @api.model
    def _softphone_forward_telnyx(self, payload):
        """Replace the caller's TeXML while the operator still owns the bridge."""
        channel = self._telnyx_operator_leg(payload)
        channel._consult_lock()
        self.env['connect.telnyx.supervision']._check_transfer(channel)
        parent = channel.parent_channel
        number = str(payload.get('number') or '').strip()
        target = channel._transfer_employee(number)
        if target and target.user.company_id in self.env.companies:
            response = channel._telnyx_transfer_dial(target)
        elif number.startswith('+'):
            response = channel._external_transfer_dial(number)
        else:
            raise UserError('Select another employee’s Telnyx extension in an active company.')
        if not response:
            raise UserError('The employee has no available phone. The original call is still connected.')
        channel.write({'telnyx_forward_to': number, 'telnyx_forward_status': 'requested'})
        try:
            channel._replace_leg(parent, response)
        except UserError as exc:
            raise UserError('Telnyx did not confirm the transfer. Check the call before retrying.') from exc
        return True

    def _telnyx_transfer_dial(self, employee, returning=False, consulting=False):
        self.ensure_one()
        if not employee._telnyx_eligible_for_call(self.call):
            return None
        parent = self.parent_channel
        adapter = self.env['connect.telnyx.callflow']
        extension = parent.caller_pbx_user.telnyx_exten.number or ''
        if returning:
            if not employee.active or not employee.user.active or not employee.telnyx_client_enabled or (
                    not employee.telnyx_client_username or employee._telnyx_dnd_active()):
                return None
            uris = [employee._telnyx_credential_uri(
                employee.telnyx_client_username, employee._telnyx_from_header(parent.caller, extension))]
            action = 'telnyx/webhook/callaction'
            timeout = employee.telnyx_client_ring_timeout
        else:
            company = self.call._telnyx_route_company()
            uris = adapter._get_ring_uris(employee, parent.caller, check_registration=True, company=company,
                                          extension=extension)
            action = 'telnyx/webhook/callaction' if consulting else f'telnyx/webhook/transfer/{self.id}'
            timeout = employee.telnyx_parallel_timeout
            if len(uris) == 1:
                sip = [employee._telnyx_credential_uri(name) for name in employee._telnyx_usernames('sip', company)]
                timeout = (employee.telnyx_sip_ring_timeout if uris[0] in sip
                           else employee.telnyx_client_ring_timeout)
        if not uris:
            return None
        api_url = self.env['connect.settings'].sudo().get_param('api_url')
        response = VoiceResponse()
        # The web phone keeps the customer's number for the time after the transfer.
        # The SIP leg of a consultation presents the operator who dials it.
        caller = self.called_pbx_user.telnyx_exten.number if consulting else parent.caller
        response.append(adapter._build_dial(
            api_url, caller or parent.caller, uris, action, timeout=timeout,
            extension=(caller or '') if consulting else extension, record_calls=employee.record_calls, parent=parent))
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

    def _confirm_telnyx_employee_transfer(self, *, late_answer=False):
        """A caller-first hangup can omit the final Dial action entirely."""
        self.ensure_one()
        parent = self.parent_channel
        if (not parent or parent.parent_channel or self.parent_sid != parent.sid
                or not self.call or self.call != parent.call or self.call.direction != 'incoming'
                or self.status not in ('in-progress', 'completed') or not self.called_pbx_user
                or not (self.telnyx_capture_verified or late_answer) or not parent.telnyx_capture_verified):
            return
        pending = self.call.channels.filtered(lambda leg: (
            leg.parent_channel == parent and leg.id < self.id and leg.telnyx_capture_verified
            and leg.telnyx_forward_status == 'requested' and leg.telnyx_forward_to
            and not leg.telnyx_hosted and leg.telnyx_consult_stage not in ('waiting', 'joining', 'uncertain')))
        if len(pending) != 1 or pending._transfer_employee(pending.telnyx_forward_to) != self.called_pbx_user:
            return
        pending._consult_lock()
        if pending.telnyx_forward_status == 'requested':
            pending.telnyx_forward_status = 'answered'

    def _telnyx_link_callback(self):
        """A child or recording can arrive before click-to-call reports its first status."""
        self.ensure_one()
        if (self.call or self.parent_channel or self.parent_sid or self.status
                or self.technical_direction != 'outbound-api' or not self.telnyx_capture_policy
                or not self.caller_pbx_user or not self.caller_user):
            return
        # Use only the origin saved by originate_call. A recording does not
        # establish a call status, an answer, or a conversation duration.
        calls, root = self.env['connect.call']._telnyx_company_event(self)
        calls.process_call_event(root)
        root.call.write({'telnyx_logged': True, 'telnyx_call_sid': root.sid})

    @api.model
    def _on_telnyx_call_status(self, params, *, byon=False, capture_parent=None):
        """Telnyx TeXML webhook adapter: map params and delegate to core."""
        debug(
            self,
            'On channel status: %s' % format_telnyx_debug_payload(params),
        )
        generic = self._map_telnyx_params(params)
        if byon and self.env['connect.call']._telnyx_signed_event():
            generic['call_type'] = 'whatsapp'
        current = self.sudo().search([('sid', '=', generic['sid'])], limit=1)
        status = generic['status']
        progress = {'queued': 0, 'initiated': 1, 'ringing': 2, 'in-progress': 3}
        before = current.status
        replay = bool(current and (
            (before in CALL_END_STATUSES and (
                status not in CALL_END_STATUSES or (status == before and generic['duration'] <= current.duration)
                or (before == 'completed' and status != 'completed')))
            or (status in progress and progress.get(before, -1) > progress[status])))
        if (not replay and status == before and status in CALL_END_STATUSES and current.call
                and all(leg.status in CALL_END_STATUSES for leg in current.call.channels)):
            # A longer final duration corrects the ledger without registering
            # the same outcome again. Only the root measures the whole call.
            current.duration = generic['duration']
            if not current.parent_channel and not current.parent_sid:
                current.call.duration = current.duration
            replay = True
        # Any first status can race its retry, including an incoming call
        # or a Dial child. Reserve the SID before core creates a call.
        if not current:
            with self._telnyx_api_creation():
                leg = self.with_context(default_telnyx_api_sid=generic['sid']).process_channel_event(generic)
                leg = leg.with_env(self.sudo().env)
        else:
            leg = current if replay else self.process_channel_event(generic)
        if (not replay and not leg.parent_sid and not leg.call and not leg.sudo().telnyx_origin_company_id
                and generic['caller_pbx_user_id'] and generic['technical_direction'] == 'inbound'):
            employee = leg.sudo().caller_pbx_user
            if employee and employee.id == generic['caller_pbx_user_id']:
                company = employee._telnyx_device_company(employee._telnyx_caller(params))
                if company:
                    leg.sudo().telnyx_origin_company_id = company
        leg.sudo()._telnyx_capture_leg(params, capture_parent=capture_parent)
        if status and status in (*CALL_END_STATUSES, *progress):
            event = {'status': status, 'seconds': generic['duration']}
            history = leg.sudo().telnyx_events or []
            if event not in history:
                leg.sudo().telnyx_events = (history + [event])[-24:]
        return leg.with_context(telnyx_replay=replay, telnyx_repeat_initiated=before == status == 'initiated')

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
        destination = params.get('To') or existing.to or called
        if (existing.technical_direction == 'outbound-api' and existing.called
                and '@' in (called or '') and '@' not in existing.called):
            # The callback leg targets the operator, not the business destination.
            called = existing.called
        if '*97*' in (called or '') or '*97*' in (destination or ''):
            called = existing.called if existing and '*97*' not in (existing.called or '') else False
            destination = called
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
            'to': destination,
            'technical_direction': (
                params.get('Direction') or existing.technical_direction),
            'status': params.get('CallStatus') or existing.status,
            'duration': int(
                params.get('CallDuration') or existing.duration or 0),
            'call_type': 'phone',
            'parent_sid': params.get('ParentCallSid') or existing.parent_sid,
        }

    def _telnyx_notification_caller(self):
        return self.caller

    @api.private
    def telnyx_connect_notify(
        self, title='Connect', sticky=False, warning=False
    ):
        """Notify user about incoming call."""
        # The message is rendered as trusted HTML (markup()) on the
        # client, and self.caller / self.partner.name are attacker-
        # controlled (inbound caller-id, partner name), so every dynamic
        # value is HTML-escaped before interpolation to prevent XSS.
        caller = escape(self._telnyx_notification_caller() or '')
        caller_avatar = '/web/static/img/placeholder.png'
        if self.partner:
            caller = """
                <p class="text-center"><strong>Partner:</strong>
                <a href='/web#id={}&model={}&view_type=form'>
                    {}
                </a>
                </p>
            """.format(self.partner.id, 'res.partner', escape(self.partner.name or self.partner.display_name or ''))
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
