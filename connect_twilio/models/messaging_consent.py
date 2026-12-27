"""Local SMS, MMS and RCS decisions. Only trusted sources can lift a hold."""

from odoo.addons.connect import compat
import re
from uuid import uuid4

from odoo import SUPERUSER_ID, api, fields, models, release
from odoo.exceptions import AccessError, UserError, ValidationError

from .service_delivery import DeliveryBlocked, PENDING, ie_sender
from .twilio_api import (
    account_sid, messaging_client, paid_request, region, rejection, reload_form, request, require_admin, require_us1,
    valid_sid,
)
from .whatsapp import is_phone

CONSENT = 'connect.twilio.messaging.consent'
STOP = {'STOP', 'STOPALL', 'UNSUBSCRIBE', 'CANCEL', 'END', 'QUIT', 'REVOKE', 'OPTOUT'}
OUT = 'The recipient opted out. Ask an administrator to review consent before sending.'
HOLD = 'Recipient consent is awaiting confirmation. No new message can be sent.'
DEACTIVATED = 'This number was deactivated. Confirm the current subscriber with an administrator.'
UNKNOWN = 'No confirmed consent for this route. Ask an administrator to review the recipient.'
SCOPES = [('us1', 'US1'), ('ie1', 'IE1')]
SOURCES = [('website', 'Website'), ('offline', 'Offline'), ('others', 'Other')]
SYNC = [('pending', 'Pending'), ('confirmed', 'Confirmed'), ('failed', 'Unconfirmed')]
UNIQUE = 'UNIQUE(account_sid, region, recipient, sender)'
DUPLICATE = 'Review the existing consent for this recipient and sender or service.'


def scope_valid(value):
    return valid_sid(value, 'MG') or is_phone(value) or ie_sender(value) or bool(
        isinstance(value, str) and re.fullmatch(r'rcs:[a-zA-Z0-9._@-]{1,255}', value))


def targets(service, sender):
    return sorted({v for v in (service if valid_sid(service, 'MG') else '', sender)
                   if v and v != PENDING and scope_valid(v)})


class Settings(models.Model):
    _inherit = 'connect.settings'

    twilio_require_consent = fields.Boolean('Require recorded consent for SMS, MMS and RCS',
        groups='connect.group_admin', help='Require an opt-in for the service or, for direct messages, the sender.')
    twilio_manage_consent = fields.Boolean('Allow consent and contact exports to Twilio', groups='connect.group_admin')


