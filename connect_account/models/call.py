import logging

from odoo import api, fields, models
from odoo.exceptions import ValidationError

from odoo.addons.connect.models.settings import debug

logger = logging.getLogger(__name__)


class AccountCall(models.Model):
    _inherit = 'connect.call'

    invoice = fields.Many2one('account.move', ondelete='set null', tracking=True)
    invoice_unlinked = fields.Boolean(copy=False)
    ref = fields.Reference(selection_add=[('account.move', 'Invoice')])

    @api.depends('invoice')
    def _get_ref(self):
        for rec in self:
            if rec.invoice:
                rec.ref = 'account.move,{}'.format(rec.invoice.id)
            else:
                super(AccountCall, rec)._get_ref()

    def _match_call_records(self):
        super()._match_call_records()
        if not self.env['oduist.license'].check_license('connect_account', silent=True):
            return
        call = self
        try:
            if not call.invoice_unlinked and not call.invoice and call.partner:
                invoice = self.env['account.move'].get_invoice_by_partner(call.partner)
                if invoice:
                    debug(self, 'Call {} assign invoice <{}> "{}"'.format(
                        call.id, invoice.id, invoice.name))
                    call.invoice = invoice
        except Exception:
            logger.exception('Account call matching error:')

    @api.constrains('invoice')
    def _check_invoice(self):
        for call in self.filtered('invoice'):
            invoice = call.invoice
            if (invoice.move_type != 'out_invoice' or invoice.state != 'posted'
                    or invoice.payment_state in ('paid', 'reversed')
                    or invoice.company_id != self.env.company
                    or (call.partner and invoice.partner_id != call.partner)):
                raise ValidationError('Select an open customer invoice for this contact and company.')

    def unlink_invoice(self):
        self.ensure_one()
        self.write({'invoice': False, 'invoice_unlinked': True})

    def get_widget_fields(self):
        fields = super().get_widget_fields()
        fields.append('invoice')
        return fields

    def _get_registration_targets(self):
        targets = super()._get_registration_targets()
        if not self.env['oduist.license'].check_license('connect_account', silent=True):
            return targets
        record = self.invoice
        if record:
            targets.append(record)
        return targets
