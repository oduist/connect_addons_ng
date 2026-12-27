"""Attended transfer of two independently identified TeXML legs."""
from datetime import timedelta
import logging
import re
import secrets
from urllib.parse import quote
from uuid import uuid4

from odoo.addons.connect.compat import has_access
from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError

from .utils import callback_url, has_errors
from odoo.addons.connect.models.call import CALL_END_STATUSES
from .queue_agent import SIGNED_DOMAIN
from .texml_response import Dial, VoiceResponse

_logger = logging.getLogger(__name__)
ADMIN = 'connect.group_admin'
CODE = re.compile(r'\*97\*([0-9]{15})')
IDLE = ('failed', 'ended', 'canceled')


def complete_participants(result):
    """A partial roster cannot prove that a participant is alone."""
    if (not has_errors(result) and not result.get('next_page_uri')
            and not result.get('previous_page_uri') and isinstance(result.get('participants'), list)):
        return result['participants']
    return None


class ConsultUser(models.Model):
    _inherit = 'connect.user'

    @api.model
    def telnyx_transfer_contacts(self, query):
        if not (self.env.user.has_group('connect.group_user') or self.env.user.has_group(ADMIN)):
            return []
        employee = self.sudo().search([('user', '=', self.env.uid)], limit=1)
        query = (query or '').strip()
        if (not employee.telnyx_external_transfer or len(query) < 2
                or not has_access(self.env['res.partner'], 'read')):
            return []
        # Stored numbers have no spaces or punctuation.
        digits = re.sub(r'[\s().-]', '', query) or query
        contacts = self.env['res.partner'].search([
            ('phone_sanitized', '!=', False), '|',
            ('name', 'ilike', query), ('phone_sanitized', 'ilike', digits)], limit=6)
        return contacts.read(['name', 'phone_sanitized'])

    telnyx_external_transfer = fields.Boolean(
        string='Allow external transfers', groups=ADMIN,
        help='Allow blind and attended transfers to international numbers. Carrier charges apply.')
    telnyx_host_conference = fields.Boolean(
        'Host conferences', groups=ADMIN, copy=False,
        help='Let this employee move their own incoming call to a moderated conference. '
             'External invitations also require external transfer permission. Telnyx charges may apply.')


class ConsultCall(models.Model):
    _inherit = 'connect.call'

    telnyx_consultation_id = fields.Many2one('connect.call', string='Last consultation', groups=ADMIN,
                                             readonly=True, copy=False, ondelete='set null')
    telnyx_consult_source = fields.Many2one(
        'connect.call', string='Original call', groups=ADMIN, readonly=True,
        copy=False, ondelete='set null', index=True)
    telnyx_consultation_ids = fields.One2many(
        'connect.call', 'telnyx_consult_source', string='Consultation attempts',
        groups=ADMIN, readonly=True, copy=False)


