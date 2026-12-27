"""One administrator-managed, company-scoped non-cancelled Telnyx port-in per phone number."""
from odoo.addons.connect import compat
from datetime import datetime, timezone
import hashlib
import json
import re
from uuid import uuid4

from odoo import api, fields, models, release
from odoo.exceptions import AccessError, UserError, ValidationError
if release.version_info[0] >= 19:
    from odoo.models import Constraint

from .number_catalog import NUMBER
from .order_requirement import _identifier, _request
from .utils import complete_page, has_errors

PORT = 'connect.telnyx.port'
EVENT = PORT + '.event'
INTERNAL = object()
REMOTE_STATES = [
    ('draft', 'Carrier draft'), ('in-process', 'Processing'), ('submitted', 'Submitted'),
    ('exception', 'Needs correction'), ('foc-date-confirmed', 'Cutover confirmed'),
    ('activation-in-progress', 'Activating'), ('ported', 'Ported'),
    ('cancel-pending', 'Cancellation pending'), ('cancelled', 'Cancelled'),
]
TERMINAL = {'ported', 'cancelled'}
INVALID = 'Telnyx did not return one matching port order. Check the number and order ID in Mission Control.'
MANAGED = 'Use the porting actions to change carrier data.'
ROUTES = [('missing', 'Review inventory'), ('carrier', 'Review carrier connection'),
          ('local', 'Review local routing'), ('ready', 'Voice route matches')]


def _instant(value):
    if not value:
        return False
    try:
        when = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if when.tzinfo:
            return when.astimezone(timezone.utc).replace(tzinfo=None, microsecond=0)
    except (ValueError, TypeError, AttributeError, OverflowError):
        pass
    raise UserError('Telnyx returned an invalid porting timestamp.')


def _matches(phone, value):
    # The portability endpoint returns E.164. Some order responses omit the plus.
    return isinstance(value, str) and value in (phone, phone[1:])


def _clean(value, size=240):
    return ' '.join(value.split())[:size] if isinstance(value, str) else ''


def _issues(details):
    if not isinstance(details, list):
        raise UserError(INVALID)
    rows = []
    for item in details[:30]:
        if not isinstance(item, dict):
            continue
        fix = item.get('remediation') or {}
        hint = _clean(fix.get('action'), 50) if isinstance(fix, dict) else ''
        code = _clean(item.get('code'), 64)
        if not re.fullmatch('[A-Z_]{1,64}', code):
            code = 'OTHER'
        text = [code.replace('_', ' ').capitalize()]
        if hint in ('update_order_fields', 'upload_document', 'create_orders', 'assign_foc_datetime',
                    'wait', 'external_action', 'contact_support'):
            text.append(hint.replace('_', ' '))
            if hint == 'upload_document' and fix.get('required_document') in ('loa', 'invoice'):
                text.append(fix['required_document'].upper())
        rows.append(' · '.join(text))
    return '\n'.join(rows) or False


def _document_refs(order):
    docs = order.get('documents') or {}
    if not isinstance(docs, dict):
        raise UserError(INVALID)
    return {key: _identifier(docs[key]) if docs.get(key) else False for key in ('loa', 'invoice')}


class PortEvent(models.Model):
    _name = EVENT
    _description = 'Telnyx porting milestone'
    _order = 'id desc'

    port_id = fields.Many2one(PORT, required=True, index=True, ondelete='cascade')
    company_id = fields.Many2one(related='port_id.company_id', store=True, index=True)
    label = fields.Char(required=True, string='Event')
    state = fields.Selection(REMOTE_STATES, string='Carrier status')
    confirmed_at = fields.Datetime(string='Confirmed cutover')

    @api.model_create_multi
    def create(self, vals_list):
        if self.env.context.get('port_event') is not INTERNAL:
            raise AccessError(MANAGED)
        return super().create(vals_list)

    def write(self, vals):
        raise AccessError(MANAGED)

    @api.ondelete(at_uninstall=False)
    def _no_manual_delete(self):
        raise AccessError(MANAGED)


