# -*- coding: utf-8 -*-
import logging
from odoo import fields, models, api, release
from odoo.exceptions import ValidationError
if release.version_info[0] >= 19:
    from odoo.models import Constraint
from .callflow_response import Callflow

logger = logging.getLogger(__name__)


class Exten(models.Model):
    """8x8 extension: a short number pointing at a user, call flow or
    callflow script.

    The dst-Reference mechanics are a deliberate full copy of the
    connect_twilio / connect_telnyx / connect_freeswitch / connect_infobip
    extension models (ADR-031): fix all copies in the same commit.
    """
    _name = 'connect.8x8.exten'
    _description = '8x8 Extension'
    _order = 'number'

    # Employees may open a call flow that points at a colleague, but may not
    # read the colleague's connect.user.
    name = fields.Char(
        compute='_get_name', compute_sudo=True, search='_search_name', copy=False)
    number = fields.Char('Extension Number', required=True, copy=False)
    model = fields.Char('AppModel')
    model_friendly = fields.Char('Model', compute='_get_model_friendly', store=True, copy=False)
    res_id = fields.Integer()
    dst = fields.Reference(
        string='Destination',
        ondelete='cascade',
        required=False,
        selection=[
            ('connect.user', 'User'),
            ('connect.8x8.callflow', 'Call Flow'),
            ('connect.8x8.script', 'Callflow Script'),
        ],
        compute='_get_dst', inverse='_set_dst')
    dst_name = fields.Char(compute='_get_dst')
    dialplan = fields.Text('Dialplan', compute='_get_dialplan', readonly=True)

    if release.version_info[0] >= 19:
        _number_uniq = Constraint('UNIQUE(number)', 'This extension number is already defined!')
    else:
        _sql_constraints = [
            ('number_uniq', 'UNIQUE(number)', 'This extension number is already defined!')
        ]

    @api.model
    def _dst_exten_field(self, dst):
        """Name of the back-link field on the destination record."""
        if dst._name == 'connect.user':
            return 'eightx8_exten'
        return 'exten' if 'exten' in dst._fields else None

    def _link_dst(self, dst, exten):
        if not dst:
            return
        field_name = self._dst_exten_field(dst)
        if field_name:
            dst[field_name] = exten

    @api.model
    def _search_name(self, operator, value):
        # The search box and the extension selector use this field. It shows
        # the number and the destination, so match both.
        negative = operator == '!=' or operator.startswith('not ')
        if negative:
            operator = '=' if operator == '!=' else operator[4:]
        domain = [('number', operator, value)]
        for model in self._fields['dst'].get_values(self.env):
            found = self.env[model].sudo().with_context(active_test=False).search(
                [('name', operator, value)])
            domain = ['|'] + domain + [
                '&', ('model', '=', model), ('res_id', 'in', found.ids)]
        return ['!'] + domain if negative else domain

    @api.depends('number', 'dst')
    def _get_name(self):
        for rec in self:
            try:
                rec.name = "{} <{}>".format(rec.number, rec.dst.name if rec.dst else '')
            except Exception:
                logger.exception('Exten name error:')
                rec.name = 'See Odoo Error Log'

    @api.depends('model')
    def _get_model_friendly(self):
        for rec in self:
            try:
                rec.model_friendly = dict(
                    self.env[self._name]._fields['dst'].selection).get(rec.model)
            except Exception:
                logger.exception('Exten Model friendly error:')
                rec.model_friendly = ''

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            self._check_number_available(vals.get('number'))
        res = super().create(vals_list)
        for record in res:
            if record.dst:
                self._link_dst(record.dst, record)
        return res

    def write(self, vals):
        # Capture where each extension points before the write, so a
        # destination it is moved away from can be told about it.
        moving = ('model' in vals) or ('res_id' in vals)
        previous = [(rec, rec._stored_dst()) for rec in self] if moving else []
        res = super().write(vals)
        for rec, dst in previous:
            if dst and dst != rec._stored_dst():
                self._link_dst(dst, False)
        for rec in self:
            if rec.dst:
                self._link_dst(rec.dst, rec)
        return res

    def _stored_dst(self):
        """The destination this extension points at, read from the columns
        (the `dst` Reference is computed and unstored and recomputes to
        None partway through _set_dst's write)."""
        self.ensure_one()
        if not self.model or not self.res_id or self.model not in self.env:
            return None
        return self.env[self.model].browse(self.res_id).exists()

    @api.model
    def _check_number_available(self, number):
        """Refuse a number another extension already carries, naming it."""
        if not number:
            return
        taken = self.search([('number', '=', number)], limit=1)
        if not taken:
            return
        if taken.dst:
            raise ValidationError(
                'Extension {} already exists and points to {}. Pick another '
                'number, or edit that extension.'.format(
                    number, taken.dst.display_name))
        raise ValidationError(
            'Extension {} already exists, with no destination set. Open it '
            'and set its destination instead of creating a second extension '
            'with the same number.'.format(number))

    @api.constrains('model', 'res_id')
    def _check_destination_available(self):
        """One destination, one extension."""
        for rec in self:
            if not rec.model or not rec.res_id:
                continue
            other = self.search([
                ('model', '=', rec.model),
                ('res_id', '=', rec.res_id),
                ('id', '!=', rec.id),
            ], limit=1)
            if other:
                raise ValidationError(
                    '{} is already reached on extension {}. Clear that '
                    "extension's destination first, or change its number, "
                    'instead of adding a second one.'.format(
                        rec.dst.display_name if rec.dst else rec.model,
                        other.number))

    def unlink(self):
        for rec in self:
            if rec.dst:
                self._link_dst(rec.dst, False)
        return super().unlink()

    def copy_data(self, default=None):
        default = dict(default or {})
        data_list = super().copy_data(default)
        taken = set(self.search([]).mapped('number'))
        # The copy is a spare number, not a second way to reach the same
        # place: a destination has exactly one extension.
        for source, vals in zip(self, data_list):
            vals.update(model=False, res_id=False)
            if default.get('number'):
                continue
            if not source.number.isdecimal():
                raise ValidationError(
                    'Create a new extension to assign a different number.')
            # Keep leading zeros: 0100 is followed by 0101, not 101.
            width = len(source.number)
            number = int(source.number) + 1
            while str(number).zfill(width) in taken:
                number += 1
            vals['number'] = str(number).zfill(width)
            taken.add(vals['number'])
        return data_list

    @api.depends('model', 'res_id')
    def _get_dst(self):
        for rec in self:
            if rec.model and rec.model in self.env:
                try:
                    rec.dst = '%s,%s' % (rec.model, rec.res_id or 0)
                    rec.dst_name = self.env[rec.model]._description
                except ValueError as e:
                    logger.error('Exten dst error: %s', e)
                    rec.dst = None
                    rec.dst_name = None
            else:
                rec.dst = None
                rec.dst_name = None

    def _set_dst(self):
        # Capture every destination before writing model/res_id: reading
        # rec.dst again after a write can transiently recompute to None
        # (non-stored Reference field), which broke the back-link and left
        # all but the first imported employee extension without a destination.
        for rec, dst in [(rec, rec.dst) for rec in self]:
            if dst:
                rec.write({'model': dst._name, 'res_id': dst.id})
                self._link_dst(dst, rec)
            else:
                rec.write({'model': False, 'res_id': False})

    @api.model
    def create_extension(self, rec, dst_model, current_exten=None):
        exten = current_exten
        if exten is None:
            exten = rec.exten if 'exten' in rec._fields else False
        return {
            'type': 'ir.actions.act_window',
            'res_model': self._name,
            'view_mode': 'form',
            'res_id': exten.id if exten else False,
            'target': 'new' if not exten else 'current',
            'context': {
                'default_dst': '{},{}'.format(dst_model, rec.id)
            }
        }

    def _render_dst(self, request=None, params=None):
        # connect.user is a shared ledger model, so its 8x8 render method
        # carries the eightx8_ prefix (connect_twilio owns render()).
        self.ensure_one()
        if self.dst._name == 'connect.user':
            return self.dst.eightx8_render(request=request, params=params)
        return self.dst.render(request=request, params=params)

    @api.depends('number', 'dst')
    def _get_dialplan(self):
        for rec in self:
            if not rec.dst:
                rec.dialplan = ''
                continue
            if rec.dst._name == 'connect.8x8.script' and rec.dst.code_type != 'json':
                # Opening the form must not run code that can write records.
                rec.dialplan = 'This script runs only during a call.'
                continue
            try:
                result = rec._render_dst({})
                rec.dialplan = str(result) if result else ''
            except Exception as e:
                logger.warning('Cannot render exten: %s', e)
                rec.dialplan = 'Render error (normal case with dynamic values)'

    @api.private
    def render(self, request=None, params=None):
        """Return the 8x8 callflow (JSON actions) reaching this extension."""
        self.ensure_one()
        if not self.dst:
            response = Callflow()
            response.say('Extension not configured!')
            response.hangup()
            return response
        # Copy before adding keys: a shared default {} would leak
        # ExtenID/ExtenNumber across calls.
        params = dict(params or {})
        params['ExtenID'] = self.id
        params['ExtenNumber'] = self.number
        return self._render_dst(request=request, params=params)
