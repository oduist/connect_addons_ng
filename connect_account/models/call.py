import logging

from psycopg2.extensions import TransactionRollbackError

from odoo import api, fields, models
from odoo.exceptions import ValidationError

from odoo.addons.connect.compat import check_access
from odoo.addons.connect.models.settings import debug

logger = logging.getLogger(__name__)


class AccountCall(models.Model):
    _inherit = 'connect.call'

    invoice = fields.Many2one('account.move', ondelete='set null', tracking=True)
    # Later call events must not restore a link that somebody removed.
    invoice_unlinked = fields.Boolean(copy=False, readonly=True)
    ref = fields.Reference(selection_add=[('account.move', 'Invoice')])

    @api.depends('invoice')
    def _get_ref(self):
        for rec in self:
            if rec.invoice:
                rec.ref = 'account.move,{}'.format(rec.invoice.id)
            else:
                super(AccountCall, rec)._get_ref()

    @api.model_create_multi
    def create(self, vals_list):
        calls = super().create(vals_list)
        # The invoice can also come from a context default.
        calls._check_invoice_access(calls.sudo().invoice)
        return calls

    def write(self, vals):
        if 'invoice' in vals:
            invoice = self.env['account.move'].browse(vals['invoice'] or [])
            if any(call.invoice != invoice for call in self.sudo()):
                self._check_invoice_access(invoice)
            vals = dict(vals, invoice_unlinked=not vals['invoice'])
        elif 'partner' in vals:
            # The summary must not reach the invoice of a contact that somebody corrected.
            stale = self._get_calls_with_foreign_invoice(vals['partner'])
            if stale:
                super(AccountCall, stale).write(dict(vals, invoice=False))
                return super(AccountCall, self - stale).write(vals)
        return super().write(vals)

    def _check_invoice_access(self, invoices):
        # Not a constraint: Odoo 19 runs constraints as superuser. Call events
        # also run as superuser, and their lookup already scopes the invoice.
        if invoices and not self.env.su:
            check_access(invoices.with_env(self.env), 'read')

    def _mail_track(self, tracked_fields, initial_values):
        # Odoo names the old invoice with the rights of the user who removed it.
        # A Connect user may unlink an invoice they cannot read.
        if initial_values.get('invoice'):
            initial_values = dict(initial_values, invoice=initial_values['invoice'].sudo())
        return super()._mail_track(tracked_fields, initial_values)

    def _get_calls_with_foreign_invoice(self, partner_id):
        """Return calls whose invoice belongs to another customer than their new contact."""
        # The user may change the contact without access to the invoice.
        customer = self.env['res.partner'].sudo().browse(partner_id).commercial_partner_id
        # A contact created for the invoiced company keeps the invoice.
        return self.filtered(lambda call: call.partner and call.sudo().invoice
                             and call.sudo().invoice.partner_id.commercial_partner_id != customer)

    def _get_origin_invoice(self):
        """Return the invoice a click-to-call started from, if this call may use it."""
        self.ensure_one()
        invoices = self.env['account.move']
        origin = self._get_origin_record()
        if not origin or origin._name != 'account.move' or not origin._is_open_customer_invoice():
            return invoices
        if self.partner and origin.partner_id != self.partner:
            return invoices
        try:
            self._check_routed_document(origin)
        except ValidationError:
            return invoices
        return origin

    def _match_call_records(self):
        super()._match_call_records()
        call = self
        try:
            # A failed query must not abort the transaction that logs the call.
            with self.env.cr.savepoint():
                if not call.invoice and not call.invoice_unlinked:
                    invoice = (call._get_origin_invoice()
                               or call._routed_business_model('account.move').get_invoice_by_partner(call.partner))
                    if invoice:
                        debug(self, 'Call {} assign invoice <{}> "{}"'.format(
                            call.id, invoice.id, invoice.name))
                        call.invoice = invoice
        except TransactionRollbackError:
            # Odoo retries the whole event in a fresh transaction.
            raise
        except Exception:
            logger.exception('Account call matching error:')

    @api.constrains('invoice', 'routing_company_id')
    def _check_invoice_company(self):
        for call in self:
            call._check_routed_document(call.invoice)

    @api.constrains('invoice')
    def _check_invoice(self):
        for call in self.filtered('invoice'):
            invoice = call.invoice
            if (not invoice._is_open_customer_invoice()
                    or (call.partner and invoice.partner_id != call.partner)):
                raise ValidationError('Select an open customer invoice for this contact.')

    def unlink_invoice(self):
        self.ensure_one()
        self.invoice = False

    def get_widget_fields(self):
        fields = super().get_widget_fields()
        fields.append('invoice')
        return fields

    def _get_registration_targets(self):
        targets = super()._get_registration_targets()
        record = self.invoice
        if record:
            # Posting runs as superuser. Resolving the contact must not fail
            # for a user who cannot read the linked invoice.
            targets.append(record.sudo())
        return targets
