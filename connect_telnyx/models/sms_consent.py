"""Profile-wide Telnyx SMS/MMS subscription events."""
from odoo.addons.connect import compat
from datetime import datetime, timezone
import hashlib
import re
import uuid

from psycopg2.errors import UniqueViolation

from odoo import api, fields, models, release
from odoo.exceptions import AccessError, UserError, ValidationError
if release.version_info[0] >= 19:
    from odoo.models import Constraint

from .ai_results import IDENTIFIER
from .flow_graph import E164
from .utils import has_errors


MODEL = 'connect.telnyx.sms.consent'
STOP = {'STOP', 'STOPALL', 'STOP ALL', 'UNSUBSCRIBE', 'CANCEL', 'END', 'QUIT',
        'REVOKE', 'OPT OUT', 'OPTOUT', 'OPT-OUT'}
START = {'START', 'UNSTOP'}
REPEAT = 'This subscription event has already been processed.'
BLOCKED = 'This recipient opted out of SMS and MMS on this messaging profile. Wait for them to opt in again.'
INCOMPLETE = 'Telnyx returned an incomplete or masked opt-out list. No subscription changes were imported.'
SENDER = re.compile(r'[A-Za-z0-9][A-Za-z0-9 ._-]{0,10}')
PAGE_SIZE = 250
MAX_PAGES = 20


def event_time(value):
    try:
        when = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if when.tzinfo:
            return when.astimezone(timezone.utc).replace(tzinfo=None)
    except (ValueError, TypeError, AttributeError, OverflowError):
        pass
    return None


