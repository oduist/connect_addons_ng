"""Reviewed number orders with a durable one-shot external submission."""

import logging

from odoo import api, fields, models, release
from odoo.exceptions import AccessError, UserError, ValidationError
from psycopg2 import sql

from .catalog import ADMIN, REVIEW_LIFETIME, check_review, review_values
from .number_address import ADDRESS_ACTIONS, AddressPlan, address_result, address_unchanged, addresses
from .number_registration import TYPES as USER_TYPES, bundle_details, data_types, registration
from .number_inventory import TYPES, Inventory, describe
from .number_plan import ACTIONS, NumberPlan, ownership
from .port_plan import PortPlan, port_result, port_unchanged
from .porting import PORTS, PortStatus, directory, inspect_transfer, portability
from .twilio_api import account_sid, rejection, reload_form, require_admin, require_us1, valid_sid

_logger = logging.getLogger(__name__)
ORDER = 'connect.twilio.number.order'
UNIQUE = 'UNIQUE(reservation)'
DUPLICATE = 'Another order for this resource is still open. Reconcile it before making a new request.'
SEARCH = {'country_id', 'number_type', 'area_code', 'contains', 'need_voice', 'need_sms', 'need_mms',
          'need_fax', 'include_beta', 'no_address', 'in_postal_code', 'in_region', 'in_locality'}
INPUTS = SEARCH | {'operation', 'phone', 'number_sid', 'label', 'address_sid', 'bundle_sid', 'identity_sid',
                   'reference', 'acknowledge', 'address_contact_id', 'end_user_type', 'requirement_type_sid', 'evaluation_sid',
                   'port_request_sid', 'port_phone_sid', 'port_signer_id', 'port_billing_phone', 'port_bill_sid', 'port_target'}
SWITCHES = {'buy': 'twilio_buy_numbers', 'release': 'twilio_release_numbers',
            **dict.fromkeys(ADDRESS_ACTIONS, 'twilio_manage_addresses'), **dict.fromkeys(PORTS, 'twilio_manage_porting')}


