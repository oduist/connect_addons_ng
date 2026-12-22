from odoo import fields, models


class ConnectMessageConfiguration(models.Model):
    _inherit = 'connect.twilio.message_configuration'

    destination = fields.Selection(
        selection_add=[('crm.lead', 'CRM Lead')],
        ondelete={'crm.lead': lambda routes: routes.write({
            'destination': 'res.partner', 'default_values': '{}',
        })},
    )

    def write(self, vals):
        if 'destination' in vals and 'default_values' not in vals:
            changed = self.filtered(lambda rec: rec.destination != vals['destination'])
            if changed:
                super(ConnectMessageConfiguration, changed).write(dict(vals, default_values='{}'))
                self = self - changed
        return super().write(vals)
