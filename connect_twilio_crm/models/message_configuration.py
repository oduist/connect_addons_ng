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


class ConnectMessage(models.Model):
    _inherit = 'connect.message'

    def _twilio_route_safe(self, model, defaults):
        if not super()._twilio_route_safe(model, defaults):
            return False
        if model != 'crm.lead':
            return True
        # The core CRM lookup is scoped to the current company. Check for
        # competing open leads before it can silently choose one or create a copy.
        number = self.env['res.partner']._normalize_phone(self.from_number) or self.from_number
        leads = self.env['crm.lead'].sudo().search([
            '|', ('stage_id', '=', False), ('stage_id.is_won', '=', False),
            '|', ('phone_normalized', '=', number), ('mobile_normalized', '=', number),
        ], limit=2)
        return len(leads) < 2 and (not leads.company_id or leads.company_id == self.twilio_company_id)