class NumberOrder(models.Model):
    _name = ORDER
    _description = 'Twilio number order'
    _order = 'id desc'
    _rec_name = 'phone'

    operation = fields.Selection(list({**ACTIONS, **ADDRESS_ACTIONS, **PORTS}.items()), required=True, default='buy')
    account_sid = fields.Char('Account SID', required=True, readonly=True, copy=False,
                              default=lambda self: account_sid(self.env))
    country_id = fields.Many2one('res.country', string='Market')
    number_type = fields.Selection(list(TYPES.items()), required=True, default='local')
    area_code = fields.Char('Area code (US or Canada)', size=3)
    contains = fields.Char('Number pattern', size=16)
    in_region = fields.Char('State or region')
    in_postal_code = fields.Char('Postal code')
    in_locality = fields.Char('City or locality')
    need_voice = fields.Boolean('Voice')
    need_sms = fields.Boolean('SMS')
    need_mms = fields.Boolean('MMS')
    need_fax = fields.Boolean('Fax')
    include_beta = fields.Boolean('Include beta numbers')
    no_address = fields.Boolean('No address required')
    results = fields.Text('Search results', readonly=True, copy=False)
    phone = fields.Char('Phone number', index=True, copy=False)
    number_sid = fields.Char('Existing number SID', copy=False)
    label = fields.Char('Twilio label', size=64)
    address_sid = fields.Char('Address SID')
    address_contact_id = fields.Many2one('res.partner', 'Address source', ondelete='set null', copy=False)
    end_user_type = fields.Selection(USER_TYPES, string='Registration for')
    requirement_type_sid = fields.Char('Type SID')
    evaluation_sid = fields.Char('Evaluation SID')
    port_request_sid = fields.Char('Transfer request SID', copy=False)
    port_phone_sid = fields.Char('Transfer number SID', copy=False)
    port_recovery_sid = fields.Char('Recovered request SID', copy=False)
    port_signer_id = fields.Many2one('res.partner', 'Authorized signer', ondelete='set null', copy=False)
    port_billing_phone = fields.Char('Carrier billing phone', copy=False)
    port_bill_sid = fields.Char('Utility bill SID', copy=False)
    port_target = fields.Date('Requested port date', copy=False)
    port_pin_required = fields.Boolean('PIN required', readonly=True, copy=False)
    port_status = fields.Char('Carrier status', readonly=True, copy=False)
    bundle_sid = fields.Char('Approved bundle SID')
    identity_sid = fields.Char('Legacy identity SID')
    reference = fields.Char('Approval reference', copy=False)
    acknowledge = fields.Boolean('I checked costs, service impact and use outside Connect', copy=False)
    state = fields.Selection([('draft', 'Draft'), ('queued', 'Queued'), ('submitted', 'Submitted'),
                              ('uncertain', 'Check Twilio'), ('tracking', 'Tracking'), ('done', 'Confirmed'),
                              ('stopped', 'Stopped before submission'), ('closed', 'Not fulfilled')], default='draft', required=True,
                             readonly=True, copy=False, index=True)
    reservation = fields.Char(readonly=True, copy=False)
    request_before = fields.Char(readonly=True, copy=False)
    request_target = fields.Char(readonly=True, copy=False)
    receipt_sid = fields.Char('Confirmed resource SID', readonly=True, copy=False)
    submitted = fields.Datetime('Submission started', readonly=True, copy=False)
    checked = fields.Datetime('Last check', readonly=True, copy=False)
    result = fields.Text('Result', readonly=True, copy=False)
    review_preview = fields.Text('Review', readonly=True, copy=False)
    review_checked = fields.Datetime('Reviewed at', readonly=True, copy=False)
    review_reviewer = fields.Many2one('res.users', 'Reviewed by', readonly=True, copy=False)
    case_reference = fields.Char('Twilio support case', copy=False)
    closed_by = fields.Many2one('res.users', readonly=True, copy=False)
    review_revision = fields.Char(readonly=True, copy=False)
    blocked = fields.Boolean(readonly=True, copy=False)
    enabled = fields.Boolean(compute='_compute_enabled')

    if release.version_info[0] >= 19:
        _reservation_unique = models.Constraint(UNIQUE, DUPLICATE)
    else:
        _sql_constraints = [('reservation_unique', UNIQUE, DUPLICATE)]

    def name_get(self):
        return [(row.id, row.display_name) for row in self]

    @api.depends('operation', 'phone', 'address_sid')
    def _compute_display_name(self):
        for rec in self:
            rec.display_name = (rec.address_sid or ADDRESS_ACTIONS[rec.operation]
                                if rec.operation in ADDRESS_ACTIONS else rec.phone or PORTS.get(rec.operation) or ACTIONS.get(rec.operation, 'Number order'))

    @api.depends('operation', 'account_sid')
    def _compute_enabled(self):
        for rec in self:
            rec.enabled = rec._enabled()

    def _enabled(self):
        if self.operation in PORTS and not self.env['connect.settings'].get_param('twilio_porting'):
            return False
        key = SWITCHES.get(self.operation)
        return self.operation == 'link' or bool(key and self.env['connect.settings'].get_param(key))

    def _scope(self):
        self.ensure_one()
        require_admin(self)
        require_us1(self.env, 'Number administration')
        if not valid_sid(self.account_sid, 'AC') or account_sid(self.env) != self.account_sid:
            raise ValidationError('Select the original Twilio account to work on this order.')

    def _draft(self):
        self._scope()
        if self.state != 'draft':
            raise UserError('This number order has already been processed.')

    def _inventory(self):
        self._scope()
        return Inventory(self.env['connect.settings'].get_client(), self)

    @api.model_create_multi
    def create(self, vals_list):
        require_admin(self, 'create')
        if any(set(vals) - INPUTS for vals in vals_list):
            raise AccessError('Create a blank number order.')
        orders = super().create(vals_list)
        for rec in orders:
            rec._draft()
            if (rec.case_reference or rec.closed_by or rec.reservation or rec.receipt_sid or rec.submitted
                    or rec.port_pin_required or rec.port_recovery_sid or rec.port_status
                    or rec.request_before or rec.request_target or rec.checked or rec.result or rec.results
                    or rec.review_preview or rec.review_checked or rec.review_reviewer or rec.review_revision or rec.blocked):
                raise AccessError('The order receipt and review are set by Connect.')
        return orders

    def write(self, vals):
        require_admin(self)
        if set(vals) == {'port_recovery_sid'}:
            for rec in self:
                rec._scope()
                if (rec.operation != 'port' or rec.receipt_sid or not rec.reservation
                        or rec.state not in ('submitted', 'uncertain')):
                    raise AccessError('Select an outstanding transfer without a receipt.')
            return self._save(vals)
        if set(vals) == {'case_reference'}:
            for rec in self:
                rec._scope()
                if not rec.reservation or rec.receipt_sid or rec.state not in ('submitted', 'uncertain'):
                    raise AccessError('Select an unresolved number order without a provider receipt.')
            return self._save(vals)
        if set(vals) - INPUTS:
            raise AccessError('Use the number order actions to change the review or receipt.')
        for rec in self:
            rec._draft()
            changes = dict(vals, blocked=False, port_pin_required=False, **review_values(rec, 'review', False, False))
            if set(vals) - {'reference', 'acknowledge'}:
                changes['results'] = False
            if 'acknowledge' not in vals and set(vals) - {'reference'}:
                changes['acknowledge'] = False
            rec._save(changes)
        return True

    @api.ondelete(at_uninstall=False)
    def _protect_reservation(self):
        if any(self.mapped('reservation')):
            raise UserError('Cancel an unsubmitted request or reconcile the remote operation first.')

    def _save(self, vals):
        return super().write(vals)

    @api.onchange('operation')
    def _reset_choice(self):
        self.acknowledge = self.reference = self.results = False
        self.address_sid = self.bundle_sid = self.identity_sid = False
        self.evaluation_sid = self.requirement_type_sid = self.address_contact_id = False
        self.port_request_sid = self.port_phone_sid = self.port_bill_sid = self.port_signer_id = False
        self.port_target = self.port_billing_phone = False
        if self.operation == 'port':
            self.country_id = self.env.ref('base.us')
            self.number_type = 'local'
        if self.operation in ADDRESS_ACTIONS:
            self.phone = False
        if self.operation == 'buy' or self.operation in ADDRESS_ACTIONS:
            self.number_sid = False

    def _show(self, lines):
        self._save(dict(results='\n'.join(lines) or 'No results', blocked=False, port_pin_required=False,
                        **review_values(self, 'review', False, False)))
        return reload_form()

    def action_countries(self):
        self._draft()
        return self._show(self._inventory().countries())

    def action_search(self):
        self._draft()
        if self.operation != 'buy':
            raise ValidationError('Use a purchase draft to search available numbers.')
        inv = self._inventory()
        country, available = inv.available()
        lines = [country + ' · ' + TYPES[self.number_type], 'First 20 matches. Availability is not reserved.']
        return self._show(lines + ([describe(phone, item) for phone, item in available.items()] or ['No matches.']))

    def action_lookup(self):
        self._draft()
        inv = self._inventory()
        code = inv.lookup()
        lines = [self.phone + (' · valid format · ' + code if code else ' · invalid number')]
        if code:
            lines.append('In this account · ' + (inv.owned() or 'not found'))
        return self._show(lines)

    def action_addresses(self):
        self._draft()
        return self._show(addresses(self._inventory()))

    def _purchase_inventory(self):
        self._draft()
        if self.operation != 'buy':
            raise ValidationError('Use a purchase draft to review registration requirements.')
        return self._inventory()

    def action_registration(self):
        return self._show(registration(self._purchase_inventory()))

    def action_registration_bundle(self):
        return self._show(bundle_details(self._purchase_inventory()))

    def action_end_user_types(self):
        return self._show(data_types(self._purchase_inventory(), False))

    def action_document_types(self):
        return self._show(data_types(self._purchase_inventory(), True))

    def action_portability(self):
        self._draft()
        return self._show(portability(self._inventory())[0])

    def action_port_directory(self):
        self._draft()
        return self._show(list(directory(self._inventory()).values()))

    def action_port_inspect(self):
        self._draft()
        inv = self._inventory()
        if not self.phone:
            return self._show(inspect_transfer(inv, self.port_request_sid))
        return self._show(PortStatus(inv, self.port_request_sid, self.port_phone_sid).lines)

    def _plan(self):
        inv = self._inventory()
        if self.operation in PORTS:
            return PortPlan(inv)
        return AddressPlan(inv) if self.operation in ADDRESS_ACTIONS else NumberPlan(inv)

    def _result(self, inv, sid):
        if self.operation in PORTS:
            return port_result(inv, sid)
        return address_result(inv, sid) if self.operation in ADDRESS_ACTIONS else ownership(inv, sid)

    def action_review(self):
        self._draft()
        plan = self._plan()
        self._save(dict(review_values(self, 'review', plan.digest, '\n'.join(plan.lines)),
                        blocked=bool(plan.blockers), port_pin_required=isinstance(plan, PortPlan) and plan.pin))
        return reload_form()

    def _approved(self):
        if (self.review_reviewer != self.env.user or not self.env.user.active or not self.review_checked
                or self.review_checked + REVIEW_LIFETIME < fields.Datetime.now()):
            raise AccessError('The administrator review is no longer current.')
        if self.blocked or not self._enabled() or self.operation != 'link' and not self.acknowledge:
            raise UserError('Resolve blockers, enable the operation and confirm its consequences first.')
        plan = self._plan()
        if plan.blockers or plan.digest != self.review_revision:
            raise UserError('Ownership, availability, pricing or dependencies changed. Review the order again.')
        return plan

    def action_confirm(self):
        self._draft()
        if self.operation == 'port':
            raise UserError('Use the carrier details form to submit the transfer.')
        return self._confirm()

    def _confirm_port(self, account, pin):
        self._draft()
        if self.operation != 'port':
            raise ValidationError('Select a new port-in order.')
        return self._confirm((account, pin))

    def _confirm(self, credentials=None):
        check_review(self, 'review')
        plan = self._approved()
        if self.operation == 'port':
            plan.validate_secrets(credentials)
        if self.operation == 'link':
            plan.catalog.apply()
            self._finish(self.number_sid, 'Linked to Connect. No routing changes sent to Twilio.')
        else:
            if self.search_count([('reservation', '=', plan.reservation['reservation'])]):
                raise UserError(DUPLICATE)
            self._save(dict(state='queued', **plan.reservation))
            registry, uid, order_id = self.env.registry, self.env.uid, self.id
            # The contacts were reviewed in these companies. The default company alone may not read them.
            context = {'allowed_company_ids': self.env.companies.ids}
            self.env.cr.postcommit.add(lambda: dispatch(registry, uid, order_id, credentials, context))
        return reload_form()

    def _lock(self):
        self.ensure_one()
        require_admin(self)
        self.env.cr.execute(
            sql.SQL('SELECT id FROM {} WHERE id = %s FOR UPDATE').format(sql.Identifier(self._table)), (self.id,))
        if not self.env.cr.fetchone():
            raise UserError('The order no longer exists.')
        self.invalidate_recordset()

    def action_cancel(self):
        self._lock()
        if self.state != 'queued':
            raise UserError('Only a queued request can be cancelled.')
        self._stop()
        return reload_form()

    def _start(self):
        self._lock()
        if self.state != 'queued' or not self.reservation or self.review_reviewer != self.env.user:
            return False
        self._save(dict(state='submitted', submitted=fields.Datetime.now()))
        return True

    def _finish(self, sid, result, tracking=False, pu=None, status=None):
        vals = dict(state='tracking' if tracking else 'done', receipt_sid=sid, result=result, checked=fields.Datetime.now())
        if not tracking:
            vals['reservation'] = False
            if (self.operation == 'port' and status in ('canceled', 'expired')
                    or self.operation in ('port_cancel', 'port_remove') and status in ('completed', 'expired')):
                vals['state'] = 'closed'
        if pu:
            vals.update(port_phone_sid=pu, port_status=status)
        self._save(vals)

    def _stop(self):
        self._save(dict(state='stopped', reservation=False, checked=fields.Datetime.now(),
                        result='No request sent. Review current permissions and number details in a new order.'))

    def _send(self, credentials=None):
        self._lock()
        if self.state != 'submitted' or not self.reservation:
            return
        try:
            plan = self._approved()
            if self.operation == 'port':
                plan.validate_secrets(credentials)
        except UserError:
            self._stop()
            return
        sid = None
        try:
            sid = plan.submit(credentials) if self.operation == 'port' else plan.submit()
            self._finish(*self._result(plan.inv, sid))
        except (UserError, AttributeError, TypeError, ValueError) as exc:
            if not sid and rejection(exc):
                self._save(dict(state='closed', reservation=False, checked=fields.Datetime.now(),
                                result='Twilio rejected the request (%s). Nothing was changed. '
                                       'Correct the cause in a new order.' % rejection(exc)))
                return
            # Keep a positive receipt even when the readback has an unexpected shape.
            self._save(dict(state='uncertain', checked=fields.Datetime.now(), receipt_sid=sid,
                            result='Twilio did not confirm the requested state. Reconcile without resubmitting.'))

    def action_reconcile(self):
        self._lock()
        if not self.reservation or self.state not in ('submitted', 'uncertain', 'tracking'):
            raise UserError('There is no outstanding submission to check.')
        self._finish(*self._result(self._inventory(), self.receipt_sid))
        return reload_form()

    def action_close_rejected(self):
        self._lock()
        ref = (self.case_reference or '').strip()
        if (self.state not in ('submitted', 'uncertain') or not self.reservation or self.receipt_sid
                or not self.env.user.active or not ref or len(ref) > 128 or not ref.isprintable()
                or self.env.context.get('twilio_case_reference') != self.case_reference):
            raise UserError('Confirm non-fulfilment with Twilio and enter the support case reference.')
        inv = self._inventory()
        if self.operation in PORTS:
            unchanged = port_unchanged(inv)
        elif self.operation in ADDRESS_ACTIONS:
            unchanged = address_unchanged(inv)
        elif self.operation == 'release':
            unchanged = inv.owned() == self.number_sid and inv.fetch(self.number_sid) is not None
        elif self.operation == 'buy':
            unchanged = not inv.owned() and not inv.owned(typed=True)
        else:
            unchanged = False
        if not unchanged:
            raise UserError('The account no longer matches the original state. Check ownership instead.')
        self._save(dict(state='closed', reservation=False, closed_by=self.env.uid, checked=fields.Datetime.now(),
                        result='Administrator confirmed non-fulfilment with Twilio. Inventory is unchanged.'))
        return reload_form()

    def action_link_draft(self):
        self._scope()
        if self.state != 'done' or self.operation != 'buy':
            raise UserError('Select a confirmed purchase.')
        return {'type': 'ir.actions.act_window', 'name': 'Link to Connect', 'res_model': ORDER,
                'views': [(False, 'form')], 'context': {'default_operation': 'link', 'default_phone': self.phone,
                                                        'default_number_sid': self.receipt_sid}}


