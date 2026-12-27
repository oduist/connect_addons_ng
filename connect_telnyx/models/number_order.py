"""Administrator-only DID quotes, submission and reconciliation."""
from odoo.addons.connect.compat import check_access
from datetime import timedelta
from decimal import Decimal
import logging
import re
from urllib.parse import quote
from uuid import uuid4

from odoo import api, fields, models, release
from odoo.exceptions import AccessError, UserError, ValidationError
if release.version_info[0] >= 19:
    from odoo.models import Constraint

from .number_catalog import FEATURES, NUMBER, TYPES, money
from .queue_agent import SIGNED_DOMAIN
from .utils import complete_page, has_errors

_logger = logging.getLogger(__name__)
ORDER = 'connect.telnyx.number.order'
LINE = ORDER + '.line'
EVENT = ORDER + '.event'
INTERNAL = object()
POLL = ('sending', 'review', 'submitted', 'partial', 'requirements')
FINAL = ('succeeded', 'failed', 'canceled')
MAX_CHECKS = 72
NOTIFICATION_IDS = {
    'number_order.complete': 'id',
    'advanced_order.status_update': 'order_id',
    'advanced_order.new_comment': 'advanced_order_id',
}
# Telnyx cancels an order in the portal or after its requirements deadline.
# Both number order statuses mean that Telnyx will not deliver the numbers.
# They appear on the order and on its numbers.
UNDELIVERED = ('cancelled', 'deleted')
REF = re.compile(r'[0-9a-zA-Z_-]{1,100}')
STATES = [
    ('quoted', 'Awaiting confirmation'), ('changed', 'Quote needs review'),
    ('confirmed', 'Confirmed'), ('sending', 'Submission started'),
    ('review', 'Check carrier result'), ('submitted', 'Pending at Telnyx'),
    ('requirements', 'Requirements pending'), ('partial', 'Partial fulfillment'),
    ('succeeded', 'Completed'), ('failed', 'Failed'), ('canceled', 'Canceled'),
]
EVENTS = [
    ('quoted', 'Quote saved'), ('requested', 'Special request saved'),
    ('changed', 'Price, balance or availability changed'),
    ('confirmed', 'Confirmed by administrator'), ('canceled', 'Canceled before submission'),
    ('sending', 'Submission claimed'), ('review', 'Uncertain result, check carrier'),
    ('submitted', 'Accepted by carrier'), ('requirements', 'Requirements pending'),
    ('partial', 'Partial fulfillment'), ('succeeded', 'Completed'), ('failed', 'Failed'),
    ('callback', 'Signed status notification'), ('checked', 'Reconciled with carrier'),
    ('comment_notice', 'New comment in Mission Control'),
    ('comment_attempt', 'Reply submission started'), ('comment_sent', 'Reply accepted by Telnyx'),
    ('comment_review', 'Reply delivery checked in Mission Control'),
    ('requirements_loaded', 'Country requirements checked'), ('proof', 'Supporting item registered'),
    ('group', 'Requirement group sent'), ('preapproval', 'Pre-approval requested'),
    ('correction', 'Correction requested'), ('group_status', 'Requirement group checked'),
    ('attached', 'Requirement group linked'), ('identity', 'Identity check requested'),
    ('purged', 'Local inputs erased'),
    ('release', 'Release requested'), ('import', 'Active number linked'),
    ('route', 'Carrier routing applied'), ('caller', 'Default caller ID selected'),
    ('note', 'Case note'), ('reply', 'Carrier comment'),
    ('hold', 'Waiting for carrier inventory'), ('exception', 'Carrier needs attention'),
    ('ordered', 'Checking linked orders'),
    ('reserve', 'Carrier reservation requested'), ('extend', 'Reservation extension requested'),
    ('reserved', 'Reservation checked'), ('unclear_hold', 'Review the reservation in Telnyx'),
]


def _internal(env):
    if env.context.get('telnyx_order_internal') is not INTERNAL:
        raise AccessError('Use the number order actions to change this record.')


