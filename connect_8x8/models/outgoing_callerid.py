# -*- coding: utf-8 -*-
import logging
import re
from odoo import fields, models, api, release
if release.version_info[0] >= 19:
    from odoo.models import Constraint
from odoo.exceptions import ValidationError
from odoo.addons.connect.models.settings import debug

logger = logging.getLogger(__name__)


class OutgoingCallerID(models.Model):
    """Outbound caller IDs.

    8x8 places outbound calls only from virtual numbers of the subaccount,
    so this registry holds the subaccount numbers (synced from the Numbers
    list) plus any number 8x8 support has whitelisted for the account.
    The E.164 / is_default logic is a deliberate copy of the other
    provider modules (ADR-031): fix all copies in the same commit.
    """
    _name = 'connect.8x8.outgoing_callerid'
    _description = '8x8 Outgoing CallerId'
    _order = 'number'
    _rec_names_search = ['number', 'friendly_name']

    name = fields.Char(compute='_get_name', search='_search_name')
    friendly_name = fields.Char(required=True)
    number = fields.Char(required=True)
    is_default = fields.Boolean(string='Default')
    callerid_users = fields.One2many(
        comodel_name='connect.user',
        inverse_name='eightx8_outgoing_callerid', string='callerId Users')
    sid = fields.Char(readonly=True)

    if release.version_info[0] >= 19:
        _number_uniq = Constraint('UNIQUE(number)', 'This number is already used!')
    else:
        _sql_constraints = [('number_uniq', 'UNIQUE(number)', 'This number is already used!')]

    @api.model
    def _search_name(self, operator, value):
        # The search box uses this field.
        negative = operator.startswith('not') or operator == '!='
        return ['&' if negative else '|',
                ('number', operator, value), ('friendly_name', operator, value)]

    @api.depends('number', 'friendly_name')
    def _get_name(self):
        for rec in self:
            rec.name = '{} "{}"'.format(rec.number, rec.friendly_name) if (
                rec.number and rec.friendly_name) else (rec.number or rec.friendly_name)

    @api.constrains('number')
    def _check_number(self):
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
    def get_default(self):
        return self.search([('is_default', '=', True)], limit=1)

    @api.model
    def sync(self):
        """Mirror the subaccount virtual numbers as caller IDs.

        Numbers added by hand (no sid) are left alone: 8x8 can whitelist
        external caller IDs on request and Odoo cannot discover those.
        """
        numbers = self.env['connect.settings'].eightx8_list_numbers()
        seen = []
        for item in numbers:
            number = item.get('number')
            if not number:
                continue
            seen.append(number)
            existing = self.search([('number', '=', number)], limit=1)
            data = {'sid': item.get('sid') or number}
            if not existing:
                data.update({
                    'number': number,
                    'friendly_name': item.get('friendly_name') or number,
                })
                if not self.search_count([]):
                    data['is_default'] = True
                self.create(data)
                debug(self, 'CallerID {} created in Odoo.'.format(number))
            else:
                # Keep the name an administrator gave the number.
                existing.write(data)
        stale = self.search([('sid', '!=', False), ('number', 'not in', seen)])
        if stale:
            debug(self, 'Removing CallerIds: {}'.format(stale.mapped('number')))
            lost_default = any(stale.mapped('is_default'))
            stale.unlink()
            if lost_default:
                # Click-to-call needs a default caller ID.
                self.search([('sid', '!=', False)], limit=1).write({'is_default': True})
