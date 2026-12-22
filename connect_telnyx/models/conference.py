"""Owner-scoped controls for a hosted TeXML conference (ADR-070)."""
import re
import secrets
from urllib.parse import quote

from odoo import api, models, tools
from odoo.exceptions import AccessError, UserError


LEG = re.compile(r'[a-zA-Z0-9_:=+-]{1,512}')
GUESTS = 4


class HostedConference(models.Model):
    _inherit = 'connect.channel'

    @api.model
    def _hosted_line(self, payload, *, recover=False):
        if (not isinstance(payload, dict) or set(payload) != {'channel_sid', 'code'}
                or not isinstance(payload['channel_sid'], str) or not isinstance(payload['code'], str)):
            raise AccessError('Select the conference on your phone.')
        source = self._owned_consultation(payload, active=False)
        source._consult_lock()
        stages = ('connected', 'joining', 'uncertain') if recover else ('connected',)
        host = source.telnyx_consult_peer
        if (not source.telnyx_hosted or source.telnyx_consult_code != payload['code']
                or not source._may_host() or source.call._telnyx_route_company() not in self.env.companies
                or source.telnyx_consult_stage not in stages or not source.telnyx_conference_sid
                or not host or host != source.telnyx_consult_parent or host.status != 'in-progress'
                or host.caller_pbx_user != source.called_pbx_user
                or host.call.telnyx_consult_source != source.call
                or source.parent_channel.status != 'in-progress'
                or source.parent_channel.call != source.call):
            raise AccessError('Controls require your current connected conference.')
        return source

    def _participant_path(self):
        account = self.env['connect.settings'].get_param('telnyx_account_sid')
        return 'texml/Accounts/{}/Conferences/{}/Participants'.format(
            quote(account, safe=''), quote(self.telnyx_conference_sid, safe=''))

    def _conference_member(self, member):
        return bool(isinstance(member, dict) and member.get('conference_sid') == self.telnyx_conference_sid
                    and member.get('account_sid') == self.env['connect.settings'].get_param('telnyx_account_sid')
                    and isinstance(member.get('call_sid'), str) and LEG.fullmatch(member['call_sid'])
                    and member.get('status') in ('connected', 'connecting', 'completed'))

    def _conference_roster(self):
        settings = self.env['connect.settings']
        try:
            result = settings._telnyx_api_request('GET', self._participant_path(), timeout=5)
        except UserError:
            raise UserError('Could not verify the conference. Refresh participants.') from None
        members = result.get('participants') if isinstance(result, dict) else None
        if not isinstance(members, list) or result.get('next_page_uri') or len(members) > GUESTS + 2:
            raise UserError('The conference participant list is incomplete.')
        parties = {}
        for member in members:
            if (not self._conference_member(member) or member['call_sid'] in parties
                    or type(member.get('muted')) is not bool):
                raise UserError('Cannot verify a conference participant.')
            parties[member['call_sid']] = member
        required = {self.parent_channel.sid, self.telnyx_consult_peer.sid}
        if len(required) != 2 or any(parties.get(sid, {}).get('status') != 'connected' for sid in required):
            raise UserError('Both host and caller must be connected.')
        return parties

    def _party_keys(self):
        keys = {'host': self.telnyx_consult_peer.sid, 'caller': self.parent_channel.sid}
        for guest in self.telnyx_guests or []:
            if guest.get('sid'):
                keys[guest['key']] = guest['sid']
        return keys

    def _recover_invitation(self, parties):
        # A timed-out POST can still ring the guest. The provider accepts
        # a participant label on GET, so no additional dial is needed.
        seats = self.telnyx_guests or []
        missing = [g for g in seats if not g.get('sid')]
        unknown = set(parties) - set(self._party_keys().values())
        if len(missing) != 1 or not unknown:
            return
        key = missing[0]['key']
        try:
            member = self.env['connect.settings']._telnyx_api_request(
                'GET', self._participant_path() + '/' + quote(key, safe=''), timeout=4, allow_missing=True)
        except UserError:
            return
        if self._conference_member(member) and member['call_sid'] in unknown:
            self.telnyx_guests = [dict(g, sid=member['call_sid']) if g['key'] == key else g for g in seats]

    @api.model
    def telnyx_conference_participants(self, payload):
        source = self._hosted_line(payload, recover=True)
        parties = source._conference_roster()
        if source.telnyx_consult_stage != 'connected':
            source.write({'telnyx_consult_stage': 'connected', 'telnyx_forward_status': 'answered'})
        source._recover_invitation(parties)
        keys = source._party_keys()
        rows = []
        guests = source.telnyx_guests or []
        for key, suffix in [('host', ''), ('caller', '')] + [(g['key'], g['suffix']) for g in guests]:
            member = parties.get(keys.get(key), {})
            status = member.get('status', 'absent' if key in keys else 'unconfirmed')
            rows.append({'key': key, 'suffix': suffix, 'status': status, 'muted': member.get('muted', False)})
        unknown = sum(1 for sid, party in parties.items()
                      if sid not in keys.values() and party['status'] != 'completed')
        return {'participants': rows, 'unidentified': unknown,
                'canInvite': bool(source.called_pbx_user.telnyx_external_transfer and not unknown
                                  and len(guests) < GUESTS and not any(not g.get('sid') for g in guests))}

    @api.model
    def telnyx_conference_mute(self, payload, key, muted):
        if not isinstance(key, str) or key == 'host' or type(muted) is not bool:
            raise AccessError('Select a caller or guest microphone.')
        source = self._hosted_line(payload)
        sid = source._party_keys().get(key)
        if not sid:
            raise AccessError('Unknown conference participant.')
        parties = source._conference_roster()
        if set(parties) - set(source._party_keys().values()):
            raise UserError('Refresh and verify the conference participants first.')
        member = parties.get(sid)
        if not member or member['status'] != 'connected':
            raise UserError('This participant is not connected.')
        if member['muted'] == muted:
            return True
        path = source._participant_path() + '/' + quote(sid, safe='')
        try:
            result = source.env['connect.settings']._telnyx_api_request(
                'POST', path, payload={'Muted': 'true' if muted else 'false'}, form=True, timeout=5)
        except UserError:
            return False
        return bool(source._conference_member(result) and result['call_sid'] == sid
                    and result['status'] == 'connected' and result.get('muted') is muted)

    @api.model
    def telnyx_conference_invite(self, payload, number):
        if not isinstance(number, str) or not re.fullmatch(r'\+[1-9][0-9]{6,14}', number):
            raise UserError('Enter an international phone number including + and the country code.')
        # Commit a seat before dialing. A retried RPC, a second tab or an
        # uncertain HTTP reply must not send another paid invitation.
        with self.env.registry.cursor() as cr:
            worker = api.Environment(cr, self.env.uid, self.env.context)['connect.channel']
            source = worker._hosted_line(payload)
            cid = source._external_transfer_cid(number)
            if (not cid or number in (source.parent_channel.caller, source.parent_channel.called)
                    or not re.fullmatch(r'\+[1-9][0-9]{6,14}', cid)):
                raise AccessError('An allowed external destination and an outgoing caller ID are required.')
            guests = source.telnyx_guests or []
            room = source.telnyx_conference_sid
            digest = tools.hmac(source.env, 'connect.telnyx.conference.invite', (room, number))
            if len(guests) >= GUESTS or any(g['digest'] == digest or not g.get('sid') for g in guests):
                raise UserError('Check the existing invitations before dialing another guest.')
            parties = source._conference_roster()
            if set(parties) - set(source._party_keys().values()):
                raise UserError('Refresh and verify the conference participants first.')
            source_id, path = source.id, source._participant_path()
            key = secrets.token_hex(12)
            source.telnyx_guests = guests + [{'key': key, 'digest': digest, 'suffix': number[-4:]}]
        data = {'From': cid, 'To': number, 'Label': key, 'Timeout': 25, 'Beep': 'true',
                'StartConferenceOnEnter': 'false', 'EndConferenceOnExit': 'false', 'EarlyMedia': 'false'}
        try:
            result = self.env['connect.settings'].sudo()._telnyx_api_request(
                'POST', path, payload=data, form=True, timeout=7, idempotency_key=key)
        except UserError:
            return False
        with self.env.registry.cursor() as cr:
            source = api.Environment(cr, self.env.uid, self.env.context)['connect.channel'].sudo().browse(source_id)
            source._consult_lock()
            seats = source.telnyx_guests or []
            if (source.telnyx_conference_sid != room or source.telnyx_consult_stage != 'connected'
                    or not source._conference_member(result) or not any(g['key'] == key for g in seats)
                    or result['call_sid'] in source._party_keys().values()):
                return False
            source.telnyx_guests = [dict(g, sid=result['call_sid']) if g['key'] == key else g for g in seats]
        return True
