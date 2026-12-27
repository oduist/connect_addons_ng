"""PINs are checked before issuing a browser credential, never by the assistant."""
from odoo import _ as translate
from odoo.addons.connect.compat import check_access
import hashlib
import re
import secrets
from datetime import timedelta

from odoo import SUPERUSER_ID, api, fields, models, tools
from odoo.exceptions import UserError

from .session import HANGUP, VISITOR
from .settings import ADMIN

PRIVATE = 'base.group_no_one'


class Employee(models.Model):
    _inherit = 'connect.user'

    desk_digest = fields.Char(groups=PRIVATE, copy=False, readonly=True, index=True)
    desk_enabled = fields.Boolean('Sales Desk PIN issued', compute='_compute_desk_enabled', groups=ADMIN)

    @api.depends('desk_digest')
    def _compute_desk_enabled(self):
        for employee in self:
            employee.desk_enabled = bool(employee.sudo().desk_digest)

    @api.model
    def _desk_digest(self, pin):
        # The PIN is the lookup key as well as a secret. Use a per-database salt.
        salt = tools.hmac(self.sudo().env, 'connect.telnyx.website.pin', 'v1').encode()
        return hashlib.scrypt(pin.encode('ascii'), salt=salt, n=2**15, r=8, p=3,
                              maxmem=64 * 1024 * 1024, dklen=32).hex()

    def action_issue_desk_pin(self):
        self.ensure_one()
        self.env['connect.settings']._telnyx_require_admin()
        check_access(self, 'write')
        if not self.sudo()._desk_eligible(self.env.company):
            raise UserError(translate('Choose an active Connect employee in this company.'))
        while True:
            pin = f'{secrets.randbelow(10**8):08d}'
            digest = self._desk_digest(pin)
            if not self.sudo().with_context(active_test=False).search_count([('desk_digest', '=', digest)]):
                break
        self.sudo().desk_digest = digest
        return {'type': 'ir.actions.client', 'tag': 'display_notification', 'params': {
            'title': translate('Sales Desk PIN · shown once'),
            'message': pin, 'type': 'success', 'sticky': True,
            'next': {'type': 'ir.actions.client', 'tag': 'connect_telnyx.soft_reload'},
        }}

    def action_revoke_desk_pin(self):
        self.ensure_one()
        self.env['connect.settings']._telnyx_require_admin()
        check_access(self, 'write')
        self.sudo().desk_digest = False
        return {'type': 'ir.actions.client', 'tag': 'reload'}

    def write(self, vals):
        revoke = self if vals.get('active') is False else self.browse()
        if 'user' in vals:
            revoke |= self.filtered(lambda row: row.user.id != vals['user'])
        result = super().write(vals)
        if revoke:
            revoke.sudo().filtered('desk_digest').write({'desk_digest': False})
        return result

    def _desk_eligible(self, company):
        return (len(self) == 1 and self.active and self.user.active and not self.user.share
                and self.user.id != SUPERUSER_ID and company in self.sudo().user.company_ids
                and self.user.has_group('connect.group_user'))


class Number(models.Model):
    _inherit = 'connect.telnyx.number'

    desk_assistant_id = fields.Many2one(
        'connect.telnyx.ai_assistant', 'Sales Desk assistant', groups=ADMIN, copy=False,
        help='Enable /telnyx/sales-desk on the selected websites independently of visitor routing.')

    def _desk_assistant(self):
        assistant = self.sudo().desk_assistant_id
        if (assistant and assistant.active and assistant.sid and assistant.receptionist_mode == 'employee'
                and assistant.employee_login == 'website' and assistant.employee_company_id == self.routing_company_id):
            return assistant
        return assistant.browse()


