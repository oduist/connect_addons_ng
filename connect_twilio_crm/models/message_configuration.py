from odoo import fields, models
from odoo.addons.connect.models.res_partner import format_number, strip_number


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
        # Compare every form that lookup accepts. Leads keep the number as
        # entered when phone formatting is disabled.
        digits = strip_number(self.from_number)
        numbers = list({
            self.env['res.partner']._normalize_phone(self.from_number) or self.from_number, digits, '+' + digits,
            format_number(self, self.from_number, country=self.env.company.country_id.code)})
        leads = self.env['crm.lead'].sudo().search([
            '|', ('stage_id', '=', False), ('stage_id.is_won', '=', False),
            '|', ('phone_normalized', 'in', numbers), ('mobile_normalized', 'in', numbers),
        ], limit=2)
        return len(leads) < 2 and (not leads.company_id or leads.company_id == self.twilio_company_id)
