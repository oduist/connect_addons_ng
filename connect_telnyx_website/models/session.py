"""Short-lived correlation between a website, a browser and one TeXML leg."""
from datetime import datetime, timedelta, timezone
import logging
import re
import secrets
from time import monotonic

from psycopg2.errors import UniqueViolation
from psycopg2.extensions import TransactionRollbackError

from odoo import api, fields, models, release, tools
from odoo.exceptions import UserError

from odoo.addons.connect.models.call import CALL_END_STATUSES
from odoo.addons.connect_telnyx.models.utils import callback_url, has_errors

_logger = logging.getLogger(__name__)
HANGUP = '<Response><Hangup/></Response>'
VISITOR = 'Website visitor'
CONVERSATION_EVENTS = ('conversation_created', 'conversation_ended', 'analyzed')
SID = re.compile(r'[A-Za-z0-9._+/:=-]{1,256}')
GUEST_ID = re.compile(r'[A-Za-z0-9_-]{1,128}')
SIP_USER = re.compile(r'[A-Za-z0-9_.-]{1,128}')


class GuestSession(models.Model):
    _name = 'connect.telnyx.website.session'
    _description = 'Telnyx website call session'
    _rec_name = 'website_id'

    website_id = fields.Many2one('website', required=True, index=True, ondelete='cascade')
    company_id = fields.Many2one('res.company', required=True, ondelete='cascade')
    number_id = fields.Many2one('connect.telnyx.number', required=True, ondelete='cascade')
    phone = fields.Char(required=True)
    browser = fields.Char(required=True, index=True)
    address = fields.Char(required=True, index=True)
    ticket = fields.Char(required=True, index=True, copy=False)
    credential_id = fields.Char(readonly=True, copy=False)
    cleanup_checked_at = fields.Datetime(copy=False, readonly=True)
    sip_username = fields.Char(copy=False)
    installation = fields.Char(copy=False, readonly=True)
    connection = fields.Char(copy=False)
    started = fields.Boolean(copy=False)
    sid = fields.Char(copy=False, index=True)
    routed = fields.Boolean(copy=False)
    call_id = fields.Many2one('connect.call', ondelete='set null', copy=False)

    if release.version_info[0] >= 19:
        _guest_sid_unique = models.Constraint('UNIQUE(sid)', 'Website call already assigned.')
    else:
        _sql_constraints = [('guest_sid_unique', 'UNIQUE(sid)', 'Website call already assigned.')]

    @api.autovacuum
    def _expire_guests(self):
        self.search([('credential_id', '=', False),
                     ('create_date', '<', fields.Datetime.now() - timedelta(days=1))]).unlink()

    @api.model
    def _remove_expired_credentials(self):
        """Only remove provider records created for this site's expired guests."""
        sessions = self.sudo()
        settings = sessions.env['connect.settings']
        connection = settings.get_param('telnyx_website_connection')
        if settings._telnyx_binding_state() != 'ready':
            return
        # Legacy sessions can only be attributed to the configured connection.
        due = ['|', ('installation', '=', settings._telnyx_installation_key()),
               '&', ('installation', '=', False), ('connection', '=', connection or False),
               ('connection', '!=', False), ('credential_id', '!=', False),
               ('create_date', '<', fields.Datetime.now() - timedelta(minutes=11))]
        batch = sessions.search(due, limit=30, order='cleanup_checked_at ASC NULLS FIRST, create_date, id')
        deadline = monotonic() + 18
        removed = 0
        for guest in batch:
            if monotonic() > deadline:
                break
            guest.cleanup_checked_at = fields.Datetime.now()
            if not GUEST_ID.fullmatch(guest.credential_id):
                continue
            if (any(leg.sid == guest.sid and leg.status not in CALL_END_STATUSES
                    for leg in guest.call_id.channels)
                    and not settings._telnyx_confirm_ended(guest.sid, guest.call_id.started_at)):
                continue
            path = 'telephony_credentials/' + guest.credential_id
            try:
                result = settings._telnyx_api_request('GET', path, timeout=4, allow_missing=True)
                if result is not None:
                    if has_errors(result) or not isinstance(result.get('data'), dict):
                        continue
                    data = result['data']
                    if (data.get('expired') is not True or data.get('id') != guest.credential_id
                            or data.get('resource_id') != 'connection:' + guest.connection
                            or data.get('sip_username') != guest.sip_username
                            or not isinstance(data.get('name'), str)
                            or not re.fullmatch(r'Website call [a-f0-9]{16}', data.get('name') or '')):
                        continue
                    result = settings._telnyx_api_request('DELETE', path, timeout=4)
                    deleted = result.get('data', result) if not has_errors(result) else None
                    if result != {} and (not isinstance(deleted, dict) or deleted.get('id') != guest.credential_id):
                        continue
                guest.credential_id = False
                removed += 1
            except UserError:
                _logger.warning('Could not remove expired credential for website session %s', guest.id)
        if removed and self.env.context.get('ir_cron_progress_id'):
            cron = self.env['ir.cron']
            remaining = sessions.search_count(due)
            if release.version_info[0] >= 19:
                cron._commit_progress(removed, remaining=remaining)
            else:
                cron._notify_progress(done=removed, remaining=remaining)

    @api.model
    def _reserve(self, website, number, browser, address, ticket):
        """Serialize short quota reservations across workers, before any provider I/O."""
        self.env.cr.execute('UPDATE website SET write_date = write_date WHERE id = %s', [website.id])
        now = fields.Datetime.now()
        recent = [('website_id', '=', website.id), ('create_date', '>=', now - timedelta(minutes=1))]
        if (self.search_count(recent, limit=30) >= 30
                or self.search_count(recent + [('address', '=', address)], limit=8) >= 8
                or self.search_count(recent + [('browser', '=', browser)], limit=4) >= 4
                or self.search_count([('browser', '=', browser), ('website_id', '=', website.id),
                                      ('create_date', '>=', now - timedelta(seconds=3))], limit=1)):
            return self.browse()
        return self.create({
            'website_id': website.id, 'company_id': website.company_id.id,
            'number_id': number.id, 'phone': number.phone_number,
            'browser': browser, 'address': address,
            'ticket': tools.hmac(self.env, self._name, ticket),
        })

    @api.model
    def _open(self, website, browser, address, *, pin=None):
        number = website._telnyx_route()
        if not number or (pin is not None and not number._desk_assistant()):
            return {'error': 'unavailable'}
        ticket = secrets.token_hex(24)
        # Commit the attempt first. A failed token request must still consume quota.
        with self.env.registry.cursor() as cr:
            guest = self.with_env(self.env(cr=cr))._reserve(website, number, browser, address, ticket)
            if guest and pin is not None:
                error = guest._desk_sign_in(pin)
                if error:
                    return {'error': error}
            guest_id = guest.id
        if not guest_id:
            return {'error': 'rate'}
        with self.env.registry.cursor() as cr:
            guest = self.with_env(self.env(cr=cr)).browse(guest_id)
            credential = guest._issue()
        if not credential:
            return {'error': 'unavailable'}
        # A failed login must not strand the remote credential without a reference.
        client = self.env['connect.settings'].get_telnyx_client()
        token = client.telephony_credentials.create_token(credential, timeout=6)
        if not isinstance(token, str) or not token:
            raise UserError(self.env._('Telnyx could not register this browser.'))
        return {'token': token, 'ticket': ticket}

    def _issue(self):
        self.ensure_one()
        settings = self.env['connect.settings']
        connection = settings._check_guest_connection()
        expires = fields.Datetime.now() + timedelta(minutes=10)
        result = settings._telnyx_api_request('POST', 'telephony_credentials', payload={
            'connection_id': connection, 'expires_at': expires.isoformat() + 'Z',
            'name': 'Website call ' + secrets.token_hex(8),
        }, timeout=6)
        data = result.get('data') or {}
        if (not GUEST_ID.fullmatch(data.get('id') or '') or not SIP_USER.fullmatch(data.get('sip_username') or '')
                or data.get('resource_id') != 'connection:' + connection):
            raise UserError(self.env._('Telnyx returned an invalid guest address.'))
        self.write({'installation': settings._telnyx_installation_key(), 'connection': connection,
                    'credential_id': data['id'], 'sip_username': data['sip_username']})
        # Preserve the reference for cleanup even if no token can safely be issued.
        try:
            expiry = datetime.fromisoformat(data.get('expires_at', '').replace('Z', '+00:00'))
        except (AttributeError, TypeError, ValueError):
            return False
        if has_errors(result) or not expiry.tzinfo or expiry.astimezone(timezone.utc).replace(tzinfo=None) != expires:
            return False
        return data['id']

    @api.model
    def _find(self, website, browser, ticket):
        if not re.fullmatch(r'[a-f0-9]{48}', ticket or ''):
            return self.browse()
        return self.search([('ticket', '=', tools.hmac(self.env, self._name, ticket)),
                            ('browser', '=', browser), ('website_id', '=', website.id),
                            ('company_id', '=', website.company_id.id)], limit=1)

    def _current(self):
        return (self.create_date >= fields.Datetime.now() - timedelta(seconds=90)
                and (not self.desk_attempt or self._desk_authorized())
                and self.number_id == self.website_id._telnyx_route()
                and self.company_id == self.website_id.company_id
                and self.phone == self.number_id.phone_number
                and self.connection == self.env['connect.settings'].get_param('telnyx_website_connection'))

    def _invite(self):
        if not self or self.started or not SIP_USER.fullmatch(self.sip_username or '') or not self._current():
            return {'error': 'expired'}
        self.started = True
        self.flush_recordset(['started'])
        settings = self.env['connect.settings']
        app = settings._website_application_sid()
        if not app:
            return {'error': 'unavailable'}
        account = settings.get_param('telnyx_account_sid')
        base = callback_url(settings.get_param('api_url'), 'telnyx/webhook/website/')
        nonce = secrets.token_hex(16)
        payload = {
            'ApplicationSid': app, 'From': self.phone,
            'To': f'sip:{self.sip_username}@sip.telnyx.com?X-Connect-Website={nonce}',
            'Url': base + 'voice', 'UrlMethod': 'POST',
            'StatusCallback': base + 'status', 'StatusCallbackMethod': 'POST',
            'StatusCallbackEvent': 'answered completed',
            'Timeout': 20, 'TimeLimit': settings.get_param('call_duration_limit'),
        }
        try:
            result = settings._telnyx_api_request(
                'POST', f'texml/Accounts/{account}/Calls', payload=payload,
                timeout=10, idempotency_key=self.ticket)
        except TransactionRollbackError:
            raise
        except UserError as error:
            _logger.warning('Website call invitation failed (%s)', type(error).__name__)
            return {'error': 'unavailable'}
        receipt = result.get('data', result) if not has_errors(result) else None
        sid = receipt.get('sid') if isinstance(receipt, dict) else None
        if not isinstance(sid, str) or not SID.fullmatch(sid):
            return {'error': 'unavailable'}
        if self.sudo().search_count([('sid', '=', sid)], limit=1):
            return {'error': 'unavailable'}
        try:
            with self.env.cr.savepoint():
                self.sid = sid
                self.flush_recordset(['sid'])
        except UniqueViolation:
            return {'error': 'unavailable'}
        return {'invite': nonce}

    def _state(self):
        if not self or not self.started:
            return {'error': 'expired'}
        call = self.call_id
        if not call:
            return {'state': 'connecting'}
        # A failed child is not the final result when the queue is trying
        # another employee. Stop polling only on an actual answer.
        if (call.answered_user or call.telnyx_queue_state == 'answered'
                or any(leg.parent_channel and leg.called_pbx_user and leg.status == 'in-progress'
                       for leg in call.channels)):
            return {'state': 'answered'}
        if call.telnyx_queue_state in ('waiting', 'ringing'):
            return {'state': 'waiting'}
        if call.telnyx_result in ('busy', 'failed'):
            return {'state': call.telnyx_result}
        if call.telnyx_result in ('no_answer', 'unreachable', 'canceled'):
            return {'state': 'no-answer'}
        if call.telnyx_queue_state in ('timeout', 'overflow'):
            return {'state': 'no-answer'}
        if call.status in ('queued', 'ringing', 'initiated'):
            return {'state': 'connecting'}
        return {'state': 'active'}

    @api.model
    def _event(self, form, *, progress):
        """Accept only the root that Odoo originated, under its signed account."""
        calls = self.env['connect.call']
        settings = self.env['connect.settings']
        sid = form.get('CallSid', '')
        account = settings.get_param('telnyx_account_sid')
        if (not calls._telnyx_signed_event() or not account or form.get('AccountSid') != account
                or not SID.fullmatch(sid) or form.get('ParentCallSid') or form.get('DialCallSid')
                or form.get('Direction', 'outbound-api') != 'outbound-api'
                or not re.fullmatch(r'[0-9]{1,8}', form.get('CallDuration') or '0')
                or form.get('CallStatus') not in ('initiated', 'ringing', 'in-progress', *CALL_END_STATUSES)
                and not (progress and form.get('CallStatus') in CONVERSATION_EVENTS)):
            return HANGUP
        guest = self.search([('sid', '=', sid), ('started', '=', True)], limit=2)
        if len(guest) != 1:
            return HANGUP
        if (form.get('From', guest.phone) != guest.phone
                or (form.get('To') and form['To'].split('?')[0] != f'sip:{guest.sip_username}@sip.telnyx.com')):
            return HANGUP
        # The answer status and the first instruction request can arrive together.
        self.env.cr.execute('UPDATE connect_telnyx_website_session SET routed = routed WHERE id = %s', [guest.id])
        if not guest.call_id and not guest._current():
            return HANGUP
        if not progress and (guest.routed or not guest._current() or not settings._website_application_sid()):
            return HANGUP
        existing = calls._telnyx_call_for_sid(sid)
        if existing != guest.call_id:
            return HANGUP
        if form['CallStatus'] in CONVERSATION_EVENTS:
            # Telnyx reports the assistant on the status URL of the live call.
            # Leave out the dialogue and the temporary SIP address.
            if existing:
                calls._on_telnyx_call_status({
                    key: form[key] for key in ('CallSid', 'CallStatus', 'ConversationId', 'Reason',
                                               'TtsProvider', 'TtsModelId', 'TtsVoiceId') if key in form})
            return HANGUP
        calls = calls.with_context(allowed_company_ids=[guest.company_id.id],
                                   default_telnyx_website_id=guest.website_id.id)
        # Never pass the temporary SIP address, its headers or a provider
        # supplied caller name to the ledger or downstream dial plan.
        params = {key: form[key] for key in ('AccountSid', 'CallSid', 'CallStatus', 'CallDuration',
                                             'Timestamp', 'SequenceNumber', 'ErrorCode') if key in form}
        params = self._inbound(params, guest.phone)
        call_id = calls._on_telnyx_call_status(params)
        call = calls.browse(call_id)
        if (not call or call.direction != 'incoming' or call.telnyx_website_id != guest.website_id
                or call._telnyx_route_company() != guest.company_id or call.telnyx_call_sid != sid):
            return HANGUP
        if not guest.call_id:
            guest.call_id = call
            call.caller = VISITOR
        if progress or call.status in CALL_END_STATUSES:
            return HANGUP
        guest.routed = True
        if guest.desk_attempt:
            return guest.number_id._desk_assistant().with_env(calls.env).render(request=params)
        return guest.number_id.with_env(calls.env).render(request=params)

    @api.model
    def _route_callback(self, request):
        """Validate the carrier's original leg before restoring the graph's inbound identity."""
        calls = self.env['connect.call']
        sid = request.get('CallSid')
        if not sid:
            return request
        call = calls._telnyx_call_for_sid(sid)
        if not call.telnyx_website_visitor:
            return request
        account = self.env['connect.settings'].sudo().get_param('telnyx_account_sid')
        if (not calls._telnyx_signed_event() or not account or request.get('AccountSid') != account
                or call.telnyx_call_sid != sid or request.get('ParentCallSid')
                or request.get('DialCallSid') or request.get('Direction', 'outbound-api') != 'outbound-api'
                or request.get('Caller', request.get('From')) != request.get('From')
                or request.get('Called', request.get('To')) != request.get('To')):
            return None
        guest = self.sudo().search([('sid', '=', sid), ('started', '=', True)], limit=2)
        if (len(guest) != 1 or not guest.routed or guest.call_id != call or guest.website_id != call.telnyx_website_id
                or guest.company_id != call._telnyx_route_company() or guest.phone != call.called
                or request.get('From') != guest.phone
                or (request.get('To') or '').split('?')[0] != f'sip:{guest.sip_username}@sip.telnyx.com'):
            return None
        return self._inbound(request, guest.phone)

    @api.model
    def _inbound(self, params, phone):
        return dict(params, Direction='inbound', Caller=VISITOR, From=VISITOR, CallerId=VISITOR,
                    Called=phone, To=phone)


class Website(models.Model):
    _inherit = 'website'

    @api.ondelete(at_uninstall=False)
    def _unlink_except_guest_credentials(self):
        if self.env['connect.telnyx.website.session'].sudo().search_count([
                ('website_id', 'in', self.ids), ('credential_id', '!=', False)], limit=1):
            raise UserError(self.env._('Wait for guest phone cleanup before deleting this website.'))


class Number(models.Model):
    _inherit = 'connect.telnyx.number'

    @api.ondelete(at_uninstall=False)
    def _unlink_except_guest_credentials(self):
        if self.env['connect.telnyx.website.session'].sudo().search_count([
                ('number_id', 'in', self.ids), ('credential_id', '!=', False)], limit=1):
            raise UserError(self.env._('Wait for guest phone cleanup before deleting this number.'))
