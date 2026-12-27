# -*- coding: utf-8 -*-
from odoo import api, fields, models
from odoo.exceptions import AccessError


class Number(models.Model):
    _inherit = 'connect.freeswitch.number'

    # Keep the existing related field for previously installed custom views.
    name = fields.Char(related='phone_number', string='Name')

    @api.model
    def website_schedule_numbers(self):
        """Return only the public numbers needed by the two builder options."""
        if not self.env.user.has_group('website.group_website_designer'):
            raise AccessError('Website designer access required.')
        numbers = self.sudo().search([
            ('schedule_enabled', '=', True), ('schedule_id', '!=', False),
        ], order='phone_number, id')
        return [{'id': number.id, 'phone_number': number.phone_number} for number in numbers]