def _read_blocks(settings, sid):
    """Fetch a consistent profile snapshot before applying even the first block."""
    events, total = {}, None
    for page in range(1, MAX_PAGES + 1):
        response = settings._telnyx_api_request('GET', 'messaging_optouts', params={
            'filter[messaging_profile_id]': sid, 'page[number]': page,
            'page[size]': PAGE_SIZE, 'redaction_enabled': 'false',
        }, timeout=8)
        if has_errors(response):
            raise UserError(INCOMPLETE)
        rows, meta = response.get('data'), response.get('meta')
        # Telnyx returns explicit null for an empty list in some accounts.
        if ('data' in response and rows is None and page == 1 and isinstance(meta, dict)
                and meta.get('total_results') == 0 and meta.get('total_pages') == 0):
            rows = []
        if not isinstance(rows, list) or not isinstance(meta, dict):
            raise UserError(INCOMPLETE)
        count, pages = meta.get('total_results'), meta.get('total_pages')
        size, index = meta.get('page_size'), meta.get('page_number')
        if (any(type(x) is not int for x in (count, pages, size, index))
                or index != page or count < 0 or not 1 <= size <= PAGE_SIZE or pages > MAX_PAGES
                or (total is not None and total != (count, pages, size))
                or (pages != (count + size - 1) // size and not (count == 0 and pages == 1))
                or len(rows) != min(size, count - (index - 1) * size)):
            raise UserError(INCOMPLETE)
        total = count, pages, size
        for item in rows:
            if has_errors(item) or item.get('messaging_profile_id') != sid:
                raise UserError(INCOMPLETE)
            sender, recipient = item.get('from'), item.get('to')
            at = event_time(item.get('created_at'))
            if (not isinstance(sender, str) or not (E164.fullmatch(sender) or SENDER.fullmatch(sender))
                    or not isinstance(recipient, str) or not E164.fullmatch(recipient)
                    or not at or at > fields.Datetime.now().replace(microsecond=999999)):
                raise UserError(INCOMPLETE)
            identity = (sender, recipient, at)
            if identity in events:
                raise UserError(INCOMPLETE)
            # A colon cannot occur in a signed Telnyx message ID. Never synthesize START.
            raw = '|'.join((sid, sender, recipient, at.isoformat(timespec='microseconds')))
            events[identity] = 'optout:' + hashlib.sha256(raw.encode()).hexdigest()
        if page >= pages and len(events) == count:
            return events
    raise UserError(INCOMPLETE)


class SmsConsent(models.Model):
    _name = MODEL
    _description = 'Telnyx SMS subscription event'
    _order = 'occurred_at desc, microsecond desc, blocked desc, id desc'
    _rec_name = 'recipient'

    profile_sid = fields.Char('Messaging profile', readonly=True, required=True, index=True)
    recipient = fields.Char(readonly=True, required=True, index=True)
    sender = fields.Char('Received on', readonly=True, required=True)
    message_sid = fields.Char('Message ID', readonly=True, required=True)
    source = fields.Selection([('message', 'Signed message'), ('snapshot', 'Telnyx opt-out list')],
                              compute='_compute_consent_source')
    occurred_at = fields.Datetime('Event time', readonly=True, required=True)
    microsecond = fields.Integer(readonly=True)
    blocked = fields.Boolean('Opted out', readonly=True)
    operation = fields.Selection([('stop', 'Opted out'), ('start', 'Opted back in')],
                                 readonly=True, required=True)

    if release.version_info[0] >= 19:
        _message_unique = Constraint('UNIQUE(message_sid)', REPEAT)
    else:
        _sql_constraints = [('message_unique', 'UNIQUE(message_sid)', REPEAT)]

    @api.depends('message_sid')
    def _compute_consent_source(self):
        for row in self:
            row.source = 'snapshot' if (row.message_sid or '').startswith('optout:') else 'message'

    @api.model_create_multi
    def create(self, vals_list):
        raise AccessError('Subscription changes require a verified Telnyx event or opt-out list.')

    def write(self, vals):
        raise AccessError('Subscription history is read-only.')

    @api.ondelete(at_uninstall=False)
    def _keep_history(self):
        raise AccessError('Subscription history is read-only.')

    @api.model
    def _profile_for(self, sender):
        # Disconnect only disables assistant replies. Both numbers stay
        # assigned to the dedicated messaging profile until released.
        dedicated = self.env['connect.telnyx.ai.messaging'].sudo().search([
            '|', ('mms_number_id.phone_number', '=', sender), ('whatsapp_id.number', '=', sender)], limit=2)
        if len(dedicated) > 1:
            raise ValidationError('The SMS sender belongs to more than one profile.')
        return (dedicated.profile_sid if dedicated else
                self.env['connect.settings'].sudo().get_param('telnyx_messaging_profile_id'))

    @api.model
    def _latest(self, recipient, profile):
        return self.sudo().search([('recipient', '=', recipient),
                                   ('profile_sid', '=', profile)], limit=1)

    @api.model
    def _send_blocked(self, recipient, profile):
        if profile:
            return bool(self._latest(recipient, profile).blocked)
        return bool(compat.search_count(self.sudo(), [('recipient', '=', recipient), ('blocked', '=', True)], limit=1))

    @api.model
    def _check_send(self, recipient, sender, profile=None):
        if not isinstance(recipient, str) or not E164.fullmatch(recipient):
            raise ValidationError('Use the full recipient number in E.164 format with a leading +.')
        profile = profile or self._profile_for(sender)
        if self._send_blocked(recipient, profile):
            if not profile:
                raise ValidationError('Confirm the messaging profile before sending to this recipient.')
            raise ValidationError(BLOCKED)
        return profile

    @api.model
    def _receive(self, data):
        """Consume control messages even in legacy unsigned mode, without changing consent."""
        payload = data.get('payload')
        if (data.get('event_type') != 'message.received' or not isinstance(payload, dict)
                or str(payload.get('type') or 'sms').lower() not in ('sms', 'mms')):
            return False
        keyword = str(payload.get('text') or '').strip().upper()
        operation = str(payload.get('autoresponse_type') or '').upper()
        if operation == 'STOP' or keyword in STOP:
            blocked = True
        elif operation == 'START' or (not operation and keyword in START):
            blocked = False
        else:
            return operation == 'HELP' or keyword == 'HELP'
        if (not self.env['connect.call']._telnyx_signed_event()
                or payload.get('direction', 'inbound') != 'inbound'
                or payload.get('record_type', 'message') != 'message'):
            return True
        source, target = payload.get('from'), payload.get('to')
        if isinstance(target, list) and len(target) == 1:
            target = target[0]
        if not isinstance(source, dict) or not isinstance(target, dict):
            return True
        recipient, sender = source.get('phone_number'), target.get('phone_number')
        sid, profile = payload.get('id'), payload.get('messaging_profile_id')
        at = event_time(data.get('occurred_at') or payload.get('received_at'))
        # A future opt-in would also outrank subsequent, correctly dated STOPs.
        if (not at or (not blocked and at > fields.Datetime.now().replace(microsecond=999999))
                or not all(isinstance(s, str) and E164.fullmatch(s) for s in (recipient, sender))
                or not all(isinstance(s, str) and IDENTIFIER.fullmatch(s) for s in (profile, sid))):
            return True
        if profile != self._profile_for(sender):
            # A scheduled SMS keeps its original profile even after the line is reassigned.
            # Only a STOP can withdraw that pending work, never grant new permission.
            if not blocked or not self._has_pending_sms(recipient, profile):
                return True
        log = self.with_context({}).sudo()
        if compat.search_count(log, [('message_sid', '=', sid)], limit=1):
            return True
        try:
            with self.env.cr.savepoint():
                event = super(SmsConsent, log).create([{
                    'sender': sender, 'recipient': recipient, 'profile_sid': profile,
                    'occurred_at': at.replace(microsecond=0), 'microsecond': at.microsecond,
                    'blocked': blocked, 'operation': 'stop' if blocked else 'start',
                    # The ORM insert includes both numbers. Keep duplicate
                    # contention on a key-only statement instead (ADR-094).
                    'message_sid': 'pending:' + uuid.uuid4().hex,
                }])
                event.flush(['message_sid'])
                self.env.cr.execute(
                    'UPDATE connect_telnyx_sms_consent SET message_sid=%s WHERE id=%s',
                    [sid, event.id], log_exceptions=False)
                compat.invalidate_recordset(event, ['message_sid'])
        except UniqueViolation as exc:
            if not (exc.diag.constraint_name or '').endswith('message_unique'):
                raise
            return True
        if blocked:
            if log._latest(recipient, profile) == event:
                event._stop_sending()
            else:
                event._late_stop()

        return True

    def _late_stop(self):
        self.ensure_one()
        self.env['connect.telnyx.scheduled_call']._revoke_sms(self, late=True)
        return True

    @api.model
    def _has_pending_sms(self, recipient, profile):
        return bool(compat.search_count(self.env['connect.telnyx.scheduled_call'].sudo(), [
            ('channel', '=', 'sms_chat'), ('to_number', '=', recipient),
            ('sms_profile_sid', '=', profile), ('state', 'in', ('pending', 'review'))], limit=1))

    def _stop_sending(self):
        self.ensure_one()
        self.env['connect.telnyx.scheduled_call']._revoke_sms(self)

    @api.model
    def _import_profile_blocks(self, settings, profile):
        self.env['connect.settings']._telnyx_require_admin()
        sid = profile.get('id')
        if (not isinstance(sid, str) or not IDENTIFIER.fullmatch(sid)
                or profile.get('redaction_enabled', False) is not False):
            raise UserError('Keep the profile unmasked before importing its opt-out list.')
        events = _read_blocks(settings, sid)
        log = self.with_context({}).sudo()
        recipients = {entry[1] for entry in events}
        history = log.search([('profile_sid', '=', sid), ('recipient', 'in', list(recipients))])
        known = {(e.sender, e.recipient, e.occurred_at.replace(microsecond=e.microsecond))
                 for e in history if e.blocked}
        values = [{
            'profile_sid': sid, 'sender': sender, 'recipient': recipient, 'message_sid': key,
            'operation': 'stop', 'blocked': True, 'occurred_at': at.replace(microsecond=0),
            'microsecond': at.microsecond,
        } for (sender, recipient, at), key in events.items() if (sender, recipient, at) not in known]
        imported = super(SmsConsent, log).create(values) if values else log
        latest = {}
        for row in log.search([('profile_sid', '=', sid), ('recipient', 'in', list(recipients))]):
            latest.setdefault(row.recipient, row)
        created = set(imported.ids)
        for row in latest.values():
            if row.id in created:
                row._stop_sending()
        for row in imported:
            if row != latest[row.recipient]:
                row._late_stop()
        conflicts = sum(not row.blocked for row in latest.values())
        result = 'Listed by Telnyx %s · Added to history %s · Newer opt-ins %s' % (
            len(events), len(created), conflicts)
        if conflicts:
            result += '. Review newer opt-ins in Telnyx before sending.'
        return result
