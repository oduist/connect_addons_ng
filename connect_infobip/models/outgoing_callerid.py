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

    Infobip, like Telnyx, has no Twilio-style external caller-ID
    validation API, so this model only holds numbers owned in the Infobip
    account, synced from the Numbers API (ADR-036).
    """
    _name = 'connect.infobip.outgoing_callerid'
    _description = 'Infobip Outgoing CallerId'
    _order = 'number'
    _rec_names_search = ['number', 'friendly_name']

    name = fields.Char(compute='_get_name', search='_search_name')
    friendly_name = fields.Char(required=True)
    number = fields.Char(required=True)
    is_default = fields.Boolean(string='Default')
    callerid_users = fields.One2many(
        comodel_name='connect.user',
        inverse_name='infobip_outgoing_callerid', string='callerId Users')
    number_key = fields.Char(readonly=True)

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
            rec.name = '{} "{}"'.format(rec.number, rec.friendly_name) if (
                rec.number and rec.friendly_name) else (rec.number or rec.friendly_name)

    @api.constrains('number')
    def _check_number(self):
        # Iterate: a constraint receives a (possibly multi-record)
        # recordset, so self.number would raise "Expected singleton" on a
        # batch create. The single regex also covers the +-prefix check.
        # Duplicated in connect_twilio/connect_freeswitch/connect_telnyx
        # by design — apply fixes to all copies (ADR-031/ADR-036).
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
        self.env['connect.settings']._infobip_require_admin()
        numbers = self.env['connect.settings']._infobip_list_numbers()
        seen_keys = []
        for number in numbers:
            number_key = number.get('numberKey') or number.get('key') or ''
            phone = number.get('number') or number.get('phoneNumber') or ''
            if phone and not phone.startswith('+'):
                phone = '+{}'.format(phone)
            if not number_key or not phone:
                continue
            seen_keys.append(number_key)
            existing_number = self.env[self._name].search([
                ('number_key', '=', number_key)])
            if not existing_number:
                existing_number = self.env[self._name].search([
                    ('number', '=', phone)])
            data = {
                'number_key': number_key,
                'number': phone,
            }
            if not existing_number:
                data['friendly_name'] = number.get('friendlyName') or phone
                if not self.search_count([]):
                    data['is_default'] = True
                self.create(data)
                debug(self, 'CallerID {} ({}) created in Odoo.'.format(
                    phone, data['friendly_name']))
            else:
                # Keep the name an administrator gave the number.
                existing_number.write(data)
        if len(seen_keys) != len(numbers):
            # An incomplete list cannot establish which numbers were released.
            return
        recs_to_remove = self.env[self._name].search(
            [('number_key', 'not in', seen_keys)])
        if recs_to_remove:
            debug(self, 'Removing CallerIds: {}'.format(
                [k.number for k in recs_to_remove]))
            lost_default = any(recs_to_remove.mapped('is_default'))
            recs_to_remove.unlink()
            if lost_default:
                # Click-to-call needs a default caller ID.
                self.search([], limit=1).write({'is_default': True})
