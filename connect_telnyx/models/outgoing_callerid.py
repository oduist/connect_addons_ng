# -*- coding: utf-8 -*-
from odoo.addons.connect import compat
import logging
import re
from odoo import fields, models, api, release
if release.version_info[0] >= 19:
    from odoo.models import Constraint
from odoo.exceptions import ValidationError
from odoo.addons.connect.models.settings import debug

logger = logging.getLogger(__name__)
_INVENTORY = object()


class OutgoingCallerID(models.Model):
    """Outbound caller IDs.

    Telnyx has no Twilio-style external caller-ID validation API, so this
    model only holds numbers owned in the Telnyx account, synced from the
    phone numbers list (ADR-032).
    """
    _name = 'connect.telnyx.outgoing_callerid'
    _description = 'Telnyx Outgoing CallerId'
    _order = 'number'
    _rec_names_search = ['number', 'friendly_name']

    active = fields.Boolean(default=True, readonly=True, copy=False)
    name = fields.Char(compute='_get_name')
    friendly_name = fields.Char(required=True)
    number = fields.Char(required=True)
    is_default = fields.Boolean(string='Default')
    callerid_users = fields.One2many(
        comodel_name='connect.user',
        inverse_name='telnyx_outgoing_callerid', string='callerId Users')
    sid = fields.Char(readonly=True, copy=False)

    if release.version_info[0] >= 19:
        _number_uniq = Constraint('UNIQUE(number)', 'This number is already used!')
    else:
        _sql_constraints = [('number_uniq', 'UNIQUE(number)', 'This number is already used!')]

    @api.depends('number', 'friendly_name')
    def _get_name(self):
        for rec in self:
            rec.name = '{} "{}"'.format(rec.number, rec.friendly_name) if rec.number and rec.friendly_name else (
                rec.number or rec.friendly_name)

    @api.constrains('number')
    def _check_number(self):
        # Iterate: a constraint receives a (possibly multi-record)
        # recordset, so self.number would raise "Expected singleton" on a
        # batch create. The single regex also covers the +-prefix check.
        # Duplicated in connect_twilio/connect_freeswitch/connect_infobip
        # by design — apply fixes to all copies (ADR-031/ADR-032/ADR-036).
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
                # The inventory may have found this row with archives visible.
                self.with_context(skip_reset_default=True, active_test=True, telnyx_caller_inventory=None).search(
                    [('id', '!=', rec.id)]).write({'is_default': False})

    def write(self, vals):
        if self.env.context.get('telnyx_caller_inventory') is not _INVENTORY and (
                'active' in vals or any(not row.active for row in self)):
            raise ValidationError('Refresh the Telnyx inventory to restore an archived caller ID.')
        if (self.env.context.get('telnyx_caller_inventory') is not _INVENTORY and 'number' in vals
                and any(row.sid and row.number != vals['number'] for row in self)):
            raise ValidationError('Select another caller ID instead of changing a synced Telnyx number.')
        return super().write(vals)

    def _bind_number(self, values):
        self.ensure_one()
        record = self.with_context(telnyx_caller_inventory=_INVENTORY, active_test=True)
        replaced = self.sid and self.sid != values['sid']
        if replaced and self.active:
            # The number can leave and return between two inventory reads.
            self.sudo().with_context(active_test=False).callerid_users.write({'telnyx_outgoing_callerid': False})
            values = {'is_default': False, **values}
        if not self.active or replaced:
            record._clear_inventory_reputation()
        record.write(dict(values, active=True))

    def _remove_missing(self):
        # Even a completed event retains its sender. Search across companies
        # and retire its assignments, including those on archived employees.
        events = self.env['connect.telnyx.scheduled_call'].sudo().search([('caller_id', 'in', self.ids)])
        retained = self & events.with_context(active_test=False).mapped('caller_id')
        (self - retained).unlink()
        retiring = retained.filtered('active')
        if retiring:
            retiring.sudo().with_context(active_test=False).callerid_users.write({'telnyx_outgoing_callerid': False})
            retiring._clear_inventory_reputation()
            retiring.with_context(telnyx_caller_inventory=_INVENTORY).write({'active': False, 'is_default': False})

    @api.model
    def sync(self):
        settings = self.env['connect.settings']
        settings._telnyx_require_admin()
        settings._telnyx_check_binding()
        numbers = settings._telnyx_number_inventory()
        inventory = self.with_context(active_test=False)
        for sid, number in numbers.items():
            phone = number['phone_number']
            existing_number = inventory.search([('sid', '=', sid), ('active', '=', True)])
            if not existing_number:
                existing_number = inventory.search([('number', '=', phone)])
            data = {
                'sid': sid,
                'number': phone,
                'friendly_name': number.get('customer_reference') or phone,
            }
            if not existing_number:
                if not compat.search_count(self.with_context(active_test=True), [], limit=1):
                    data['is_default'] = True
                self.with_context(active_test=True).create(data)
                debug(self, 'CallerID {} ({}) created in Odoo.'.format(
                    phone, data['friendly_name']))
            else:
                existing_number._bind_number(data)
        recs_to_remove = inventory.search([('sid', 'not in', list(numbers))])
        if recs_to_remove:
            debug(self, 'Removing CallerIds: {}'.format(
                [k.number for k in recs_to_remove]))
            recs_to_remove._remove_missing()
