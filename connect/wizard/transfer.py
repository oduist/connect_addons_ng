from odoo import models, fields
from odoo.exceptions import UserError


class PhoneWizard(models.TransientModel):
    _name = 'connect.transfer_wizard'
    _description = 'Transfer Wizard'

    phone_number = fields.Char(string='Phone Number', required=True)

    def action_confirm(self):
        raise UserError('Transfer the active call from your provider phone.')
