# -*- coding: utf-8 -*-
import ast
from odoo import models, fields, api
from odoo.exceptions import ValidationError


class MessageConfiguration(models.Model):
    _name = 'connect.voicetel.message_configuration'
    _description = 'Message Handling Configuration'
    _rec_name = 'id'

    # cascade: with the default restrict a number released on the account
    # could not be removed by the account sync, which then aborted.
    number = fields.Many2one(
        'connect.voicetel.number', required=True, ondelete='cascade')
    destination = fields.Selection([
        ('res.partner', 'Partner'),
    ], required=True, default='res.partner', ondelete={'res.partner': 'set default'}, help='Destination model to create records from messages.')
    default_values = fields.Text(default='{}')

    @api.constrains('default_values')
    def _check_default_values(self):
        for rec in self:
            try:
                dict(ast.literal_eval(rec.default_values or '{}'))
            except Exception as e:
                raise ValidationError(
                    "Invalid expression, it must be a literal python dictionary definition e.g. '{\'field\': \'value\'}'"
                ) from e
