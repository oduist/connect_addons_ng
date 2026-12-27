# -*- coding: utf-8 -*-
import logging
import re
from odoo import fields, models, api, release
from odoo.exceptions import ValidationError
if release.version_info[0] >= 19:
    from odoo.models import Constraint
from .texml_response import VoiceResponse

logger = logging.getLogger(__name__)


class Exten(models.Model):
    _name = 'connect.telnyx.exten'
    _description = 'Telnyx Extension'
    _order = 'number'

    name = fields.Char(compute='_get_name', copy=False)
    number = fields.Char('Extension Number', required=True, copy=False)
    mailboxes = fields.One2many('connect.telnyx.mailbox', 'exten', readonly=True)
    queues = fields.One2many('connect.telnyx.queue', 'exten', readonly=True)
    ring_groups = fields.One2many('connect.telnyx.ring_group', 'exten', readonly=True)
    model = fields.Char('AppModel')
    model_friendly = fields.Char('Model', compute='_get_model_friendly', store=True, copy=False)
    res_id = fields.Integer()
    dst = fields.Reference(
        string='Destination',
        ondelete='cascade',
        required=False,
        selection=[
            ('connect.user', 'User'),
            ('connect.telnyx.callflow', 'Call Flow'),
            ('connect.telnyx.ring_group', 'Ring Group'),
            ('connect.telnyx.queue', 'Queue'),
            ('connect.telnyx.mailbox', 'Mailbox'),
            ('connect.telnyx.texml', 'TeXML'),
            ('connect.telnyx.ai_assistant', 'AI Assistant'),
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
            return 'telnyx_exten'
        return 'exten' if 'exten' in dst._fields else None

    def _link_dst(self, dst, exten):
        if not dst:
            return
        field_name = self._dst_exten_field(dst)
        if field_name:
            dst[field_name] = exten

    @api.depends('number', 'dst')
    def _get_name(self):
        for rec in self:
            if not rec.number:
                rec.name = False
                continue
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
        """The destination this extension points at, read from the columns.

        Not from the `dst` Reference: it is computed and unstored, and
        recomputes to None partway through _set_dst's write -- exactly when
        write() has to unlink the destination being left behind. Reading
        `dst` there silently did nothing, so moving an extension to another
        user, or clearing its destination, left the first user still
        naming it: a stale extension number on the record the caller ID and
        the directory read.
        """
        self.ensure_one()
        if not self.model or not self.res_id or self.model not in self.env:
            return None
        return self.env[self.model].browse(self.res_id).exists()

    @api.model
    def _repair_dst_links(self):
        """Point each destination back at the extension that reaches it.

        Builds before the _set_dst fix stored model/res_id on the extension
        but never wrote the back-link on the destination, so the list
        showed "1001 -> user" while the user still had no extension number
        and every inbound number routed to them answered 404. Saving the
        extension again does not help (an unchanged destination is not
        sent), so the upgrade migration runs it once. Idempotent; a destination
        whose back-link already points at an extension that reaches it is
        left alone.
        """
        for rec in self.search([('model', '!=', False), ('res_id', '!=', 0)]):
            dst = rec._stored_dst()
            if not dst:
                continue
            field_name = self._dst_exten_field(dst)
            if not field_name:
                continue
            current = dst[field_name]
            if current == rec or (current and current._stored_dst() == dst):
                continue
            dst[field_name] = rec

    @api.model
    def _check_number_available(self, number):
        """Refuse a number another extension already carries.

        The UNIQUE constraint says the same thing, but only at flush time
        and only about a column. Raising here names the extension that is
        in the way -- and closes the hole it left: an extension whose
        destination happened to be empty used to be rewritten with the new
        values and returned in place of the record the caller asked to
        create, so assigning a number quietly took over an existing
        extension.
        """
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

    def _number_pattern(self):
        self.ensure_one()
        if self.number.startswith('*'):
            return None
        expression = ('\\' if self.number.startswith('+') else '') + self.number
        try:
            return re.compile('^' + expression + '$')
        except (re.error, OverflowError, RecursionError):
            return None

    @api.constrains('number')
    def _validate_pattern(self):
        for line in self:
            if not line.number.startswith('*') and not line._number_pattern():
                raise ValidationError('Invalid extension pattern. Check the extension number.')

    def _matches_number(self, number):
        pattern = self._number_pattern()
        return bool(pattern and pattern.fullmatch(number))

    @api.constrains('model', 'res_id')
    def _check_destination_available(self):
        """One destination, one extension.

        write() used to enforce this by clearing `res_id` on whichever
        extension already pointed at the destination, silently: giving a
        user a second extension moved their phone onto it and left the
        first one behind, still naming them, so two extensions claimed the
        same person. Say it instead, and let the admin free the old
        extension on purpose.
        """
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
        for source, vals in zip(self, data_list):
            vals.update(model=False, res_id=False)
            if default.get('number'):
                continue
            if not source.number.isdecimal():
                raise ValidationError('Create a new extension to assign a different dial pattern.')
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

    def _check_inline_dial(self, fallback=False):
        """Inline TeXML is prepared before the provider assigns a call ID."""
        self.ensure_one()
        message = {
            'connect.telnyx.queue': 'Dial the queue extension directly from your phone instead of click-to-call.',
            'connect.telnyx.ring_group': 'Dial the ring group extension directly from your phone.',
            'connect.telnyx.mailbox': 'Dial the mailbox extension directly from your phone.',
        }.get(self.model)
        if self.model == 'connect.telnyx.callflow':
            flow = self._stored_dst().sudo()
            version = flow.published_version_id
            if flow.ring_group:
                message = 'Dial the ring group call flow directly from your phone.'
            elif version and not (len(version.graph) == 2 and any(n['type'] == 'form' for n in version.graph)):
                message = 'Dial the call flow extension directly from your phone.'
        if message:
            if fallback:
                message = 'Dial this employee directly from your phone to reach the fallback extension.'
            raise ValidationError(message)

    def _render_dst(self, request=None, params=None):
        # connect.user is a shared ledger model, so its Telnyx render
        # method carries the telnyx_ prefix (connect_twilio owns render()).
        self.ensure_one()
        if self.dst._name == 'connect.user':
            return self.dst.telnyx_render(request=request, params=params)
        return self.dst.render(request=request, params=params)

    @api.depends('number', 'dst')
    def _get_dialplan(self):
        for rec in self:
            if not rec.dst:
                rec.dialplan = ''
                continue
            try:
                result = rec._render_dst({})
                rec.dialplan = str(result) if result else ''
            except Exception as e:
                logger.warning('Cannot render exten: %s', e)
                rec.dialplan = 'Render error (normal case with dynamic values)'

    @api.private
    def render(self, request=None, params=None):
        self.ensure_one()
        if not self.dst:
            response = VoiceResponse()
            response.say('Extension not configured!')
            return response.to_xml()
        # Copy before adding keys: a shared default {} would leak
        # ExtenID/ExtenNumber across calls.
        params = dict(params or {})
        params['ExtenID'] = self.id
        params['ExtenNumber'] = self.number
        return self._render_dst(request=request, params=params)