def _order_rows(data, order):
    """Validate the entire response before changing any number or reservation."""
    phones = data.get('phone_numbers', [])
    if not isinstance(phones, list):
        return None
    count = data.get('phone_numbers_count', len(phones))
    if type(count) is not int or count != len(phones) or count > order.quantity:
        return None
    rows = {}
    items = set()
    for row in phones:
        if has_errors(row):
            return None
        phone = row.get('phone_number')
        item = row.get('id')
        suborder = row.get('sub_number_order_id')
        requirements = row.get('requirements_status')
        # These numbers are not in the account, so they settle as a failure.
        status = 'failure' if row.get('status') in UNDELIVERED else row.get('status')
        if (not isinstance(phone, str) or not NUMBER.fullmatch(phone) or phone in rows
                or not isinstance(item, str) or not REF.fullmatch(item) or item in items
                or status not in ('success', 'failure', 'pending')
                or row.get('phone_number_type', order.kind) != order.kind
                or row.get('country_iso_alpha2', order.country) != order.country
                or row.get('country_code', order.country) != order.country
                or (suborder is not None and (not isinstance(suborder, str) or not REF.fullmatch(suborder)))
                or (requirements is not None and (not isinstance(requirements, str) or not REF.fullmatch(requirements)))):
            return None
        rows[phone] = dict(row, status=status)
        items.add(item)
    return rows


class OrderLine(models.Model):
    _name = LINE
    _description = 'Telnyx number order item'
    _rec_name = 'phone'
    _order = 'phone'

    order_id = fields.Many2one(ORDER, required=True, index=True, ondelete='cascade')
    company_id = fields.Many2one(related='order_id.company_id', store=True, index=True)
    phone = fields.Char(required=True, index=True)
    features = fields.Char()
    currency = fields.Char()
    upfront = fields.Char(string='One-time charge')
    monthly = fields.Char(string='Monthly charge')
    carrier_id = fields.Char()
    carrier_status = fields.Char()
    requirement_status = fields.Char()
    suborder_id = fields.Char(readonly=True)
    linked_order_id = fields.Char(string='Linked number order', readonly=True)
    reserved_phone = fields.Char(index=True, copy=False)
    number_id = fields.Many2one('connect.telnyx.number', ondelete='set null', copy=False)

    if release.version_info[0] >= 19:
        _reserve_once = Constraint('UNIQUE(reserved_phone)', 'This number is already being ordered.')
    else:
        _sql_constraints = [('reserve_once', 'UNIQUE(reserved_phone)', 'This number is already being ordered.')]

    @api.model_create_multi
    def create(self, vals_list):
        _internal(self.env)
        return super().create(vals_list)

    def write(self, vals):
        _internal(self.env)
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _no_manual_delete(self):
        _internal(self.env)


class OrderEvent(models.Model):
    _name = EVENT
    _description = 'Telnyx number order history'
    _rec_name = 'kind'
    _order = 'id desc'

    order_id = fields.Many2one(ORDER, required=True, ondelete='cascade', index=True)
    company_id = fields.Many2one(related='order_id.company_id', store=True, index=True)
    kind = fields.Selection(EVENTS, required=True, readonly=True)
    provider_event = fields.Char(index=True, readonly=True)
    note = fields.Text(readonly=True)
    user_id = fields.Many2one('res.users', readonly=True, ondelete='set null')

    if release.version_info[0] >= 19:
        _one_event = Constraint('UNIQUE(provider_event)', 'This notification was already received.')
    else:
        _sql_constraints = [('one_event', 'UNIQUE(provider_event)', 'This notification was already received.')]

    @api.model_create_multi
    def create(self, vals_list):
        _internal(self.env)
        return super().create(vals_list)

    def write(self, vals):
        raise AccessError('Order history is immutable.')

    @api.ondelete(at_uninstall=False)
    def _no_manual_delete(self):
        raise AccessError('Keep the order history.')