class MessagingConsent(models.Model):
    _name = CONSENT
    _description = 'Twilio messaging consent'
    _order = 'write_date desc, id desc'
    _rec_name = 'recipient'

    account_sid = fields.Char('Account SID', required=True, readonly=True, default=lambda self: account_sid(self.env))
    region = fields.Selection(SCOPES, required=True, readonly=True, default=lambda self: region(self.env))
    recipient = fields.Char(required=True, index=True)
    sender = fields.Char('Sender or service', required=True, help='Use the sending address or a Messaging Service SID.')
    decision = fields.Selection([('unknown', 'No decision'), ('opt-in', 'Opted in'), ('opt-out', 'Opted out'),
                                 ('deactivated', 'Deactivated')], default='unknown', required=True, readonly=True)
    decided_at = fields.Datetime('Decision time', readonly=True)
    source = fields.Selection(SOURCES + [('opt-in-message', 'Verified START'), ('opt-out-message', 'Verified STOP'),
                               ('rejected', 'Twilio 21610'), ('carrier', 'Carrier report')], readonly=True)
    reference = fields.Char('Evidence reference', readonly=True)
    carrier_date = fields.Date('Last deactivation report', readonly=True)
    local_hold = fields.Boolean('Administrative hold', readonly=True)
    provider_hold = fields.Boolean('Twilio hold', readonly=True)
    sync_state = fields.Selection(SYNC, 'Consent export', readonly=True)
    sync_error = fields.Char('Consent result', readonly=True)
    next_source = fields.Selection(SOURCES, 'Collection method', default='offline')
    next_reference = fields.Char('New evidence reference', help='Use a case or evidence ID. Do not copy message text.')
    country_code = fields.Char('Country (ISO)', size=2)
    zip_code = fields.Char('Postal code', size=16)
    contact_state = fields.Selection(SYNC, 'Contact export', readonly=True)
    contact_error = fields.Char('Contact result', readonly=True)
    may_export = fields.Boolean(compute='_compute_may_export')

    def _compute_may_export(self):
        self.may_export = self.env['connect.settings'].get_param('twilio_manage_consent')

    if release.version_info[0] >= 19:
        _scope_unique = models.Constraint(UNIQUE, DUPLICATE)
    else:
        _sql_constraints = [('scope_unique', UNIQUE, DUPLICATE)]

    @api.model_create_multi
    def create(self, vals_list):
        require_admin(self, 'create')
        records = super().create(vals_list)
        for rec in records:
            rec._active_account()
            if not is_phone(rec.recipient) or not scope_valid(rec.sender):
                raise ValidationError('Check the international recipient and sender address or service SID.')
            if (rec.decision != 'unknown' or rec.source or rec.reference or rec.decided_at or rec.provider_hold
                    or rec.carrier_date or rec.quiet_result or rec.quiet_checked
                    or rec.local_hold or rec.sync_state or rec.sync_error or rec.contact_state or rec.contact_error):
                raise AccessError('Record a decision through its consent action.')
        return records

    def write(self, vals):
        require_admin(self)
        if set(vals) - {'next_source', 'next_reference', 'country_code', 'zip_code',
                        'quiet_channel', 'quiet_at', 'quiet_use'}:
            raise AccessError('Use the decision actions. The account and addresses are fixed.')
        if {'country_code', 'zip_code', 'quiet_channel', 'quiet_use', 'quiet_at'} & vals.keys():
            vals = dict(vals, quiet_result=False, quiet_checked=False)
        if {'country_code', 'zip_code'} & vals.keys():
            vals = dict(vals, contact_state=False, contact_error=False)
        return super().write(vals)

    def _save(self, vals):
        super(MessagingConsent, self).write(vals)
        self.env['connect.message'].invalidate_cache(['twilio_exclusion_notice'])

    def _active_account(self):
        for rec in self:
            if rec.account_sid != account_sid(self.env) or rec.region != region(self.env):
                raise ValidationError('Select the matching Twilio account and region first.')

    def _lock(self):
        self.flush()
        self.env.cr.execute('SELECT id FROM connect_twilio_messaging_consent WHERE id IN %s ORDER BY id FOR UPDATE',
                            [tuple(self.ids)])
        if len(self.env.cr.fetchall()) != len(self):
            raise UserError('Refresh the consent list.')
        compat.invalidate_recordset(self)

    @api.model
    def _scope(self, account, selected, number, sender):
        # Serialize first decisions as well as updates. A concurrent change
        # forces a fresh transaction snapshot before either decision is used.
        self.env.cr.execute("""
            INSERT INTO connect_twilio_messaging_consent
                (account_sid, region, recipient, sender, decision, next_source, quiet_channel, create_uid, create_date,
                 write_uid, write_date)
            VALUES (%s, %s, %s, %s, 'unknown', 'offline', 'SMS', %s, NOW() AT TIME ZONE 'UTC',
                    %s, NOW() AT TIME ZONE 'UTC')
            ON CONFLICT (account_sid, region, recipient, sender)
            DO UPDATE SET sender = EXCLUDED.sender RETURNING id
        """, (account, selected, number, sender, self.env.uid, self.env.uid))
        rec = self.browse(self.env.cr.fetchone()[0])
        compat.invalidate_recordset(rec)
        return rec

    @api.model
    def _inbound(self, msg, data):
        if (not msg.twilio_verified_arrival or not is_phone(msg.from_number)
                or msg.message_type not in ('sms', 'mms', 'RCS')
                or not valid_sid(msg.message_sid, '(?:SM|MM)')):
            return False
        service = data.get('MessagingServiceSid')
        address = msg.to_number
        if not scope_valid(address) or valid_sid(address, 'MG') or service and not valid_sid(service, 'MG'):
            return False
        if msg.message_type == 'RCS' and (not msg.messaging_service_sid or not address.startswith('rcs:')):
            return False
        kind = data.get('OptOutType')
        if any(data.get(k) for k in ('ButtonPayload', 'ButtonText', 'InteractiveData')) and kind != 'STOP':
            return False
        if not kind:
            text = (data.get('Body') or '').strip().upper()
            kind = 'STOP' if text in STOP else False
        if kind not in ('STOP', 'START', 'HELP'):
            return False
        if kind != 'HELP':
            self._provider(msg.account_sid, msg.twilio_message_region, msg.from_number, service, address,
                           'opt-out-message' if kind == 'STOP' else 'opt-in-message', msg.message_sid)
        return kind

    @api.model
    def _provider(self, account, selected, number, service, sender, source, reference):
        if not is_phone(number) or not account or selected not in ('us1', 'ie1'):
            return
        grant = source == 'opt-in-message'
        for key in targets(service, sender):
            rec = self._scope(account, selected, number, key)
            vals = {'provider_hold': not grant}
            if not rec.local_hold:
                vals.update(decision='opt-in' if grant else 'opt-out', decided_at=fields.Datetime.now(),
                            source=source, reference=reference, sync_state=False, sync_error=False)
            rec._save(vals)

    @api.model
    def _rejected(self, msg):
        if (msg.message_type in ('sms', 'mms', 'RCS') and msg.error_code == '21610'
                and msg.direction == 'outgoing' and msg.status in ('failed', 'undelivered')):
            self._provider(msg.account_sid, msg.twilio_message_region or 'us1', msg.to_number,
                           msg.messaging_service_sid, msg.twilio_actual_sender or msg.from_number,
                           'rejected', msg.message_sid)

    @api.model
    def _independent_cursor(self):
        return self.env.registry.cursor()

    @api.model
    def _refused(self, account, payload):
        # Twilio rejected the POST without creating a Message. The caller
        # raises a validation error, so its transaction cannot own this fact.
        number = payload['to']
        if not is_phone(number):
            return
        selected = region(self.env)
        with self._independent_cursor() as cr:
            other = api.Environment(cr, SUPERUSER_ID, {})[CONSENT]
            other._provider(account, selected, number, payload.get('messaging_service_sid'),
                            payload.get('from_'), 'rejected', False)

    @api.model
    def _reason(self, account, selected, number, service, sender, *, strict=None):
        keys = targets(service, sender)
        automatic = service and (not sender or sender == PENDING)
        domain = [('account_sid', '=', account), ('region', '=', selected), ('recipient', '=', number)]
        if not automatic:
            domain += [('sender', 'in', keys + ['*'])]
        records = self.search(domain)
        if automatic:
            # A cached pool cannot rule out a recently moved sender.
            records = records.filtered(lambda r: r.sender == service or not valid_sid(r.sender, 'MG'))
        if any(rec.decision == 'deactivated' for rec in records):
            return DEACTIVATED
        if any(rec.local_hold or rec.decision == 'opt-out' for rec in records):
            return OUT
        if any(rec.provider_hold or rec.sync_state in ('pending', 'failed') for rec in records):
            return HOLD
        if strict is None:
            strict = self.env['connect.settings'].get_param('twilio_require_consent')
        if strict and not any(rec.sender == (service or sender) and rec.decision == 'opt-in' for rec in records):
            return UNKNOWN
        return False

    @api.model
    def _require(self, account, payload, *, staged=False):
        if payload['to'].startswith('whatsapp:'):
            return
        args = account, region(self.env), payload['to'], payload.get('messaging_service_sid'), payload.get('from_')
        reason = self._reason(*args)
        if not reason:
            # The composing transaction can predate a STOP committed by another
            # worker. Check a fresh snapshot in addition to its own local changes.
            with self._independent_cursor() as cr:
                reason = api.Environment(cr, SUPERUSER_ID, {})[CONSENT]._reason(*args)
        if reason:
            raise DeliveryBlocked('Check recipient eligibility.' if staged else reason)

    @api.model
    def _deactivate(self, account, day, numbers):
        require_admin(self)
        for number in numbers:
            hold = self._scope(account, 'us1', number, '*')
            if hold.carrier_date and hold.carrier_date >= day:
                continue
            old = self.search([('account_sid', '=', account), ('region', '=', 'us1'),
                               ('recipient', '=', number), ('decision', '=', 'opt-in')])
            (hold | old)._save({'decision': 'deactivated', 'decided_at': fields.Datetime.now(),
                                'source': 'carrier', 'reference': day.isoformat(), 'local_hold': True,
                                'sync_state': False, 'sync_error': False})
            hold._save({'carrier_date': day})

    def _record(self, grant):
        require_admin(self)
        self.ensure_one()
        self._active_account()
        self._lock()
        ref = (self.next_reference or '').strip()
        if not self.next_source or not ref or len(ref) > 160 or ref == self.reference:
            raise ValidationError('Choose a collection method and enter a new evidence reference (up to 160 characters).')
        pending = grant and (self.provider_hold or self.sync_state in ('pending', 'failed')
                             or self.decision == 'opt-out' and self.sync_state == 'confirmed')
        self._save({'decision': 'opt-in' if grant else 'opt-out', 'local_hold': not grant,
                    'source': self.next_source, 'reference': ref, 'next_reference': False,
                    'decided_at': fields.Datetime.now(), 'sync_error': False,
                    'sync_state': 'pending' if pending else False})
        return reload_form()

    def action_opt_in(self):
        return self._record(True)

    def action_opt_out(self):
        return self._record(False)

    def action_export_consent(self):
        return self._export(False)

    def action_export_contact(self):
        return self._export(True)

    def _export(self, contact):
        require_admin(self)
        require_us1(self.env, 'Consent and contact exports')
        settings = self.env['connect.settings']
        if not settings.get_param('twilio_manage_consent'):
            raise UserError('Enable consent and contact exports after checking Twilio access.')
        if not 1 <= len(self) <= 25 or len(set(self.ids)) != len(self):
            raise ValidationError('Select one to 25 different records.')
        self._active_account()
        self._lock()
        items, used = {}, set()
        for rec in self.sorted('id'):
            item = {'contact_id': rec.recipient}
            if contact:
                if (not re.fullmatch(r'[A-Z]{2}', rec.country_code or '')
                        or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9 -]{0,15}', rec.zip_code or '')
                        or rec.recipient in used):
                    raise ValidationError('Use one row per contact with an ISO country code and postal code.')
                used.add(rec.recipient)
                item.update(country_iso_code=rec.country_code, zip_code=rec.zip_code)
            else:
                if (not rec.decided_at or rec.decision not in ('opt-in', 'opt-out')
                        or not (is_phone(rec.sender) or valid_sid(rec.sender, 'MG') or rec.sender.startswith('rcs:'))):
                    raise ValidationError('Select a recorded decision for a phone, RCS sender or service.')
                item.update(sender_id=rec.sender, source='others' if rec.source == 'rejected' else rec.source,
                            status=rec.decision, date_of_consent=rec.decided_at.isoformat() + 'Z')
            items[rec.id] = item
        method = 'CreateBulkContacts' if contact else 'CreateBulkConsents'
        client = messaging_client(settings).accounts.v1
        resource = client.bulk_contacts if contact else client.bulk_consents

        def submit():
            mapping = {uuid4().hex: key for key in items}
            body = [dict(items[key], correlation_id=cid) for cid, key in mapping.items()]
            try:
                result = request('contact export' if contact else 'consent export', resource.create, items=body)
            except UserError as exc:
                if rejection(exc):
                    # Nothing was exported. Do not block a recipient who could be written to before.
                    raise UserError('Twilio rejected the export (%s). Nothing was changed. Check the records and '
                                    'the access of this account.' % rejection(exc)) from None
                return {}
            rows = getattr(result, 'items', None)
            if not isinstance(rows, list) or len(rows) > len(items):
                return {}
            results = {}
            for row in rows:
                cid = row.get('correlation_id') if isinstance(row, dict) else None
                if not isinstance(cid, str) or cid not in mapping or mapping[cid] in results:
                    return {}
                code = row.get('error_code')
                if type(code) is not int or code < 0 or code > 999999 or code == 0 and row.get('error_messages'):
                    code = None
                results[mapping[cid]] = code
            return results

        codes = paid_request(self.env, method, self.ids, items, submit)
        for rec in self:
            code = codes.get(rec.id)
            state = 'confirmed' if code == 0 else 'failed'
            reason = False if code == 0 else ('Twilio error %s' % code if code else 'Check Twilio before retrying.')
            if contact:
                rec._save({'contact_state': state, 'contact_error': reason})
            else:
                rec._save({'sync_state': state, 'sync_error': reason,
                           'provider_hold': code != 0 or rec.decision != 'opt-in'})
        return reload_form()
