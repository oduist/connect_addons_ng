"""One-shot carrier holds on a reviewed number order. A hold never authorizes payment."""
from odoo.addons.connect import compat
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
import logging
from uuid import uuid4

from odoo import api, fields, models, tools
from odoo.exceptions import AccessError, UserError

from .utils import has_errors
from .number_order import INTERNAL, LINE, ORDER, REF


_logger = logging.getLogger(__name__)
REVIEW = 'Refresh the order and review the current reservation before continuing.'
INVALID = 'Telnyx did not return this exact reservation. Review it in Mission Control.'
STATES = [('review', 'Check response'), ('pending', 'Pending'), ('active', 'Reserved'),
          ('partial', 'Partly reserved'), ('failed', 'Failed'), ('expired', 'Expired')]
MARGIN = timedelta(seconds=45)


def expiry(value):
    try:
        until = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if until.tzinfo:
            return until.astimezone(timezone.utc).replace(tzinfo=None, microsecond=0)
    except (ValueError, TypeError, AttributeError, OverflowError):
        pass
    raise UserError(INVALID)


def receipt(data, reference, sid, phones):
    # The guide uses failed/partial_success where the API schema says
    # failure. Never infer a hold from the batch status alone.
    if has_errors(data) or data.get('customer_reference') != reference:
        raise UserError(INVALID)
    remote = data.get('id')
    state = data.get('status')
    rows = data.get('phone_numbers')
    if (not isinstance(remote, str) or not REF.fullmatch(remote) or (sid and remote != sid)
            or state not in ('pending', 'failure', 'failed', 'partial_success', 'success', 'expired')
            or not isinstance(rows, list) or not rows or len(rows) != len(phones)):
        raise UserError(INVALID)
    entries = {}
    for item in rows:
        number = item.get('phone_number') if isinstance(item, dict) else None
        if not isinstance(number, str) or number not in phones or number in entries:
            raise UserError(INVALID)
        status = item.get('status')
        deadline = False
        if status == 'success':
            if has_errors(item):
                raise UserError(INVALID)
            status = 'active'
            deadline = fields.Datetime.to_string(expiry(item.get('expired_at')))
        elif status in ('failed', 'failure'):
            status = 'failed'
        elif status not in ('pending', 'expired'):
            raise UserError(INVALID)
        entries[number] = {'status': status, 'until': deadline}
    if set(entries) != set(phones):
        raise UserError(INVALID)
    return {'id': remote, 'status': state, 'rows': entries}


def outcome(snapshot, now):
    if not snapshot:
        return 'review', False
    states = []
    dates = []
    for item in snapshot['rows'].values():
        state = item['status']
        if state == 'active':
            until = fields.Datetime.to_datetime(item['until'])
            dates.append(until)
            if until <= now:
                state = 'expired'
        states.append(state)
    first = min(dates) if dates else False
    carrier = snapshot['status']
    if carrier == 'expired' or 'expired' in states:
        return 'expired', first
    if carrier == 'pending' or 'pending' in states:
        return 'pending', first
    if carrier == 'success' and set(states) == {'active'}:
        return 'active', first
    if set(states) == {'failed'}:
        return 'failed', first
    return ('partial' if 'failed' in states else 'review'), first


class Settings(models.Model):
    _inherit = 'connect.settings'

    telnyx_allow_reservations = fields.Boolean(
        string='Allow temporary number reservations', default=False, groups='connect.group_admin',
        help='Allow administrators to reserve eligible numbers or extend a hold. Purchasing is separate.')


class Line(models.Model):
    _inherit = LINE

    reservation_status = fields.Selection(STATES, compute='_reservation_details', string='Reservation')
    reserved_until = fields.Datetime(compute='_reservation_details', string='Reserved until')

    @api.depends('order_id.reservation_snapshot', 'order_id.reservation_action', 'phone')
    def _reservation_details(self):
        for line in self:
            item = (line.order_id.reservation_snapshot or {}).get('rows', {}).get(line.phone, {})
            state = item.get('status')
            until = fields.Datetime.to_datetime(item.get('until'))
            if until and until <= fields.Datetime.now():
                state = 'expired'
            line.reservation_status = 'review' if line.order_id.reservation_action else state or False
            line.reserved_until = until


