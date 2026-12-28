# -*- coding: utf-8 -*-
import logging
import re
from odoo import fields, models, api, release
if release.version_info[0] >= 19:
    from odoo.models import Constraint
from odoo.exceptions import ValidationError
from odoo.addons.connect.models.settings import debug
from .settings import to_e164

logger = logging.getLogger(__name__)


class OutgoingCallerID(models.Model):
    _name = 'connect.vonage.outgoing_callerid'
    _description = 'Vonage Outgoing CallerId'
    _order = 'number'
    _rec_names_search = ['number', 'friendly_name']

    name = fields.Char(compute='_get_name', search='_search_name')
    friendly_name = fields.Char(required=True)
    number = fields.Char(required=True)
    callerid_type = fields.Selection(
        [('outgoing_callerid', 'CallerID'), ('number', 'DID Number')],
        required=True, default='outgoing_callerid')
    is_default = fields.Boolean(string='Default')
    callerid_users = fields.One2many(
        comodel_name='connect.user',
        inverse_name='vonage_outgoing_callerid', string='callerId Users')

    if release.version_info[0] >= 19:
        _number_uniq = Constraint('UNIQUE(number)', 'This number is already used!')
    else:
        _sql_constraints = [('number_uniq', 'UNIQUE(number)', 'This number is already used!')]

    @api.model
    def _search_name(self, operator, value):
        # The search box and, on Odoo 15, the record selector use this field.
        negative = operator.startswith('not') or operator == '!='
        return ['&' if negative else '|',
                ('number', operator, value), ('friendly_name', operator, value)]

    @api.depends('number', 'friendly_name')
    def _get_name(self):
        for rec in self:
            rec.name = '{} "{}"'.format(rec.number, rec.friendly_name)

    @api.constrains('number')
    def _check_number(self):
        # Iterate: a constraint receives a (possibly multi-record)
        # recordset, so self.number would raise "Expected singleton" on a
        # batch create. The single regex also covers the +-prefix check.
        for rec in self:
            if rec.number and not re.match(r'^\+[0-9]+$', rec.number):
                raise ValidationError(
                    'Number must be in E.164 form: a + followed by digits only.')

    @api.constrains('is_default')
    def _reset_default(self):
        if self.env.context.get('skip_reset_default'):
            return
        # Only clear the other records when this one is BECOMING the
        # default.
        for rec in self:
            if rec.is_default:
                self.with_context(skip_reset_default=True).search(
                    [('id', '!=', rec.id)]).write({'is_default': False})

    @api.model
    def sync(self):
        """Seed outgoing caller ids from the owned Vonage numbers.

        Vonage has no verified-caller-id API, so only own numbers can be
        used as outgoing caller ids (callerid_type='number').
        """
        numbers = self.env['connect.vonage.number'].search([('country', '!=', False)])
        known = []
        for number in numbers:
            phone_number = to_e164(number.phone_number)
            known.append(phone_number)
            existing = self.search([('number', '=', phone_number)], limit=1)
            data = {
                'callerid_type': 'number',
                'number': phone_number,
                'friendly_name': number.friendly_name or phone_number,
            }
            if not existing:
                if not self.search_count([]):
                    data['is_default'] = True
                self.create(data)
                debug(self, 'CallerID {} created in Odoo from number.'.format(
                    phone_number))
            else:
                # Keep the name an administrator gave the caller ID.
                existing.write({'callerid_type': 'number'})
        recs_to_remove = self.search(
            [('number', 'not in', known), ('callerid_type', '=', 'number')])
        if recs_to_remove:
            debug(self, 'Removing CallerIds: {}'.format(
                [k.number for k in recs_to_remove]))
            lost_default = any(recs_to_remove.mapped('is_default'))
            recs_to_remove.unlink()
            if lost_default:
                # Click-to-call needs a default caller ID.
                self.search([('callerid_type', '=', 'number')], limit=1).write(
                    {'is_default': True})