class Port(models.Model):
    _name = PORT
    _description = 'Telnyx number port-in'
    _rec_name = 'phone'
    _order = 'write_date desc, id desc'

    phone = fields.Char('Phone number', required=True, index=True, copy=False)
    # Cancelled orders keep their carrier ID and audit trail, but release the number.
    reserved_phone = fields.Char(compute='_compute_reserved_phone', store=True)
    company_id = fields.Many2one('res.company', required=True, readonly=True, index=True,
                                default=lambda self: self.env.company, ondelete='restrict')
    reference = fields.Char('Case reference', required=True, index=True, readonly=True, copy=False)
    account = fields.Char(readonly=True, copy=False)
    available = fields.Selection([('yes', 'Portable'), ('no', 'Not portable')],
                                 string='Portability', readonly=True, copy=False)
    fast = fields.Boolean('FastPort eligible', readonly=True, copy=False)
    reason = fields.Char('Reason', readonly=True, copy=False)
    checked = fields.Datetime('Portability checked', readonly=True, copy=False)
    lookup_sid = fields.Char('Existing order ID', copy=False)
    carrier_id = fields.Char('Telnyx order ID', readonly=True, index=True, copy=False)
    state = fields.Selection(REMOTE_STATES, readonly=True, index=True, copy=False, string='Carrier status')
    updated = fields.Datetime('Carrier updated', readonly=True, copy=False)
    refreshed = fields.Datetime('Last refresh', readonly=True, copy=False)
    requested_at = fields.Datetime('Requested cutover', readonly=True, copy=False)
    confirmed_at = fields.Datetime('Confirmed cutover', readonly=True, copy=False)
    issues = fields.Text('Corrections', readonly=True, copy=False)
    requirements_met = fields.Boolean('Requirements met', readonly=True, copy=False)
    missing = fields.Integer('Open requirements', readonly=True, copy=False)
    loa_ref = fields.Char('Authorization document', readonly=True, copy=False)
    invoice_ref = fields.Char('Invoice document', readonly=True, copy=False)
    fingerprint = fields.Char(readonly=True, copy=False, groups='connect.group_admin')
    route = fields.Selection(ROUTES, string='Voice routing', readonly=True, copy=False)
    route_checked = fields.Datetime('Routing checked', readonly=True, copy=False)
    event_ids = fields.One2many(EVENT, 'port_id', string='History', readonly=True, copy=False)

    if release.version_info[0] >= 19:
        _one_phone = Constraint('UNIQUE(reserved_phone)', 'A porting case for this number already exists.')
        _one_order = Constraint('UNIQUE(carrier_id)', 'This port order is already being tracked.')
    else:
        _sql_constraints = [
            ('one_phone', 'UNIQUE(reserved_phone)', 'A porting case for this number already exists.'),
            ('one_order', 'UNIQUE(carrier_id)', 'This port order is already being tracked.'),
        ]

    @api.depends('phone', 'state')
    def _compute_reserved_phone(self):
        for case in self:
            case.reserved_phone = case.phone if case.state != 'cancelled' else False

    @api.model_create_multi
    def create(self, vals_list):
        self.env['connect.settings']._telnyx_require_admin()
        clean = []
        for vals in vals_list:
            if set(vals) - {'phone', 'lookup_sid', 'company_id'} or vals.get('company_id', self.env.company.id) != self.env.company.id:
                raise AccessError(MANAGED)
            phone = (vals.get('phone') or '').strip()
            if not NUMBER.fullmatch(phone):
                raise ValidationError('Enter an international phone number starting with +.')
            lookup = _identifier(vals['lookup_sid']) if vals.get('lookup_sid') else False
            clean.append({'phone': phone, 'lookup_sid': lookup, 'company_id': self.env.company.id,
                          'reference': 'port-' + uuid4().hex})
        # Client defaults must never seed a carrier state or document ID.
        return super(Port, self.with_context({k: v for k, v in self.env.context.items()
                                             if not k.startswith('default_')})).create(clean)

    def write(self, vals):
        if self.env.context.get('port_internal') is not INTERNAL:
            if set(vals) != {'lookup_sid'}:
                raise AccessError(MANAGED)
            self._lock()
            if self.carrier_id:
                raise UserError('A verified carrier order is already linked.')
            if vals['lookup_sid']:
                _identifier(vals['lookup_sid'])
        result = super().write(vals)
        if vals.get('state') == 'cancelled':
            # Free this key before a replacement can be flushed in the same transaction.
            self.flush(['reserved_phone'])
        return result

    @api.ondelete(at_uninstall=False)
    def _protect_history(self):
        if self.filtered('carrier_id'):
            raise UserError('Keep porting history for linked orders.')

    def _update(self, **vals):
        return self.with_context(port_internal=INTERNAL).write(vals)

    def _log(self, label):
        self.env[EVENT].with_context(port_event=INTERNAL).create({
            'port_id': self.id, 'label': label, 'state': self.state, 'confirmed_at': self.confirmed_at})

    def _lock(self):
        self.ensure_one()
        self.env['connect.settings']._telnyx_require_admin()
        compat.check_access(self, 'write')
        self.flush()
        self.env.cr.execute('SELECT id FROM connect_telnyx_port WHERE id=%s FOR UPDATE', [self.id])
        if not self.env.cr.fetchone():
            raise UserError('Porting case is no longer available.')
        compat.invalidate_recordset(self)
        if self.company_id != self.env.company:
            raise AccessError('Switch to the company of the porting case.')

    def _settings(self):
        self._lock()
        settings = self.env['connect.settings']
        settings._telnyx_check_binding()
        account = settings._telnyx_identity()
        if self.account and self.account != account:
            raise UserError('This case belongs to another Telnyx account.')
        if compat.search_count(self.env['connect.telnyx.number'].sudo().with_context(active_test=False), [
                ('phone_number', '=', self.phone), ('routing_company_id', '!=', False),
                ('routing_company_id', '!=', self.company_id.id)], limit=1):
            raise UserError('Review the company of the existing number before proceeding.')
        if not self.account:
            self._update(account=account)
        return settings

    def action_portability(self):
        settings = self._settings()
        if self.carrier_id:
            raise UserError('Refresh the linked order instead.')
        rows = _request(settings, 'POST', 'portability_checks', {'phone_numbers': [self.phone]})
        if (not isinstance(rows, list) or len(rows) != 1 or has_errors(rows[0])
                or not _matches(self.phone, rows[0].get('phone_number')) or type(rows[0].get('portable')) is not bool):
            raise UserError('The carrier did not verify portability for this number.')
        row = rows[0]
        self._update(available='yes' if row['portable'] else 'no',
                     fast=row['portable'] and row.get('fast_portable') is True, checked=fields.Datetime.now(),
                     reason=False if row['portable'] else _clean(row.get('not_portable_reason')))
        self._log('Portable' if row['portable'] else 'Not portable')
        return True

    def _validated(self, data, expected=False):
        if has_errors(data):
            raise UserError(INVALID)
        ident = _identifier(data.get('id'))
        numbers = data.get('phone_numbers')
        status = data.get('status')
        if ((expected and ident != expected) or (self.carrier_id and self.carrier_id != ident)
                or not isinstance(numbers, list) or len(numbers) != 1 or data.get('porting_phone_numbers_count', 1) != 1
                or has_errors(numbers[0]) or not _matches(self.phone, numbers[0].get('phone_number'))
                or numbers[0].get('porting_order_id', ident) != ident
                or has_errors(status) or not isinstance(status.get('value'), str)
                or status['value'] not in dict(REMOTE_STATES)):
            raise UserError(INVALID)
        state = status['value']
        activation = data.get('activation_settings') or {}
        requirements = data.get('requirements') or []
        if (not isinstance(activation, dict) or not isinstance(requirements, list)
                or any(not isinstance(item, dict) for item in requirements)):
            raise UserError(INVALID)
        updated = _instant(data.get('updated_at'))
        if (self.state in TERMINAL and self.state != state) or (self.updated and (not updated or updated < self.updated)):
            raise UserError('The carrier returned an older or conflicting port status.')
        docs = _document_refs(data)
        return {
            'carrier_id': ident, 'state': state, 'updated': updated,
            'requested_at': _instant(activation.get('foc_datetime_requested')),
            'confirmed_at': _instant(activation.get('foc_datetime_actual')),
            'issues': _issues(status.get('details') or []), 'requirements_met': data.get('requirements_met') is True,
            'missing': sum(1 for r in requirements if r.get('required') is not False and (
                r.get('missing') is True or r.get('requirement_status') in (
                    'requirement-info-exception', 'declined', 'rejected'))),
            'loa_ref': docs['loa'], 'invoice_ref': docs['invoice'],
            'fingerprint': hashlib.sha256(json.dumps(data, sort_keys=True, separators=(',', ':')).encode()).hexdigest(),
        }

    def _read_order(self, settings, ident):
        data = _request(settings, 'GET', 'porting_orders/' + _identifier(ident),
                        params={'include_phone_numbers': 'true'})
        return self._validated(data, ident)

    def _find_order(self, settings):
        result = _request(settings, 'GET', 'porting_orders', params={
            'filter[phone_numbers][phone_number][contains]': self.phone,
            'include_phone_numbers': 'true', 'page[size]': 50}, envelope=True)
        rows = result.get('data') if isinstance(result, dict) else None
        meta = result.get('meta') if isinstance(result, dict) else None
        if (not isinstance(rows, list) or not isinstance(meta, dict) or 'total_pages' not in meta
                or 'total_results' not in meta or not complete_page(result, rows)):
            raise UserError('Enter the exact order ID. The search did not return a single complete result.')
        # A replacement may see earlier orders in the same carrier search.
        # Ignore only cancellations independently confirmed in both histories.
        orders = [self._validated(row) for row in rows]
        cancelled = {order['carrier_id'] for order in orders if order['state'] == 'cancelled'}
        if cancelled:
            history = self.sudo().search([
                ('phone', '=', self.phone), ('account', '=', self.account),
                ('state', '=', 'cancelled'), ('carrier_id', 'in', list(cancelled))])
            archived = set(history.mapped('carrier_id'))
            orders = [order for order in orders
                      if order['state'] != 'cancelled' or order['carrier_id'] not in archived]
        if len(orders) > 1:
            raise UserError('Enter the exact order ID. The search returned several orders.')
        return orders[0]['carrier_id'] if orders else False

    def _apply(self, values):
        if not self.carrier_id and compat.search_count(self.sudo(), [('carrier_id', '=', values['carrier_id'])], limit=1):
            raise UserError('This port order is already tracked. Check the order ID.')
        changed = self.sudo().fingerprint != values['fingerprint']
        self._update(**values, refreshed=fields.Datetime.now(), lookup_sid=False)
        if changed:
            self._log('Carrier order reviewed')

    def action_refresh(self):
        settings = self._settings()
        ident = self.carrier_id or self.lookup_sid or self._find_order(settings)
        if not ident:
            return {'type': 'ir.actions.client', 'tag': 'display_notification',
                    'params': {'type': 'warning', 'message': 'No matching Telnyx port order was found.'}}
        self._apply(self._read_order(settings, ident))
        return True

    def action_check_route(self):
        settings = self._settings()
        if not self.carrier_id:
            raise UserError('Link an order first.')
        values = self._read_order(settings, self.carrier_id)
        if values['state'] != 'ported':
            raise UserError('The carrier has not confirmed completion.')
        self._apply(values)
        items = [v for v in settings._telnyx_inventory('phone_numbers').values()
                 if v.get('phone_number') == self.phone and v.get('status') == 'active']
        result = 'missing'
        if len(items) == 1:
            item = items[0]
            connection = str(item.get('connection_id') or '')
            matched = connection and compat.search_count(self.env['connect.telnyx.texml'], [
                ('sid', '=', connection), ('code_type', '=', 'model_method'),
                ('model', '=', 'connect.telnyx.number'), ('method', '=', 'route_call')], limit=2) == 1
            if matched:
                lines = self.env['connect.telnyx.number'].with_context(active_test=True).search([
                    ('phone_number', '=', self.phone)], limit=2)
                if (len(lines) == 1 and lines.routing_company_id == self.company_id
                        and lines.sid == item.get('id') and not lines.inbound_paused and not lines.released_at
                        and not lines.is_ignored and lines._voice_destination_ready(self.company_id)):
                    result = 'ready'
                else:
                    result = 'local'
            else:
                result = 'carrier'
        self._update(route=result, route_checked=fields.Datetime.now())
        self._log(dict(ROUTES)[result])
        return True
