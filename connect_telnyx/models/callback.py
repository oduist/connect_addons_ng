"""One assigned phone activity for a caller's confirmed request."""
from odoo import _ as translate
from odoo.addons.connect.compat import check_access
from datetime import datetime, timedelta, timezone
import re

from odoo import api, fields, models, release
from odoo.exceptions import AccessError, ValidationError

if release.version_info[0] >= 19:
    from odoo.models import Constraint

from .flow_graph import E164


ADMIN = 'connect.group_admin'
CALLBACK = 'connect.telnyx.callback'
TIMESTAMP = re.compile(r'\d{4}-\d\d-\d\dT\d\d:\d\d(?::\d\d)?(?:Z|[+-]\d\d:\d\d)')


def requested_time(value):
    if not value:
        return False
    if isinstance(value, str) and TIMESTAMP.fullmatch(value):
        try:
            when = datetime.fromisoformat(value.replace('Z', '+00:00')).astimezone(timezone.utc)
            when = when.replace(tzinfo=None)
            now = fields.Datetime.now()
            if now < when <= now + timedelta(days=366):
                return when
        except (ValueError, OverflowError):
            pass
    raise ValidationError('Confirm a future callback time with a UTC offset within the next year.')


class Callback(models.Model):
    _name = CALLBACK
    _description = 'Telnyx callback request'
    _inherit = ['mail.thread', 'mail.activity.mixin']
    _order = 'id desc'

    name = fields.Char(required=True, readonly=True)
    company_id = fields.Many2one('res.company', required=True, index=True, readonly=True)
    source_call_id = fields.Many2one('connect.call', required=True, index=True, ondelete='restrict',
                                     readonly=True, groups=ADMIN, copy=False)
    user_id = fields.Many2one('res.users', string='Assigned to', required=True, index=True, ondelete='restrict')
    phone = fields.Char(required=True, readonly=True)
    details = fields.Text(readonly=True, required=True)
    requested_at = fields.Datetime('Requested time', readonly=True)
    requested_iso = fields.Char('Original local time', readonly=True)
    queue_id = fields.Many2one('connect.telnyx.queue', index=True, readonly=True, copy=False,
                               ondelete='set null', groups=ADMIN)
    queue_due_at = fields.Datetime('Queue callback due', readonly=True, copy=False, index=True,
                                   help='Original deadline set when the caller left the queue.')
    queue_overdue = fields.Boolean('Overdue', compute='_compute_queue_overdue', search='_search_queue_overdue')
    resolution = fields.Text('Operator notes')
    deadline = fields.Date(compute='_compute_deadline', inverse='_set_deadline', string='Call by')
    state = fields.Selection([('open', 'Open'), ('closed', 'Closed')], compute='_compute_deadline',
                             search='_search_state')

    if release.version_info[0] >= 19:
        _one_per_call = Constraint('UNIQUE(source_call_id)', 'A callback already exists for this call.')
    else:
        _sql_constraints = [('one_per_call', 'UNIQUE(source_call_id)', 'A callback already exists for this call.')]

    def _phone_activities(self):
        return self.activity_ids.filtered(lambda act: act.activity_type_id.category == 'phonecall')

    @api.depends('queue_due_at', 'state')
    def _compute_queue_overdue(self):
        now = fields.Datetime.now()
        for rec in self:
            rec.queue_overdue = rec.state == 'open' and bool(rec.queue_due_at and rec.queue_due_at < now)

    @api.model
    def _search_queue_overdue(self, operator, value):
        if operator not in ('=', '!=', 'in', 'not in'):
            return NotImplemented
        choices = set(value) if operator in ('in', 'not in') else {value}
        if operator in ('!=', 'not in'):
            choices = {False, True} - choices
        if len(choices) != 1:
            return [] if choices else [('id', '=', 0)]
        return ([] if True in choices else ['!']) + [
            '&', ('state', '=', 'open'), '&', ('queue_due_at', '!=', False),
            ('queue_due_at', '<', fields.Datetime.now())]

    @api.depends('activity_ids.date_deadline', 'activity_ids.activity_type_id.category')
    def _compute_deadline(self):
        for rec in self:
            rec.deadline = min(rec._phone_activities().mapped('date_deadline'), default=False)
            rec.state = 'open' if rec.deadline else 'closed'

    @api.model
    def _search_state(self, operator, value):
        if operator not in ('=', '!=', 'in', 'not in'):
            return NotImplemented
        values = set(value) if operator in ('in', 'not in') else {value}
        if operator in ('!=', 'not in'):
            values = {'open', 'closed'} - values
        if not values.intersection({'open', 'closed'}):
            return [('id', '=', 0)]
        if values.issuperset({'open', 'closed'}):
            return []
        # Completed activities are unlinked in Odoo 16.
        activities = self.env['mail.activity'].search([
            ('res_model', '=', self._name), ('activity_type_id.category', '=', 'phonecall')])
        return [('id', 'in' if 'open' in values else 'not in', activities.mapped('res_id'))]

    def _set_deadline(self):
        for rec in self:
            activities = rec._phone_activities()
            if not rec.deadline or len(activities) != 1:
                raise ValidationError('Reschedule one active phone activity at a time.')
            activities.write({'date_deadline': rec.deadline})

    @api.constrains('user_id', 'company_id')
    def _check_operator(self):
        for rec in self:
            user = rec.user_id.sudo()
            if (not user.active or user.share or rec.company_id not in user.company_ids
                    or not self.env['connect.user'].sudo().search_count([('user', '=', user.id)])
                    or not (user.has_group('connect.group_user') or user.has_group(ADMIN))):
                raise ValidationError('Assign the callback to an active Connect user in the call company.')

    def write(self, vals):
        if not self.env.su and not self.env.user.has_group(ADMIN) and set(vals) - {'resolution', 'deadline'}:
            raise AccessError('You can only process or reschedule your own callback requests.')
        result = super().write(vals)
        if 'user_id' in vals:
            for rec in self:
                rec._phone_activities().write({'user_id': rec.user_id.id})
        return result

    def action_finish(self):
        self.ensure_one()
        check_access(self, 'write')
        activities = self._phone_activities()
        if len(activities) != 1 or not (self.resolution or '').strip():
            raise ValidationError('Enter the result of the call before closing one active request.')
        activities.action_feedback(feedback=self.resolution.strip())
        return True

    @api.model
    def _from_assistant(self, assistant, call, title, details, when):
        """Never trust a destination, assignee or company supplied by the LLM."""
        call = call.sudo()
        if not call or not assistant.active or call.telnyx_ai_assistant != assistant:
            raise ValidationError('Cannot identify the call for this assistant.')
        employee = call.telnyx_ai_fallback_user or assistant.callback_employee
        return self._assign_callback(call, employee, title, details, when)

    @api.model
    def _from_queue(self, queue, call):
        # Translations read the language from this local name before Odoo 18.
        context = {'lang': queue.callback_employee.user.lang}  # noqa: F841
        title = translate('Callback from %s', queue.name)
        details = translate('The caller left the queue and requested a return call within %s minutes.',
                              queue.callback_minutes)
        return self._assign_callback(call, queue.callback_employee, title, details, False, queue=queue)

    @api.model
    def _assign_callback(self, call, employee, title, details, when, *, queue=None):
        call.flush_recordset()
        self.env.cr.execute('SELECT id FROM connect_call WHERE id = %s FOR UPDATE', [call.id])
        if not self.env.cr.fetchone():
            raise ValidationError('This call is unavailable.')
        existing = self.sudo().search([('source_call_id', '=', call.id)], limit=1)
        if existing:
            return existing, False
        company = call._telnyx_route_company()
        number = call.caller if call.direction == 'incoming' else call.called if call.direction == 'outgoing' else ''
        if (not company or not employee or not employee._telnyx_eligible_for_call(call)
                or not E164.fullmatch(number or '')):
            raise ValidationError('Cannot confirm the callback number or a responsible operator for this company.')
        appointment = requested_time(when)
        due = fields.Datetime.now() + timedelta(minutes=queue.callback_minutes) if queue else False
        user = employee.user
        deadline = fields.Datetime.context_timestamp(
            self.with_context(tz=user.tz or 'UTC'), appointment or due or fields.Datetime.now()).date()
        request = self.sudo().with_company(company).create({
            'name': title, 'source_call_id': call.id, 'company_id': company.id,
            'phone': number, 'user_id': user.id, 'details': details,
            'requested_at': appointment, 'requested_iso': when or False,
            'queue_id': queue.id if queue else False, 'queue_due_at': due,
        })
        request.activity_schedule('mail.mail_activity_data_call', date_deadline=deadline,
                                  summary=title, user_id=user.id)
        return request, True


class CallbackActivity(models.Model):
    _inherit = 'mail.activity'

    @api.constrains('user_id', 'res_id', 'res_model_id', 'activity_type_id')
    def _check_callback_operator(self):
        for activity in self.filtered(lambda act: act.res_model == CALLBACK):
            request = self.env[CALLBACK].browse(activity.res_id)
            if activity.user_id != request.user_id:
                raise ValidationError('Reassign the callback request before assigning its activities.')