class Reservation(models.Model):
    _inherit = ORDER

    reservation_ref = fields.Char(copy=False, readonly=True, index=True, string='Reservation reference')
    reservation_sid = fields.Char(copy=False, readonly=True, string='Reservation ID')
    reservation_installation = fields.Char(copy=False, readonly=True)
    reservation_action = fields.Selection([('reserve', 'Reserve'), ('extend', 'Extend')], readonly=True, copy=False)
    reservation_requested = fields.Datetime(readonly=True, copy=False, string='Last request')
    reservation_checked = fields.Datetime(readonly=True, copy=False, string='Last check')
    reservation_snapshot = compat.Json(readonly=True, copy=False)
    reservation_enabled = fields.Boolean(compute='_reservation_info')
    reservation_token = fields.Char(compute='_reservation_info')
    reservation_state = fields.Selection(STATES, compute='_reservation_info', string='Reservation')
    reservation_until = fields.Datetime(compute='_reservation_info', string='First expiry')

    def _reservation_signature(self):
        return tools.hmac(self.sudo().env, 'connect.telnyx.number.reservation', (
            self.env.uid, self.company_id.id, self.id, self.reference, self.state, self.challenge,
            str(self.quoted_until), self.reservation_ref, self.reservation_sid, self.reservation_action,
            str(self.reservation_requested), json.dumps(self.reservation_snapshot, sort_keys=True)))

    @api.depends_context('uid', 'company')
    @api.depends('reservation_ref', 'reservation_snapshot', 'reservation_action', 'reservation_requested',
                 'reservation_sid', 'state', 'challenge', 'quoted_until')
    def _reservation_info(self):
        settings = self.env['connect.settings']
        enabled = settings.get_param('telnyx_allow_reservations') and settings._telnyx_binding_state() == 'ready'
        for row in self:
            state, until = outcome(row.reservation_snapshot, fields.Datetime.now())
            row.reservation_state = ('review' if row.reservation_action else state) if row.reservation_ref else False
            row.reservation_until = until
            row.reservation_enabled = bool(enabled and row.company_id == row.env.company and row.mode == 'purchase')
            row.reservation_token = row._reservation_signature() if row.id and isinstance(row.id, int) else False

    def _match_offers(self, offers):
        expected = [(line.phone, line.currency, Decimal(line.upfront), Decimal(line.monthly), line.features or '')
                    for line in self.line_ids.sorted('phone')]
        current = [(item['phone'], item['currency'], Decimal(item['upfront']), Decimal(item['monthly']),
                    ', '.join(item['features'])) for item in offers]
        return expected == current

    def _keep_hold(self, line):
        if not self.reservation_ref:
            return False
        if self.reservation_action or line.reservation_status in ('pending', 'review'):
            # Retain the local lock through an uncertain creation or extension.
            start = max(self.reservation_requested, line.reserved_until or self.reservation_requested)
            return start + timedelta(minutes=35) > fields.Datetime.now()
        return bool(line.reserved_until and line.reserved_until > fields.Datetime.now())

    def _drop_available_locks(self):
        lines = self.line_ids.filtered(lambda line: not self._keep_hold(line))
        lines.with_context(telnyx_order_internal=INTERNAL).write({'reserved_phone': False})

    def _claim_numbers(self):
        for line in self.line_ids.sorted('phone'):
            key = 'release:' + line.carrier_id if self.mode == 'release' else line.phone
            other = self.env[LINE].sudo().search([('reserved_phone', '=', key), ('id', '!=', line.id)], limit=1)
            if other:
                previous = other.order_id
                if (previous.state not in ('quoted', 'changed', 'canceled') or not previous.reservation_ref
                        or previous._keep_hold(other)):
                    raise UserError('A selected number already has an outstanding order or reservation.')
                previous._lock()
                if previous.state not in ('quoted', 'changed', 'canceled') or previous._keep_hold(other):
                    raise UserError(REVIEW)
                other.with_context(telnyx_order_internal=INTERNAL).write({'reserved_phone': False})
                other.flush(['reserved_phone'])
            if line.reserved_phone != key:
                line.with_context(telnyx_order_internal=INTERNAL).write({'reserved_phone': key})

    def _reservation_settings(self, change=False):
        settings = self.env['connect.settings']
        settings._telnyx_require_admin()
        settings._telnyx_check_binding()
        if self.mode != 'purchase' or self.company_id != self.env.company:
            raise AccessError('Select the company that owns this purchase quote.')
        if change and not settings.get_param('telnyx_allow_reservations'):
            raise UserError('Temporary reservations are disabled in Telnyx settings.')
        if self.reservation_installation and self.reservation_installation != settings._telnyx_installation_key():
            raise UserError('The authorized installation changed. Review the existing reservation in Telnyx.')
        account = settings._telnyx_identity()
        if self.customer_account and account != self.customer_account:
            raise UserError('This quote belongs to another Telnyx account.')
        return settings, account

    def _reservation_receipt(self, data):
        return receipt(data, self.reservation_ref, self.reservation_sid, self.line_ids.mapped('phone'))

    def _read_reservation(self, settings):
        if not self.reservation_ref:
            raise UserError('Reserve numbers before checking a reservation.')
        if self.reservation_sid:
            response = settings._telnyx_api_request('GET', 'number_reservations/' + self.reservation_sid, timeout=9)
            return self._reservation_receipt(response.get('data') if not has_errors(response) else None)
        response = settings._telnyx_api_request('GET', 'number_reservations', params={
            'filter[customer_reference]': self.reservation_ref, 'page[size]': 2}, timeout=9)
        rows = response.get('data') if not has_errors(response) else None
        meta = response.get('meta') if isinstance(response, dict) else None
        if (not isinstance(rows, list) or len(rows) != 1 or not isinstance(meta, dict)
                or meta.get('total_results') != 1 or meta.get('total_pages') != 1):
            raise UserError(INVALID)
        return self._reservation_receipt(rows[0])

    def _check_held(self, settings):
        if (self.reservation_action or not self.reservation_sid or settings._telnyx_binding_state() != 'ready'
                or self.reservation_installation != settings._telnyx_installation_key()
                or any(line.reserved_phone != line.phone for line in self.line_ids)):
            return False
        try:
            snapshot = self._read_reservation(settings)
        except UserError:
            return False
        state, _until = outcome(snapshot, fields.Datetime.now() + MARGIN)
        return state == 'active' and snapshot == self.reservation_snapshot

    def _record_reservation(self, snapshot):
        now = fields.Datetime.now()
        if self.reservation_action == 'extend':
            previous = self.reservation_snapshot['rows']
            # A GET returning the original hold does not acknowledge the
            # extension. Never offer to repeat it on that evidence.
            if outcome(snapshot, now)[0] in ('pending', 'active') and not all(
                    item['until'] and item['until'] > previous[phone]['until']
                    for phone, item in snapshot['rows'].items()):
                raise UserError('Extension not confirmed yet. Check the carrier status again later.')
        self._change(reservation_snapshot=snapshot, reservation_sid=snapshot['id'],
                     reservation_action=False, reservation_checked=now)
        state, end = outcome(snapshot, now)
        if self.state in ('quoted', 'changed', 'canceled'):
            self._drop_available_locks()
        self._log('reserved', user=self.env.uid, note='%s · %s' % (dict(STATES)[state], end or '—'))

    def action_check_reservation(self):
        self._lock()
        settings, _account = self._reservation_settings()
        self._record_reservation(self._read_reservation(settings))
        return self._open()

    def action_reserve_numbers(self):
        return self._prepare_reservation('reserve')

    def action_extend_reservation(self):
        return self._prepare_reservation('extend')

    def _prepare_reservation(self, operation):
        self._lock()
        if (self.state not in ('quoted', 'changed') or self.reservation_action
                or self.env.context.get('reservation_token') != self._reservation_signature()):
            raise UserError(REVIEW)
        settings, account = self._reservation_settings(change=True)
        if operation == 'reserve':
            if (self.reservation_ref or self.state != 'quoted' or not self.quoted_until
                    or self.quoted_until <= fields.Datetime.now()):
                raise UserError('Reserve only a new, unexpired purchase quote.')
            offers = settings._catalog_exact(self.country, self.kind, self.line_ids.mapped('phone'),
                                              reservation='eligible')
            if not self._match_offers(offers):
                self._invalidate_quote()
                return self._open()
            reference = 'hold-' + uuid4().hex
            self._claim_numbers()
        else:
            if not self._check_held(settings):
                raise UserError(REVIEW)
            reference = self.reservation_ref
        self._change(reservation_ref=reference, customer_account=account, reservation_action=operation,
                     reservation_requested=fields.Datetime.now(), confirmation=False,
                     reservation_installation=settings._telnyx_installation_key())
        self._log(operation, user=self.env.uid)
        registry, uid, company, order_id = self.env.registry, self.env.uid, self.env.company.id, self.id
        token = self._reservation_signature()

        @self.env.cr.postcommit.add
        def submit():
            try:
                with registry.cursor() as cr:
                    env = api.Environment(cr, uid, {'allowed_company_ids': [company]})
                    env[ORDER].browse(order_id)._send_reservation(token)
            except Exception:
                _logger.warning('Reservation requires reconciliation on order %d', order_id)

        return self._open()

    def _send_reservation(self, token):
        """Only the committed change callback may send. Reconciliation is GET-only."""
        self._lock()
        if (not self.reservation_action or self.state not in ('quoted', 'changed')
                or self._reservation_signature() != token):
            return
        try:
            settings, _account = self._reservation_settings(change=True)
            if self.reservation_action == 'reserve':
                if self.quoted_until <= fields.Datetime.now():
                    raise UserError(REVIEW)
                path = 'number_reservations'
                body = {'customer_reference': self.reservation_ref,
                        'phone_numbers': [{'phone_number': n.phone} for n in self.line_ids]}
            else:
                if (self._read_reservation(settings) != self.reservation_snapshot
                        or outcome(self.reservation_snapshot, fields.Datetime.now() + MARGIN)[0] != 'active'):
                    raise UserError(REVIEW)
                path = 'number_reservations/%s/actions/extend' % self.reservation_sid
                body = None
        except UserError:
            # A failed preflight cannot have created or extended a hold.
            if self.reservation_action == 'reserve':
                self._change(reservation_ref=False, reservation_action=False, reservation_installation=False,
                             reservation_requested=False)
                self._invalidate_quote()
            else:
                self._change(reservation_action=False)
                self._log('note', user=self.env.uid, note='Reservation extension not sent.')
            return
        try:
            response = settings._telnyx_api_request('POST', path, payload=body, timeout=12)
            self._record_reservation(self._reservation_receipt(
                response.get('data') if not has_errors(response) else None))
        except UserError:
            self._log('unclear_hold', user=self.env.uid)
