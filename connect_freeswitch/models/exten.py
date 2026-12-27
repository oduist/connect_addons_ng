import logging
import re
from markupsafe import escape
from odoo import fields, models, api, release
from odoo.exceptions import ValidationError
if release.version_info[0] >= 19:
    from odoo.models import Constraint

logger = logging.getLogger(__name__)


def plain_number(number):
    """The number, or an empty string for a dial pattern such as 98[45]9.

    Nobody can call a pattern back, and a trunk may reject it as caller ID.
    """
    return number if re.fullmatch(r'[0-9A-Za-z*#+]+', number or '') else ''


class Exten(models.Model):
    _name = 'connect.freeswitch.exten'
    _description = 'FreeSWITCH Extension'
    _order = 'number'

    name = fields.Char(compute='_get_name', copy=False)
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
            ('connect.freeswitch.callflow', 'Call Flow'),
            ('connect.freeswitch.endpoint', 'Endpoint'),
            ('connect.fs_fifo', 'FS Queue'),
        ],
        compute='_get_dst', inverse='_set_dst')
    dst_name = fields.Char(compute='_get_dst')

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
            return 'freeswitch_exten'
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

    @api.constrains('number', 'model', 'res_id')
    def _check_endpoint_login(self):
        """Refuse a number that is the SIP login of someone else's handset."""
        for rec in self:
            endpoint = self.env['connect.freeswitch.endpoint'].sudo().search(
                [('auth_user', '=', rec.number)], limit=1)
            if endpoint and endpoint._captured_extension() == rec:
                raise ValidationError(
                    'Extension {} is the SIP login of endpoint {}, which would '
                    'receive its calls. Change that login first.'.format(
                        rec.number, endpoint.display_name))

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
        # place: a destination has exactly one extension
        # (_check_destination_available), so carrying the original's over
        # would make every duplicate fail.
        for source, vals in zip(self, data_list):
            if not source.number.isdecimal():
                raise ValidationError('Create a new extension to assign a different dial pattern.')
            number = int(source.number) + 1
            while str(number) in taken:
                number += 1
            taken.add(str(number))
            vals.update(number=str(number), model=False, res_id=False)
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

    @api.model
    def _find_by_dialed_number(self, destination):
        """Extension for a dialed number: exact number first, then patterns."""
        exten = self.search([('number', '=', destination)], limit=1)
        if exten:
            return exten
        for candidate in self.search([]):
            try:
                if re.fullmatch(candidate.number, destination):
                    return candidate
            except re.error:
                continue
        return self.browse()

    def _dialed_number(self, params):
        """Number the rendered condition has to match.

        The controller also accepts an extension number as a pattern. The
        condition is rendered escaped, so it needs the number actually dialed.
        """
        self.ensure_one()
        dialed = (params or {}).get('Hunt-Destination-Number') or (
            params or {}).get('Caller-Destination-Number')
        if dialed and dialed != self.number:
            try:
                if re.fullmatch(self.number, dialed):
                    return dialed
            except re.error:
                pass
        return self.number

    @api.model
    def _already_recording(self, params):
        """Whether an earlier step left a recording running.

        A ring group only sets the answer hook, which fires when a fallback
        queue answers the caller.
        """
        params = params or {}
        state = params.get('variable_odoo_recording_state')
        if state:
            return state == 'on'
        return 'record_session' in (params.get('variable_execute_on_answer') or '')

    @api.model
    def _record_now(self, params):
        """Whether automatic recording must start without waiting for answer.

        execute_on_answer never fires for a caller an IVR, a queue or a
        schedule prompt has already answered.
        """
        return ((params or {}).get('Answer-State') == 'answered'
                and not self._already_recording(params))

    @api.private
    def generate_dialplan(self, params):
        """Generate FreeSWITCH dialplan XML for this extension."""
        self.ensure_one()
        if not self.dst:
            number = escape(re.escape(self._dialed_number(params)))
            return ('<extension name="ext_{number}">'
                    '<condition field="destination_number" expression="^{number}$">'
                    '<action application="respond" data="404"/>'
                    '</condition></extension>').format(number=number)

        return self.dst.generate_dialplan(params, exten=self)