class NumberOrder(models.Model):
    _name = ORDER
    _description = 'Telnyx number order'
    _rec_name = 'reference'
    _order = 'id desc'

    company_id = fields.Many2one('res.company', required=True, readonly=True, index=True, ondelete='restrict')
    reference = fields.Char(required=True, readonly=True, index=True, copy=False)
    mode = fields.Selection([('purchase', 'Order'), ('special', 'Special request'),
                             ('release', 'Release')], required=True, readonly=True)
    country = fields.Char(required=True, readonly=True)
    kind = fields.Selection(TYPES, string='Number type', readonly=True, required=True)
    state = fields.Selection(STATES, required=True, readonly=True, copy=False, index=True)
    line_ids = fields.One2many(LINE, 'order_id', string='Numbers', readonly=True)
    event_ids = fields.One2many(EVENT, 'order_id', string='History', readonly=True)
    quantity = fields.Integer(required=True, readonly=True)
    area = fields.Char(readonly=True)
    requested_features = fields.Char(readonly=True)
    comments = fields.Char(string='Request details', readonly=True, size=255)
    currency = fields.Char(readonly=True)
    upfront = fields.Char(string='Total one-time charge', readonly=True)
    monthly = fields.Char(string='Total monthly charge', readonly=True)
    quoted_until = fields.Datetime(readonly=True, copy=False)
    confirmed_at = fields.Datetime(readonly=True, copy=False)
    confirmed_by = fields.Many2one('res.users', readonly=True, copy=False)
    confirmed_installation = fields.Char(readonly=True, copy=False)
    customer_account = fields.Char(readonly=True, copy=False)
    carrier_id = fields.Char(readonly=True, index=True, copy=False)
    carrier_status = fields.Char(readonly=True, copy=False)
    next_check = fields.Datetime(readonly=True, copy=False, index=True)
    checks = fields.Integer(readonly=True, copy=False)
    checks_paused = fields.Boolean(compute='_compute_checks_paused')
    confirmation = fields.Char(string='Type to confirm', copy=False)
    case_note = fields.Text(string='New case note', copy=False)
    challenge = fields.Char(readonly=True, copy=False)
    operations_enabled = fields.Boolean(compute='_compute_operations_enabled')

    if release.version_info[0] >= 19:
        _one_reference = Constraint('UNIQUE(reference)', 'The order reference must be unique.')
    else:
        _sql_constraints = [('one_reference', 'UNIQUE(reference)', 'The order reference must be unique.')]

    @api.model_create_multi
    def create(self, vals_list):
        _internal(self.env)
        return super().create(vals_list)

    def write(self, vals):
        if set(vals) - {'case_note', 'confirmation'}:
            _internal(self.env)
        else:
            # The form saves a note together with the typed confirmation.
            if 'case_note' in vals and (any(order.mode != 'special' for order in self)
                                        or len(vals['case_note'] or '') > 500):
                raise UserError('Keep special request notes within 500 characters.')
            if 'confirmation' in vals and any(order.state != 'quoted' for order in self):
                raise UserError('This quote cannot be edited.')
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _no_manual_delete(self):
        raise AccessError('Keep the order and its history. Cancel an unsubmitted request instead.')

    def _compute_operations_enabled(self):
        settings = self.env['connect.settings']
        enabled = settings._telnyx_binding_state() == 'ready' and settings.get_param('telnyx_allow_orders')
        for order in self:
            order.operations_enabled = enabled

    @api.depends('next_check', 'checks', 'state')
    def _compute_checks_paused(self):
        for order in self:
            order.checks_paused = bool(order.state in POLL and order.next_check and order.checks >= MAX_CHECKS)

    def _log(self, kind, event_id=False, user=False, note=False):
        self.ensure_one()
        self.env[EVENT].with_context(telnyx_order_internal=INTERNAL).create({
            'order_id': self.id, 'kind': kind, 'provider_event': event_id, 'user_id': user, 'note': note})

    def action_add_note(self):
        self._lock()
        if self.mode != 'special' or not (self.case_note or '').strip():
            raise UserError('Enter a follow-up note on a special request.')
        self._log('note', user=self.env.uid, note=self.case_note.strip())
        self._change(case_note=False)
        return self._open()

    def _change(self, **vals):
        return self.with_context(telnyx_order_internal=INTERNAL).write(vals)

    def _lock(self):
        self.ensure_one()
        self.env['connect.settings']._telnyx_require_admin()
        check_access(self, 'write')
        self.flush_recordset()
        self.env.cr.execute('SELECT id FROM connect_telnyx_number_order WHERE id=%s FOR UPDATE', [self.id])
        self.invalidate_recordset()
        if self.company_id not in self.env.companies and not self.env.su:
            raise AccessError('Activate the company for this order.')

    def _allow_paid(self):
        settings = self.env['connect.settings']
        settings._telnyx_require_admin()
        settings._telnyx_check_binding()
        if not settings.get_param('telnyx_allow_orders'):
            raise UserError('Paid number operations are disabled in Telnyx settings.')
        account = settings._telnyx_identity()
        if self.customer_account and account != self.customer_account:
            raise UserError('This request belongs to a different Telnyx account.')
        return settings, account

    @staticmethod
    def _quote_values(offers):
        return {
            'currency': offers[0]['currency'],
            'upfront': money(sum(Decimal(item['upfront']) for item in offers)),
            'monthly': money(sum(Decimal(item['monthly']) for item in offers)),
            'line_ids': [(0, 0, {
                'phone': item['phone'], 'currency': item['currency'],
                'upfront': item['upfront'], 'monthly': item['monthly'],
                'features': ', '.join(item['features']),
            }) for item in offers],
        }

    @api.model
    def _new_order(self, mode, country, kind, quantity, vals):
        self.env['connect.settings']._catalog_location(country, kind)
        reference = 'odoo-' + uuid4().hex
        rec = self.with_context({}, allowed_company_ids=self.env.companies.ids,
                                telnyx_order_internal=INTERNAL).create(dict(
            vals, reference=reference, mode=mode, state='quoted', country=country, kind=kind,
            company_id=self.env.company.id, quantity=quantity,
            quoted_until=fields.Datetime.now() + timedelta(minutes=15),
            challenge=('BUY ' if mode == 'purchase' else 'REQUEST ') + reference[-8:].upper(),
        )).with_env(self.env)
        rec._log({'purchase': 'quoted', 'special': 'requested', 'release': 'release'}[mode], user=self.env.uid)
        return rec

    def _open(self):
        self.ensure_one()
        return {'type': 'ir.actions.act_window', 'name': self.reference, 'res_model': ORDER,
                'views': [(False, 'form')], 'res_id': self.id, 'target': 'current'}

    @api.model
    def create_cart(self, country, kind, numbers):
        offers = self.env['connect.settings']._catalog_exact(country, kind, numbers)
        return self._new_order('purchase', country, kind, len(offers), self._quote_values(offers))._open()

    @api.model
    def create_request(self, country, kind, quantity, area='', features=None, comments=''):
        self.env['connect.settings']._catalog_location(country, kind)
        if (type(quantity) is not int or not 1 <= quantity <= 100
                or not isinstance(area, str) or not re.fullmatch('[0-9]{0,12}', area)
                or not isinstance(features or [], list) or not all(f in FEATURES for f in features or [])
                or not isinstance(comments, str) or len(comments) > 255):
            raise ValidationError('Use 1–100 numbers, a numeric area code and a short description.')
        return self._new_order('special', country, kind, quantity, {
            'area': area, 'requested_features': ', '.join(sorted(set(features or []))),
            'comments': comments,
        })._open()

    def action_refresh_quote(self):
        self._lock()
        if self.mode == 'release' or self.state not in ('quoted', 'changed'):
            raise UserError('Only an unconfirmed request can be refreshed.')
        values = {}
        if self.mode == 'purchase':
            settings = self.env['connect.settings']
            if self.reservation_ref:
                self._reservation_settings()
            if self.reservation_ref and not self._check_held(settings):
                raise UserError('Verify the reservation first. For an expired hold start a new quote.')
            offers = settings._catalog_exact(self.country, self.kind, self.line_ids.mapped('phone'),
                                              reservation='held' if self.reservation_ref else None)
            values = self._quote_values(offers)
            # Keep each line and its local lock while refreshing prices.
            ids = {line.phone: line.id for line in self.line_ids}
            values['line_ids'] = [(1, ids[item['phone']], item) for _, _, item in values['line_ids']]
        self._change(**values, state='quoted', quoted_until=fields.Datetime.now() + timedelta(minutes=15),
                     challenge=('BUY ' if self.mode == 'purchase' else 'REQUEST ') + uuid4().hex[:8].upper(),
                     confirmation=False, confirmed_installation=False)
        self._log('quoted', user=self.env.uid)
        return self._open()

    def _quote_matches(self, settings):
        if not self.quoted_until or self.quoted_until <= fields.Datetime.now():
            return False
        if self.mode == 'special':
            return True
        if self.mode == 'release':
            return self._release_matches(settings)
        if self.reservation_ref and not self._check_held(settings):
            return False
        offers = settings._catalog_exact(self.country, self.kind, self.line_ids.mapped('phone'),
                                         reservation='held' if self.reservation_ref else None)
        if not self._match_offers(offers):
            return False
        balance = settings._catalog_balance()
        available = balance['available'] if balance['available'] is not False else balance['amount']
        return (balance['currency'] == self.currency and available is not False
                and Decimal(available) >= Decimal(self.upfront))

    def _invalidate_quote(self):
        self._change(state='changed', confirmation=False, confirmed_installation=False, next_check=False)
        self._drop_available_locks()
        self._log('changed')

    def action_confirm(self):
        self._lock()
        if self.state != 'quoted' or not self.confirmation or self.confirmation.strip() != self.challenge:
            raise UserError('Enter the exact confirmation shown for this quote.')
        settings, account = self._allow_paid()
        self._check_requirements(settings)
        if not self._quote_matches(settings):
            self._invalidate_quote()
            return self._open()
        self._claim_numbers()
        self._change(state='confirmed', confirmation=False, confirmed_by=self.env.uid, customer_account=account,
                     confirmed_installation=settings._telnyx_installation_key(), confirmed_at=fields.Datetime.now())
        self._log('confirmed', user=self.env.uid)
        return self._open()

    def action_cancel(self):
        self._lock()
        if self.state not in ('quoted', 'changed', 'confirmed'):
            raise UserError('Only an order that has not been submitted can be canceled here.')
        self._change(state='canceled', confirmation=False)
        self._drop_available_locks()
        self._log('canceled', user=self.env.uid)

    def _claim(self):
        self._lock()
        if self.state != 'confirmed':
            return False
        settings = self.env['connect.settings']
        if (self.confirmed_installation != settings._telnyx_installation_key()
                or settings._telnyx_binding_state() != 'ready' or not settings.get_param('telnyx_allow_orders')):
            self._invalidate_quote()
            return False
        try:
            self._allow_paid()
            self._check_requirements(settings)
            same = self._quote_matches(settings)
        except (UserError, KeyError, TypeError, ValueError, AttributeError):
            # Malformed carrier data must not stop the queue on this order.
            same = False
        if not same:
            self._invalidate_quote()
            return False
        self._change(state='sending', next_check=fields.Datetime.now() + timedelta(minutes=3))
        self._log('sending')
        return True

    def _submission(self):
        if self.mode == 'special':
            values = {'country_code': self.country, 'phone_number_type': self.kind, 'quantity': self.quantity,
                      'customer_reference': self.reference}
            if self.comments:
                values['comments'] = self.comments
            if self.area:
                values['area_code'] = self.area
            if self.requested_features:
                values['features'] = self.requested_features.split(', ')
            if self.group_ref:
                values['requirement_group_id'] = self.group_ref
            return 'advanced_orders', values
        group = {'requirement_group_id': self.group_ref} if self.group_ref else {}
        return 'number_orders', {'customer_reference': self.reference,
                                 'phone_numbers': [dict(group, phone_number=n.phone) for n in self.line_ids]}

    def _send_claimed(self):
        """Only the worker that committed the claim calls this method once."""
        self._lock()
        if self.state != 'sending':
            return
        try:
            settings, _account = self._allow_paid()
            if (self.confirmed_installation != settings._telnyx_installation_key()
                    or (self.reservation_ref and not self._check_held(settings))):
                self._invalidate_quote()
                return
            if self.mode == 'release':
                if not self._release_matches(settings):
                    self._invalidate_quote()
                    return
            else:
                path, payload = self._submission()
            # Reservation and release checks may outlast the quote.
            if fields.Datetime.now() >= self.quoted_until:
                self._invalidate_quote()
                return
        except (UserError, KeyError, TypeError, ValueError, AttributeError):
            # No paid request was attempted. There is nothing to reconcile.
            self._invalidate_quote()
            return
        try:
            if self.mode == 'release':
                response = settings._telnyx_api_request('DELETE', 'phone_numbers/' + self.carrier_id, timeout=18)
            else:
                response = settings._telnyx_api_request('POST', path, payload=payload, timeout=18)
            result = response.get('data', response)
            if has_errors(response):
                return self._mark_review()
            if not self._apply_result(result):
                self._mark_review()
        except (UserError, KeyError, TypeError, ValueError, AttributeError):
            # The carrier could have charged the account before an interruption.
            self._mark_review()

    def _mark_review(self):
        if self.state != 'review':
            self._log('review')
        self._change(state='review', next_check=fields.Datetime.now() + timedelta(minutes=2))

    def _apply_result(self, data, *, collecting=False):
        if has_errors(data):
            return False
        if self.mode == 'release':
            return self._apply_release(data)
        if (not isinstance(data, dict) or not isinstance(data.get('id'), str) or not REF.fullmatch(data['id'])
                or (self.carrier_id and self.carrier_id != data['id'])
                or data.get('customer_reference') != self.reference):
            return False
        status = data.get('status')
        if self.mode == 'special':
            if (status not in ('pending', 'processing', 'hold', 'exception', 'ordered',
                               'rejected', 'failed', 'canceled')
                    or data.get('quantity', self.quantity) != self.quantity
                    or data.get('country_code', self.country) != self.country
                    or data.get('phone_number_type', self.kind) != self.kind
                    or (self.child_refs and status != 'ordered')):
                return False
            if status == 'ordered' and not self._link_special_orders(data):
                return False
            state = 'failed' if status in ('rejected', 'failed', 'canceled') else 'submitted'
            if status == 'ordered' and self.line_ids.filtered(lambda line: line.carrier_status == 'success'):
                state = 'partial'
            if status != self.carrier_status and status in ('hold', 'exception', 'ordered'):
                self._log(status)
            comment = data.get('comments')
            if (isinstance(comment, str) and comment.strip() and comment != self.comments
                    and comment[:255] not in self.event_ids.filtered(lambda e: e.kind == 'reply').mapped('note')):
                self._log('reply', note=comment[:255])
            if collecting:
                # The child pass computes the final state and next check once.
                return True
        else:
            if status not in ('pending', 'success', 'failure', *UNDELIVERED):
                return False
            rows = _order_rows(data, self)
            known = {line.carrier_id: line.phone for line in self.line_ids if line.carrier_id}
            if (rows is None or not set(rows).issubset(self.line_ids.mapped('phone'))
                    or any(known.get(item['id'], phone) != phone for phone, item in rows.items())
                    or any(line.carrier_id and line.phone in rows and rows[line.phone]['id'] != line.carrier_id
                           for line in self.line_ids)):
                return False
            for line in self.line_ids:
                item = rows.get(line.phone)
                if not item:
                    # A batch failure cannot settle an omitted number or release its lock.
                    if not line.carrier_status:
                        line.with_context(telnyx_order_internal=INTERNAL).write({'carrier_status': 'pending'})
                    continue
                outcome = item['status']
                if line.carrier_status in ('success', 'failure') and outcome != line.carrier_status:
                    continue
                values = {'carrier_status': outcome, 'carrier_id': item.get('id') or line.carrier_id,
                          'suborder_id': item.get('sub_number_order_id') or line.suborder_id,
                          'requirement_status': item.get('requirements_status') or False}
                if outcome == 'failure':
                    values['reserved_phone'] = False
                line.with_context(telnyx_order_internal=INTERNAL).write(values)
            statuses = set(self.line_ids.mapped('carrier_status'))
            if statuses == {'success'}:
                state = 'succeeded'
            elif statuses == {'failure'}:
                state = 'failed'
            elif len(statuses) > 1:
                state = 'partial'
            elif data.get('requirements_met') is False:
                state = 'requirements'
            else:
                state = 'submitted'
        if state != self.state:
            self._log(state)
        else:
            self._log('checked')
        done = state in FINAL or (self.mode == 'purchase' and state == 'partial'
                                  and 'pending' not in self.line_ids.mapped('carrier_status'))
        delay = 360 if status == 'hold' else 15
        if status == 'ordered' and self.child_refs:
            delay = 0
        self._change(carrier_id=data['id'], carrier_status=status, state=state,
                     next_check=False if done else fields.Datetime.now() + timedelta(minutes=delay))
        return True

    def _lookup(self, settings):
        if self.mode == 'release':
            return self._lookup_release(settings)
        path = 'advanced_orders' if self.mode == 'special' else 'number_orders'
        if self.carrier_id:
            response = settings._telnyx_api_request('GET', path + '/' + quote(self.carrier_id, safe=''))
            return False if has_errors(response) else response.get('data', response)
        params = {} if self.mode == 'special' else {'filter[customer_reference]': self.reference}
        response = settings._telnyx_api_request('GET', path, params=params)
        rows = response.get('data')
        if has_errors(response) or not isinstance(rows, list):
            return False
        if not complete_page(response, rows):
            if self.mode != 'special':
                return False
            # Advanced orders are listed without a reference filter. Verify
            # uniqueness across the whole inventory after a lost POST result.
            rows = settings._telnyx_inventory(path).values()
        matches = [r for r in rows if r.get('customer_reference') == self.reference]
        return matches[0] if len(matches) == 1 else False

    def action_reconcile(self):
        self._lock()
        if self.state == 'partial' and not self.next_check:
            # A manual refresh cannot reopen a settled mixed order on a timeout.
            return self._open()
        if self.state not in POLL:
            raise UserError('Only submitted or uncertain orders can be reconciled.')
        settings = self.env['connect.settings']
        settings._telnyx_check_binding()
        if self.customer_account != settings._telnyx_identity():
            raise UserError('Review the account before checking this order.')
        try:
            with self.env.cr.savepoint():
                if self.mode == 'special' and self.carrier_status == 'ordered' and self.child_refs:
                    self._collect_linked_orders(settings)
                elif not self._apply_result(self._lookup(settings)):
                    self._mark_review()
        except (UserError, TypeError, KeyError, ValueError, AttributeError):
            self._mark_review()
        self._change(checks=self.checks + 1)
        return self._open()

    def action_resume_checks(self):
        self._lock()
        if not self.checks_paused:
            raise UserError('Only paused status checks can be resumed.')
        self._carrier_settings()
        self._change(checks=0, next_check=fields.Datetime.now())
        return self._open()

    @api.model
    def _on_order_notification(self, event):
        if (self.env.context.get('telnyx_signed_domain') is not SIGNED_DOMAIN
                or self.env.uid != self.env.ref('connect.user_connect_webhook').id):
            return
        data = event.get('data') if isinstance(event, dict) else None
        if not isinstance(data, dict):
            return
        payload = data.get('payload') or {}
        kind = data.get('event_type')
        if (not isinstance(kind, str) or kind not in NOTIFICATION_IDS or not isinstance(payload, dict)
                or not isinstance(data.get('id'), str) or not REF.fullmatch(data['id'])):
            return
        carrier_id = payload.get(NOTIFICATION_IDS[kind])
        if not isinstance(carrier_id, str) or not REF.fullmatch(carrier_id):
            return
        comment = kind == 'advanced_order.new_comment'
        if kind == 'number_order.complete':
            order = self.sudo().search([
                ('carrier_id', '=', carrier_id), ('mode', '=', 'purchase'), ('state', 'in', POLL)], limit=2)
            if not order:
                order = self.sudo().search([
                    ('mode', '=', 'special'), ('carrier_status', '=', 'ordered'),
                    ('state', 'in', POLL)]).filtered(lambda item: carrier_id in (item.child_refs or []))
        else:
            order = self.sudo().search([
                ('mode', '=', 'special'), ('carrier_id', '=', carrier_id),
                ('state', 'in', POLL + FINAL if comment else POLL)], limit=2)
        if len(order) != 1:
            return
        order._lock()
        if order.env[EVENT].search_count([('provider_event', '=', data['id'])], limit=1):
            return
        if comment:
            order._log('comment_notice', event_id=data['id'])
        elif order.state in POLL and (order.state != 'partial' or order.next_check):
            order._log('callback', event_id=data['id'])
            order._change(next_check=fields.Datetime.now(), checks=0)

    @api.model
    def _process_number_orders(self):
        """Claim in an independent transaction. No recovery path repeats a POST."""
        settings = self.env['connect.settings'].sudo()
        if settings._telnyx_binding_state() != 'ready':
            return
        for _ in range(3):
            with self.env.registry.cursor() as cr:
                worker = api.Environment(cr, self.env.uid, {})[ORDER].sudo()
                cr.execute("""SELECT id FROM connect_telnyx_number_order WHERE state='confirmed'
                              ORDER BY id LIMIT 1 FOR UPDATE SKIP LOCKED""")
                row = cr.fetchone()
                if not row:
                    break
                claimed = worker.browse(row[0])._claim()
            if claimed:
                try:
                    with self.env.registry.cursor() as cr:
                        api.Environment(cr, self.env.uid, {})[ORDER].sudo().browse(row[0])._send_claimed()
                except Exception:
                    _logger.error('Telnyx submission interrupted for order %s. Reconciliation required.', row[0])
        pending = self.sudo().search([
            ('state', 'in', POLL), ('next_check', '!=', False), ('checks', '<', MAX_CHECKS),
            ('next_check', '<=', fields.Datetime.now())], limit=10)
        for order in pending:
            try:
                with self.env.cr.savepoint():
                    order.action_reconcile()
            except UserError:
                _logger.warning('Unable to verify Telnyx order %s', order.id)