class DeskSession(models.Model):
    _inherit = 'connect.telnyx.website.session'

    desk_attempt = fields.Boolean(copy=False, readonly=True)
    desk_employee_id = fields.Many2one('connect.user', ondelete='set null', copy=False, readonly=True, groups=PRIVATE)
    desk_proof = fields.Char(copy=False, readonly=True, groups=PRIVATE)

    def _desk_sign_in(self, pin):
        # Serialize the global failed-attempt budget, including across sites.
        self.env.cr.execute('UPDATE connect_settings SET write_date = write_date')
        now = fields.Datetime.now()
        failed = [('desk_attempt', '=', True), ('desk_proof', '=', False)]
        recent = failed + [('create_date', '>=', now - timedelta(minutes=15))]
        if (self.search_count(recent + [('address', '=', self.address)], limit=5) >= 5
                or self.search_count(recent + [('website_id', '=', self.website_id.id)], limit=12) >= 12
                or self.search_count(failed + [('create_date', '>=', now - timedelta(days=1))], limit=50) >= 50):
            return 'rate'
        self.desk_attempt = True
        assistant = self.number_id._desk_assistant()
        if not assistant or not re.fullmatch('[0-9]{8}', pin):
            return 'invalid_pin'
        employees = self.env['connect.user']
        employee = employees.search([('desk_digest', '=', employees._desk_digest(pin))], limit=2)
        if not employee._desk_eligible(self.company_id) or employee not in assistant.employee_ids:
            return 'invalid_pin'
        self.desk_employee_id = employee
        self.desk_proof = self._desk_binding(assistant)
        return None

    def _desk_binding(self, assistant):
        employee = self.desk_employee_id
        return tools.hmac(self.env, 'connect.telnyx.website.desk', (
            self.env['connect.settings']._telnyx_installation_key(), self.id, self.ticket, self.browser,
            self.website_id.id, self.company_id.id, self.number_id.id, self.phone, assistant.id, assistant.sid,
            employee.id, employee.user.id, employee.desk_digest))

    def _desk_authorized(self):
        assistant = self.number_id._desk_assistant()
        employee = self.desk_employee_id
        return (self.desk_attempt and assistant and self.desk_proof and employee.desk_digest
                and self.create_date > fields.Datetime.now() - timedelta(minutes=30)
                and self.website_id.company_id == self.company_id and self.number_id == self.website_id._telnyx_route()
                and self.phone == self.number_id.phone_number and employee._desk_eligible(self.company_id)
                and employee in assistant.employee_ids and self.desk_proof == self._desk_binding(assistant))


class Assistant(models.Model):
    _inherit = 'connect.telnyx.ai_assistant'

    employee_login = fields.Selection(selection_add=[('website', 'Website PIN')], ondelete={'website': 'set default'})

    def _desk_root(self, call, sid):
        sessions = self.env['connect.telnyx.website.session'].sudo()
        if (not call or not sid or call.telnyx_call_sid != sid or call.caller != VISITOR
                or not call.telnyx_website_id or call.direction != 'incoming'):
            return sessions
        guest = sessions.search([('sid', '=', sid), ('call_id', '=', call.id), ('started', '=', True),
                                 ('routed', '=', True), ('desk_attempt', '=', True)], limit=2)
        if (len(guest) != 1 or guest.website_id != call.telnyx_website_id or guest.phone != call.called
                or guest.connection != self.env['connect.settings'].sudo().get_param('telnyx_website_connection')
                or guest.number_id._desk_assistant() != self or not guest._desk_authorized()):
            return sessions
        return guest

    @api.private
    def render(self, request=None, params=None):
        if self.receptionist_mode == 'employee' and self.employee_login == 'website':
            sid = (request or {}).get('CallSid')
            call = self.env['connect.call']._telnyx_call_for_sid(sid)
            if not self._desk_root(call, sid):
                return HANGUP
        return super().render(request=request, params=params)

    def _employee_identity(self, call, sid):
        if self.employee_login != 'website':
            return super()._employee_identity(call, sid)
        guest = self._desk_root(call, sid)
        return guest.desk_employee_id, guest.desk_proof