def dispatch(registry, uid, order_id, credentials=None, context=None):
    """Only the transaction winning the committed queued → submitted transition may send."""
    try:
        with registry.cursor() as cr:
            if not api.Environment(cr, uid, context or {})[ORDER].browse(order_id)._start():
                return
        with registry.cursor() as cr:
            api.Environment(cr, uid, context or {})[ORDER].browse(order_id)._send(credentials)
    except Exception as exc:
        # Keep the committed reservation. A database retry must never replay a provider write.
        _logger.warning('Number order %s requires manual verification (%s)', order_id, type(exc).__name__)


class Settings(models.Model):
    _inherit = 'connect.settings'

    twilio_porting = fields.Boolean('US number porting (Public Beta)', groups=ADMIN, copy=False)
    twilio_manage_porting = fields.Boolean('Allow port submissions and cancellations', groups=ADMIN, copy=False)
    twilio_manage_addresses = fields.Boolean('Allow ordinary address changes', groups=ADMIN, copy=False)
    twilio_buy_numbers = fields.Boolean('Allow number purchases', groups=ADMIN, copy=False)
    twilio_release_numbers = fields.Boolean('Allow number releases', groups=ADMIN, copy=False)

    def write(self, vals):
        if any(key in vals and any(row[key] != vals[key] for row in self) for key in ('account_sid', 'twilio_region')):
            vals = dict(vals, twilio_buy_numbers=False, twilio_release_numbers=False, twilio_manage_addresses=False,
                        twilio_porting=False, twilio_manage_porting=False)
        if 'twilio_porting' in vals and not vals['twilio_porting']:
            vals = dict(vals, twilio_manage_porting=False)
        if vals.get('twilio_manage_porting') and not vals.get('twilio_porting') and any(not row.twilio_porting for row in self):
            raise ValidationError('Enable US number porting before allowing changes.')
        return super().write(vals)
