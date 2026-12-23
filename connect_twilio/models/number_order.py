"""Reviewed number orders with a durable one-shot external submission."""

import logging

from odoo import api, fields, models, release
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tools import SQL

from .catalog import ADMIN, REVIEW_LIFETIME, check_review, review_values
from .number_inventory import TYPES, Inventory, describe
from .number_plan import ACTIONS, NumberPlan, ownership
from .twilio_api import account_sid, reload_form, require_admin, require_us1, valid_sid

_logger = logging.getLogger(__name__)
ORDER = 'connect.twilio.number.order'
UNIQUE = 'UNIQUE(reservation)'
DUPLICATE = 'Another order for this number is still open. Reconcile it before making a new request.'
SEARCH = {'country_id', 'number_type', 'area_code', 'contains', 'need_voice', 'need_sms', 'need_mms',
          'need_fax', 'include_beta', 'no_address', 'in_postal_code', 'in_region', 'in_locality'}
INPUTS = SEARCH | {'operation', 'phone', 'number_sid', 'label', 'address_sid', 'bundle_sid', 'identity_sid',
                   'reference', 'acknowledge'}
SWITCHES = {'buy': 'twilio_buy_numbers', 'release': 'twilio_release_numbers'}


class NumberOrder(models.Model):
    _name = ORDER
    _description = 'Twilio number order'
    _order = 'id desc'
    _rec_name = 'phone'

    operation = fields.Selection(list(ACTIONS.items()), required=True, default='buy')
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
    label = fields.Char('Number label', size=64)
    address_sid = fields.Char('Validated address SID')
    bundle_sid = fields.Char('Approved bundle SID')
    identity_sid = fields.Char('Legacy identity SID')
    reference = fields.Char('Approval reference', copy=False)
    acknowledge = fields.Boolean('I checked costs, service impact and use outside Connect', copy=False)
    state = fields.Selection([('draft', 'Draft'), ('queued', 'Queued'), ('submitted', 'Submitted'),
                              ('uncertain', 'Check Twilio'), ('done', 'Confirmed'),
                              ('stopped', 'Stopped before submission'), ('closed', 'Not fulfilled')], default='draft', required=True,
                             readonly=True, copy=False, index=True)
    reservation = fields.Char(readonly=True, copy=False)
    receipt_sid = fields.Char('Confirmed number SID', readonly=True, copy=False)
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

    @api.depends('operation', 'account_sid')
    def _compute_enabled(self):
        for rec in self:
            rec.enabled = rec._enabled()

    def _enabled(self):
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
            if (rec.case_reference or rec.closed_by or rec.reservation or rec.receipt_sid or rec.submitted or rec.checked or rec.result or rec.results
                    or rec.review_preview or rec.review_checked or rec.review_reviewer or rec.review_revision or rec.blocked):
                raise AccessError('The order receipt and review are set by Connect.')
        return orders

    def write(self, vals):
        require_admin(self)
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
            changes = dict(vals, blocked=False, **review_values(rec, 'review', False, False))
            if set(vals) & (SEARCH | {'operation'}):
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
        if self.operation == 'buy':
            self.number_sid = False

    def _show(self, lines):
        self._save(dict(results='\n'.join(lines) or 'No results', blocked=False,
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

    def action_review(self):
        self._draft()
        plan = NumberPlan(self._inventory())
        self._save(dict(review_values(self, 'review', plan.digest, '\n'.join(plan.lines)), blocked=bool(plan.blockers)))
        return reload_form()

    def _approved(self):
        if (self.review_reviewer != self.env.user or not self.env.user.active or not self.review_checked
                or self.review_checked + REVIEW_LIFETIME < fields.Datetime.now()):
            raise AccessError('The administrator review is no longer current.')
        if self.blocked or not self._enabled() or self.operation != 'link' and not self.acknowledge:
            raise UserError('Resolve blockers, enable the operation and confirm its consequences first.')
        plan = NumberPlan(self._inventory())
        if plan.blockers or plan.digest != self.review_revision:
            raise UserError('Ownership, availability, pricing or dependencies changed. Review the order again.')
        return plan

    def action_confirm(self):
        self._draft()
        check_review(self, 'review')
        plan = self._approved()
        if self.operation == 'link':
            plan.catalog.apply()
            self._finish(self.number_sid, 'Linked to Connect. No routing changes sent to Twilio.')
        else:
            reservation = '%s/%s' % (self.account_sid, self.phone)
            if self.search_count([('reservation', '=', reservation)]):
                raise UserError(DUPLICATE)
            self._save(dict(state='queued', reservation=reservation))
            registry, uid, order_id = self.env.registry, self.env.uid, self.id
            self.env.cr.postcommit.add(lambda: dispatch(registry, uid, order_id))
        return reload_form()

    def _lock(self):
        self.ensure_one()
        require_admin(self)
        self.env.cr.execute(SQL('SELECT id FROM %s WHERE id = %s FOR UPDATE', SQL.identifier(self._table), self.id))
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

    def _finish(self, sid, result):
        self._save(dict(state='done', receipt_sid=sid, result=result, reservation=False, checked=fields.Datetime.now()))

    def _stop(self):
        self._save(dict(state='stopped', reservation=False, checked=fields.Datetime.now(),
                        result='No request sent. Review current permissions and number details in a new order.'))

    def _send(self):
        self._lock()
        if self.state != 'submitted' or not self.reservation:
            return
        try:
            plan = self._approved()
        except UserError:
            self._stop()
            return
        sid = None
        try:
            sid = plan.submit()
            self._finish(*ownership(plan.inv, sid))
        except UserError:
            self._save(dict(state='uncertain', checked=fields.Datetime.now(), receipt_sid=sid,
                            result='Twilio did not confirm the requested state. Reconcile without resubmitting.'))

    def action_reconcile(self):
        self._lock()
        if not self.reservation or self.state not in ('submitted', 'uncertain'):
            raise UserError('There is no outstanding submission to check.')
        self._finish(*ownership(self._inventory(), self.receipt_sid))
        return reload_form()

    def action_close_rejected(self):
        self._lock()
        ref = (self.case_reference or '').strip()
        if (self.state not in ('submitted', 'uncertain') or not self.reservation or self.receipt_sid
                or not self.env.user.active or not ref or len(ref) > 128 or not ref.isprintable()
                or self.env.context.get('twilio_case_reference') != self.case_reference):
            raise UserError('Confirm non-fulfilment with Twilio and enter the support case reference.')
        inv = self._inventory()
        if self.operation == 'release':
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


def dispatch(registry, uid, order_id):
    """Only the transaction winning the committed queued → submitted transition may send."""
    try:
        with registry.cursor() as cr:
            if not api.Environment(cr, uid, {})[ORDER].browse(order_id)._start():
                return
        with registry.cursor() as cr:
            api.Environment(cr, uid, {})[ORDER].browse(order_id)._send()
    except Exception as exc:
        # Keep the committed reservation. A database retry must never replay a provider write.
        _logger.warning('Number order %s requires manual verification (%s)', order_id, type(exc).__name__)


class Settings(models.Model):
    _inherit = 'connect.settings'

    twilio_buy_numbers = fields.Boolean('Allow number purchases', groups=ADMIN, copy=False)
    twilio_release_numbers = fields.Boolean('Allow number releases', groups=ADMIN, copy=False)

    def write(self, vals):
        if any(key in vals and any(row[key] != vals[key] for row in self) for key in ('account_sid', 'twilio_region')):
            vals = dict(vals, twilio_buy_numbers=False, twilio_release_numbers=False)
        return super().write(vals)