class ConsultChannel(models.Model):
    _inherit = 'connect.channel'

    telnyx_consult_code = fields.Char(groups=ADMIN, readonly=True, copy=False, index=True)
    telnyx_consult_number = fields.Char(groups=ADMIN, readonly=True, copy=False)
    telnyx_consult_deadline = fields.Datetime(groups=ADMIN, readonly=True, copy=False)
    telnyx_consult_parent = fields.Many2one('connect.channel', groups=ADMIN, readonly=True, copy=False)
    telnyx_consult_peer = fields.Many2one('connect.channel', groups=ADMIN, readonly=True, copy=False)
    telnyx_consult_room = fields.Char(groups=ADMIN, readonly=True, copy=False)
    telnyx_conference_sid = fields.Char(groups=ADMIN, readonly=True, copy=False)
    telnyx_hosted = fields.Boolean(groups=ADMIN, readonly=True, copy=False)
    telnyx_guests = fields.Json(groups='base.group_no_one', readonly=True, copy=False)
    telnyx_consult_checks = fields.Integer(groups=ADMIN, readonly=True, copy=False)
    telnyx_consult_stage = fields.Selection([
        ('dialing', 'Dialing'), ('waiting', 'Waiting for recipient'),
        ('joining', 'Connecting caller'), ('connected', 'Connected'),
        ('ended', 'Ended'), ('failed', 'Failed'), ('canceled', 'Canceled'),
        ('uncertain', 'Awaiting confirmation'),
    ], groups=ADMIN, readonly=True, copy=False, index=True)

    def _active_operator(self):
        self.ensure_one()
        parent = self.parent_channel
        return (parent and self.call and parent.call == self.call and self.status == 'in-progress'
                and parent.status == 'in-progress' and self.call.direction == 'incoming')

    @api.model
    def _telnyx_operator_leg(self, payload, active=True):
        if not (self.env.user.has_group('connect.group_user') or self.env.user.has_group(ADMIN)):
            raise AccessError('Only Connect users can transfer calls.')
        source = self._softphone_recording_channel(payload)
        employee = source.called_pbx_user
        if (not employee or employee.user != self.env.user or not employee.active
                or not employee.telnyx_client_enabled or not employee.telnyx_client_username
                or (source.called or '').removeprefix('sip:').partition('@')[0]
                != employee.telnyx_client_username):
            raise AccessError('Transfer is available only on your own web phone.')
        if active and (not source._active_operator() or source.telnyx_forward_status):
            raise UserError('Select an active incoming call that has not already been transferred.')
        return source

    def _transfer_employee(self, number):
        self.ensure_one()
        ext = self.env['connect.telnyx.exten'].search([
            ('number', '=', number), ('model', '=', 'connect.user')], limit=1)
        target = ext and ext._stored_dst()
        if (not target or target == self.called_pbx_user or not target.active
                or not target.user.active or target.user.share):
            return self.env['connect.user']
        return target._telnyx_eligible_for_call(self.call)

    def _external_transfer_cid(self, number):
        self.ensure_one()
        operator = self.called_pbx_user
        if not (operator.telnyx_external_transfer and re.fullmatch(r'\+[1-9][0-9]{6,14}', number)):
            return False
        # A local DID could dial straight back into the original route.
        if self.env['connect.telnyx.number']._is_local_destination(number):
            return False
        cid = operator.telnyx_outgoing_callerid or self.env['connect.telnyx.outgoing_callerid'].search(
            [('is_default', '=', True)], limit=1)
        return cid.number if cid and cid.number != number else False

    def _external_transfer_dial(self, number, consulting=False):
        cid = self._external_transfer_cid(number)
        if not cid:
            raise UserError('External transfer requires permission, an international number and a caller ID.')
        settings = self.env['connect.settings']
        base = settings.get_param('api_url')
        action = 'telnyx/webhook/callaction' if consulting else f'telnyx/webhook/transfer/{self.id}'
        attrs = settings._telnyx_dial_recording(
            self.called_pbx_user.record_calls, parent=self.parent_channel)
        response = VoiceResponse()
        dial = Dial(callerId=cid, action=callback_url(base, action), timeout=30,
                    timeLimit=settings.get_param('call_duration_limit'), **attrs)
        dial.number(number, statusCallbackEvent='initiated answered completed',
                    statusCallback=callback_url(base, 'telnyx/webhook/callstatus'))
        response.append(dial)
        return response

    def _consult_lock(self):
        self.ensure_one()
        self.flush_recordset()
        self.env.cr.execute('SELECT id FROM connect_channel WHERE id=%s FOR UPDATE', [self.id])
        self.invalidate_recordset()

    @api.model
    def telnyx_prepare_consultation(self, payload):
        """Return False for a normal second call that cannot be transferred."""
        source = self._telnyx_operator_leg(payload, active=False)
        if not source._active_operator() or source.telnyx_forward_status:
            return False
        number = str(payload.get('number') or '').strip()
        if not self.env['connect.settings'].sudo().get_param('telnyx_verify_requests'):
            return False
        target = source._transfer_employee(number)
        if target:
            if target.user.company_id not in self.env.companies:
                raise AccessError('Select an employee in an active company.')
        elif not source._external_transfer_cid(number):
            return False
        return source._reserve_consultation(number)

    def _may_host(self):
        actor = self.called_pbx_user
        settings = self.env['connect.settings'].sudo()
        return bool(actor and actor.active and actor.telnyx_host_conference and actor.user.active
                    and not actor.telnyx_practice and actor.telnyx_client_enabled
                    and actor.user == self.called_user and actor.telnyx_client_username
                    and self.telnyx_capture_verified and self.call.telnyx_logged
                    and self.call._telnyx_route_company() in actor.user.company_ids
                    and settings.get_param('telnyx_verify_requests')
                    and settings.get_param('telnyx_account_sid')
                    and settings._telnyx_binding_state() == 'ready')

    @api.model
    def telnyx_prepare_conference(self, channel_sid):
        if not isinstance(channel_sid, str) or not 1 <= len(channel_sid) <= 512:
            raise AccessError('Select your current browser call.')
        source = self._telnyx_browser_leg({'channel_sid': channel_sid})
        if (not source or not source._active_operator() or not source._may_host()
                or source.call._telnyx_route_company() not in self.env.companies):
            raise AccessError('Hosting requires an authorized incoming line in an active company.')
        return source._reserve_consultation(False, hosted=True)

    def _reserve_consultation(self, number, hosted=False):
        source = self
        source._consult_lock()
        self.env['connect.telnyx.supervision']._check_transfer(source)
        if not source._active_operator() or source.telnyx_forward_status:
            return False
        if source.telnyx_consult_stage == 'dialing' and source.telnyx_consult_parent.status == 'in-progress':
            raise UserError('Finish the existing consultation first.')
        for _ in range(5):
            code = '*97*%015d' % secrets.randbelow(10**15)
            if (not source.search_count([('telnyx_consult_code', '=', code)], limit=1)
                    and not source.env['connect.telnyx.exten'].search_count([('number', '=', code)], limit=1)):
                break
        else:
            raise UserError('Could not allocate a consultation code.')
        source.write({'telnyx_consult_code': code, 'telnyx_consult_number': number,
                      'telnyx_consult_deadline': fields.Datetime.now() + timedelta(seconds=45),
                      'telnyx_consult_stage': 'dialing', 'telnyx_consult_parent': False,
                      'telnyx_consult_peer': False, 'telnyx_consult_room': False,
                      'telnyx_conference_sid': False, 'telnyx_consult_checks': 0,
                      'telnyx_hosted': hosted, 'telnyx_guests': False})
        return code

    @api.model
    def _dial_consultation(self, code, subdomain, request):
        hangup = VoiceResponse()
        hangup.hangup()
        if (self.env.context.get('telnyx_signed_domain') is not SIGNED_DOMAIN
                or self.env.uid != self.env.ref('connect.user_connect_webhook').id
                or not CODE.fullmatch(code) or request.get('Direction') != 'inbound'
                or not request.get('CallSid') or request.get('ParentCallSid')):
            return hangup.to_xml()
        source = self.sudo().search([('telnyx_consult_code', '=', code)], limit=1)
        if not source:
            return hangup.to_xml()
        source._consult_lock()
        actor = source.called_pbx_user
        caller = actor._telnyx_caller(request).removeprefix('sip:').partition('@')[0]
        if (not source._active_operator() or source.telnyx_consult_parent
                or source.telnyx_consult_stage != 'dialing' or source.telnyx_forward_status
                or source.telnyx_consult_deadline < fields.Datetime.now()
                or not actor.active or not actor.user.active or not actor.telnyx_client_enabled
                or caller != actor.telnyx_client_username or actor.telnyx_domain.subdomain != subdomain):
            return hangup.to_xml()
        number = source.telnyx_consult_number
        target = source._transfer_employee(number)
        if source.telnyx_hosted:
            if not source._may_host() or request.get('CallStatus') in CALL_END_STATUSES:
                return hangup.to_xml()
            number = 'Conference'
        elif target and target.user.company_id in actor.user.company_ids:
            response = source._telnyx_transfer_dial(target, consulting=True)
        elif source._external_transfer_cid(number):
            response = source._external_transfer_dial(number, consulting=True)
        else:
            return hangup.to_xml()
        # Preserve the selected extension in the history, not the routing code.
        # The consultation has a different root SID, but Dial and Conference
        # use the original caller's recording policy.
        self.env['connect.call']._on_telnyx_call_status(
            dict(request, Called=number, To=number), capture_parent=source.parent_channel)
        parent = self.sudo().search([('sid', '=', request['CallSid'])], limit=1)
        if (not parent or not parent.call or parent.caller_pbx_user != actor
                or parent.status in CALL_END_STATUSES or parent.parent_channel
                or parent.call == source.call or parent.call.telnyx_consult_source):
            return hangup.to_xml()
        if not parent.called:
            # The code was hidden from an earlier status event, which left the call without a destination.
            parent.write({'called': number, 'to': number})
        if not parent.call.called:
            parent.call.called = parent.called_number
        source.telnyx_consult_parent = parent
        source.call.telnyx_consultation_id = parent.call
        parent.call.write({'telnyx_consult_source': source.call.id,
                           'routing_company_id': source.call.company_id.id})
        if source.telnyx_hosted:
            source.write({'telnyx_consult_room': 'connect-' + uuid4().hex,
                          'telnyx_consult_stage': 'waiting', 'telnyx_consult_peer': parent.id,
                          'telnyx_consult_deadline': fields.Datetime.now() + timedelta(seconds=25),
                          'telnyx_forward_status': 'requested'})
            return source._conference_texml(recipient=True).to_xml()
        if not response:
            parent.call.telnyx_route_reason = 'busy' if target._telnyx_dnd_active() else 'unreachable'
            source.telnyx_consult_stage = 'failed'
            return hangup.to_xml()
        return response.to_xml()

    def _consultation_finished(self):
        """Only the current attempt may clear an unconfirmed consultation."""
        self.ensure_one()
        origin = self.call.telnyx_consult_source
        if not origin or self.parent_channel:
            return
        for source in origin.channels.filtered(lambda ch: ch.telnyx_consult_parent == self):
            source._consult_lock()
            if source.telnyx_consult_parent == self and source.telnyx_consult_stage == 'dialing':
                source.telnyx_consult_stage = 'canceled'

    def _live_consult_peer(self):
        self.ensure_one()
        parent = self.telnyx_consult_parent
        if (not parent or parent.status != 'in-progress' or parent.caller_pbx_user != self.called_pbx_user
                or parent.call != self.call.telnyx_consultation_id):
            return self.browse()
        target = self._transfer_employee(self.telnyx_consult_number)
        peers = parent.call.channels.filtered(
            lambda ch: ch.parent_channel == parent and ch.status == 'in-progress')
        if len(peers) != 1:
            return self.browse()
        if target and peers.called_pbx_user == target and target.user.company_id in self.called_pbx_user.user.company_ids:
            return peers
        if (not peers.called_pbx_user and self._external_transfer_cid(self.telnyx_consult_number)
                and self.telnyx_consult_number in (peers.called, peers.to)):
            return peers
        return self.browse()

    @api.model
    def _owned_consultation(self, payload, active):
        source = self._telnyx_operator_leg(payload, active=active)
        if not payload.get('code') or source.telnyx_consult_code != payload['code']:
            raise AccessError('Select your current consultation.')
        return source

    @api.model
    def telnyx_consultation_status(self, payload):
        source = self._owned_consultation(payload, active=False)
        stage = source.telnyx_consult_stage
        if stage == 'dialing' and source._active_operator() and source._live_consult_peer():
            return 'ready'
        if stage in ('waiting', 'joining') and source.telnyx_consult_deadline < fields.Datetime.now():
            source._expire_transfer()
        return source.telnyx_consult_stage

    def _replace_leg(self, leg, response):
        settings = self.env['connect.settings'].sudo()
        account = settings._ensure_telnyx_account_sid()
        if not account or not leg.sid:
            raise UserError('Configure the Telnyx account first.')
        response = leg._stop_captions(response)
        result = settings._telnyx_api_request(
            'POST', f'texml/Accounts/{quote(account, safe="")}/Calls/{quote(leg.sid, safe="")}',
            payload={'Texml': str(response)}, timeout=6)
        if has_errors(result):
            raise UserError('Check the call before attempting another transfer.')

    def _conference_texml(self, recipient):
        self.ensure_one()
        settings = self.env['connect.settings']
        base = settings.get_param('api_url')
        response = VoiceResponse()
        dial = Dial(timeLimit=settings.get_param('call_duration_limit'))
        attrs = settings._telnyx_dial_recording(
            self.called_pbx_user.record_calls or self.telnyx_consult_peer.called_pbx_user.record_calls,
            'record-from-start', parent=self.parent_channel)
        if self.telnyx_hosted:
            attrs['participantLabel'] = 'host' if recipient else 'caller'
        dial.conference(self.telnyx_consult_room, startConferenceOnEnter=self.telnyx_hosted or not recipient,
                        endConferenceOnExit=True, beep=self.telnyx_hosted, maxParticipants=6 if self.telnyx_hosted else 2,
                        statusCallback=callback_url(base, f'telnyx/webhook/consultation/{self.id}'),
                        statusCallbackMethod='POST', statusCallbackEvent='start end join leave', **attrs)
        response.append(dial)
        response.hangup()
        return response

    @api.model
    def telnyx_complete_consultation(self, payload):
        source = self._owned_consultation(payload, active=True)
        source._consult_lock()
        if source.telnyx_hosted:
            raise UserError('A hosted conference cannot be transferred.')
        peer = source._live_consult_peer()
        if (not peer or source.telnyx_consult_stage != 'dialing' or source.telnyx_forward_status
                or not source._active_operator()
                or not source.env['connect.settings'].get_param('telnyx_verify_requests')):
            raise UserError('Wait for the selected recipient to answer.')
        source.write({'telnyx_consult_room': 'connect-' + uuid4().hex,
                      'telnyx_consult_stage': 'waiting', 'telnyx_consult_peer': peer.id,
                      'telnyx_consult_deadline': fields.Datetime.now() + timedelta(seconds=16),
                      'telnyx_forward_to': source.telnyx_consult_number,
                      'telnyx_forward_status': 'requested'})
        source.flush_recordset()
        try:
            source._replace_leg(peer, source._conference_texml(recipient=True))
        except UserError:
            _logger.warning('Consultation update not confirmed for channel %s', source.id)
            # A timeout can follow a successful update. Await the signed event.
        return True

    def _expire_transfer(self):
        self._consult_lock()
        if (self.telnyx_consult_stage not in ('waiting', 'joining')
                or self.telnyx_consult_deadline >= fields.Datetime.now()):
            return
        if self.telnyx_consult_stage == 'joining':
            return self._check_conference()
        self._cancel_conference()

    def _check_conference(self):
        """A missing join event does not prove that the caller is still held."""
        sid = self.telnyx_conference_sid
        settings = self.env['connect.settings'].sudo()
        parties = []
        if sid:
            try:
                account = settings._ensure_telnyx_account_sid()
                path = (f'texml/Accounts/{quote(account, safe="")}/Conferences/'
                        f'{quote(sid, safe="")}/Participants')
                result = settings._telnyx_api_request('GET', path, timeout=4)
                members = complete_participants(result)
                if members and all(self._conference_member(item) for item in members):
                    parties = members
            except UserError:
                _logger.warning('Unable to verify conference for channel %s', self.id)
        live = {item['call_sid'] for item in parties if item.get('status') == 'connected'}
        if len(parties) == 2 and live == {self.parent_channel.sid, self.telnyx_consult_peer.sid}:
            self.write({'telnyx_consult_stage': 'connected', 'telnyx_forward_status': 'answered'})
        elif (len(parties) == 1 and live == {self.telnyx_consult_peer.sid}
              and self._active_operator()):
            self._cancel_conference(lone_peer=True)
        elif self.telnyx_consult_checks < 2:
            self.write({'telnyx_consult_checks': self.telnyx_consult_checks + 1,
                        'telnyx_consult_deadline': fields.Datetime.now() + timedelta(seconds=30)})
        else:
            self.telnyx_consult_stage = 'uncertain'
            _logger.warning('No confirmation of conference participants for channel %s', self.id)

    def _cancel_conference(self, lone_peer=False):
        if (self.telnyx_consult_stage == 'waiting' or lone_peer) and self.telnyx_consult_peer:
            hangup = VoiceResponse()
            hangup.hangup()
            try:
                self._replace_leg(self.telnyx_consult_peer, hangup)
            except UserError:
                _logger.warning('Could not end waiting consultation peer of channel %s', self.id)
        self._fail_consultation()

    def _fail_consultation(self):
        # A fresh attempt is safe only while the original bridge is intact.
        retry = self._active_operator() and self.telnyx_consult_stage == 'waiting'
        self.write({'telnyx_consult_stage': 'failed',
                    'telnyx_forward_status': False if retry else 'ended',
                    'telnyx_forward_to': False if retry else self.telnyx_forward_to})

    @api.model
    def _consultation_event(self, source_id, params):
        if (self.env.context.get('telnyx_signed_domain') is not SIGNED_DOMAIN
                or self.env.uid != self.env.ref('connect.user_connect_webhook').id):
            return
        source = self.sudo().browse(source_id).exists()
        if not source:
            return
        source._consult_lock()
        room = source.telnyx_consult_room
        if not room or params.get('FriendlyName') != room:
            return
        event = params.get('StatusCallbackEvent')
        sid = params.get('CallSid')
        stage = source.telnyx_consult_stage
        peer = source.telnyx_consult_peer
        parent = source.parent_channel
        conference = params.get('ConferenceSid')
        if (not parent or not peer or stage in IDLE
                or (source.telnyx_conference_sid and conference and conference != source.telnyx_conference_sid)):
            return
        if source.telnyx_hosted and (
                not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', conference or '')
                or params.get('AccountSid') not in (
                    None, source.env['connect.settings'].get_param('telnyx_account_sid'))):
            return
        if event == 'participant-join' and stage == 'waiting' and sid == peer.sid:
            if (source.telnyx_consult_deadline < fields.Datetime.now()
                    or (source.telnyx_hosted and (not source._may_host() or peer.status in CALL_END_STATUSES))
                    or parent.status != 'in-progress' or source.status != 'in-progress'):
                source._cancel_conference()
                return
            source.write({'telnyx_consult_stage': 'joining', 'telnyx_conference_sid': conference or False})
            source.flush_recordset()
            try:
                source._replace_leg(parent, source._conference_texml(recipient=False))
            except UserError:
                _logger.warning('Caller update not confirmed for channel %s', source.id)
        elif event == 'participant-join' and stage in ('joining', 'uncertain') and sid == parent.sid:
            source.write({'telnyx_consult_stage': 'connected', 'telnyx_forward_status': 'answered'})
        elif event == 'conference-end' or (
                event == 'participant-leave' and sid in (parent.sid, peer.sid)):
            if stage == 'connected':
                source.telnyx_consult_stage = 'ended'
            else:
                source._fail_consultation()

    @api.model
    def _expire_telnyx_consultations(self):
        stale = self.sudo().search([
            ('telnyx_consult_stage', 'in', ('waiting', 'joining')),
            ('telnyx_consult_deadline', '<', fields.Datetime.now())], limit=20)
        for channel in stale:
            channel._expire_transfer()
        self.env['connect.call']._expire_telnyx_keypad()
