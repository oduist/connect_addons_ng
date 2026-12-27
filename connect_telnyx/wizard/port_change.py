"""Ephemeral form for a single, reviewed port-in change."""
from odoo.addons.connect.compat import check_access
from datetime import timedelta

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError

from ..models.number_catalog import NUMBER
from ..models.order_requirement import _file_format
from ..models.port import PORT, INTERNAL, TERMINAL, _instant
from ..models.port_workflow import TASKS, REVIEW


SUBSCRIBER = ('entity', 'signer', 'billing_phone', 'account_number', 'street', 'city', 'region',
              'postal_code', 'country_id')
INPUTS = {'subscriber': SUBSCRIBER, 'date': ('cutover',), 'reply': ('body',),
          'loa': ('document',), 'invoice': ('document',)}


class PortChange(models.TransientModel):
    _name = PORT + '.change'
    _description = 'Review a Telnyx porting change'
    _transient_max_hours = 0.5

    port_id = fields.Many2one(PORT, required=True, readonly=True, ondelete='cascade')
    company_id = fields.Many2one(related='port_id.company_id', store=True, index=True)
    task = fields.Selection(TASKS, required=True, readonly=True)
    token = fields.Char(required=True, readonly=True)
    entity = fields.Char('Subscriber or company')
    signer = fields.Char('Authorized person')
    billing_phone = fields.Char('Billing number')
    account_number = fields.Char('Current carrier account')
    street = fields.Char()
    city = fields.Char()
    region = fields.Char('State or region')
    postal_code = fields.Char()
    country_id = fields.Many2one('res.country')
    cutover = fields.Datetime(string='Requested cutover')
    document = fields.Binary(attachment=False, string='File')
    body = fields.Text('Reply')
    overview = fields.Text(compute='_read_overview', string='Carrier information')
    can_send = fields.Boolean(compute='_compute_send')

    @api.model_create_multi
    def create(self, vals_list):
        if self.env.context.get('port_internal') is not INTERNAL:
            raise AccessError(REVIEW)
        return super().create(vals_list)

    def write(self, vals):
        self.ensure_one()
        if set(vals).difference(INPUTS.get(self.task, ())):
            raise AccessError(REVIEW)
        return super().write(vals)

    @api.depends('task', 'port_id.pending', 'port_id.state', 'port_id.operations_enabled')
    def _compute_send(self):
        for wizard in self:
            case = wizard.port_id
            wizard.can_send = bool(case.operations_enabled and not case.pending and case.state not in TERMINAL)

    def _local(self, when):
        return fields.Datetime.context_timestamp(self, when).strftime('%Y-%m-%d %H:%M %Z')

    @api.depends('task', 'port_id')
    def _read_overview(self):
        for wizard in self:
            wizard.overview = False
            if wizard.task not in ('date', 'reply') or not wizard.port_id:
                continue
            case = wizard.port_id
            check_access(case, 'read')
            if case.company_id != self.env.company:
                raise AccessError(REVIEW)
            settings = self.env['connect.settings']
            settings._telnyx_require_admin()
            settings._telnyx_check_binding()
            if settings._telnyx_identity() != case.account:
                raise AccessError(REVIEW)
            if wizard.task == 'date':
                windows = case._windows(settings)
                wizard.overview = '\n'.join('%s – %s' % (wizard._local(a), wizard._local(b))
                                             for a, b in windows) or 'No future cutover windows available.'
            else:
                comments = case._comments(settings)
                wizard.overview = '\n\n'.join(
                    '%s · %s\n%s' % (wizard._local(_instant(c['created_at'])),
                                      'You' if c.get('user_type') == 'user' else 'Telnyx', c['body'][:2500])
                    for c in comments) or 'No comments yet.'

    def _payload(self):
        if self.task == 'reply':
            body = (self.body or '').strip()
            if not body or len(body) > 1000:
                raise UserError('Enter a comment of up to 1000 characters.')
            return {'body': body}
        if self.task == 'date':
            if not self.cutover:
                raise UserError('Select a cutover time.')
            return {'activation_settings': {'foc_datetime_requested': self.cutover.isoformat() + 'Z'}}
        if self.task in ('loa', 'invoice'):
            # A pending value is cached per context. Store it before reading the full content.
            self.flush_recordset(['document'])
            data = self.with_context(bin_size=False, bin_size_document=False).document
            ext = _file_format(data)
            return {'file': data.decode('ascii') if isinstance(data, bytes) else data,
                    'filename': '%s.%s' % (self.task, ext)}
        if self.task != 'subscriber':
            raise UserError(REVIEW)
        values = {key: (self[key] or '').strip() for key in SUBSCRIBER if key != 'country_id'}
        if (not self.country_id.code or not NUMBER.fullmatch(values['billing_phone'])
                or any(not value or len(value) > 150 for key, value in values.items() if key != 'account_number')
                or len(values['account_number']) > 100):
            raise UserError('Complete the subscriber and address. Use an international billing number.')
        admin = {'entity_name': values['entity'], 'auth_person_name': values['signer'],
                 'billing_phone_number': values['billing_phone']}
        if values['account_number']:
            admin['account_number'] = values['account_number']
        address = {'street_address': values['street'], 'locality': values['city'],
                   'administrative_area': values['region'], 'postal_code': values['postal_code'],
                   'country_code': self.country_id.code}
        return {'end_user': {'admin': admin, 'location': address}}

    def action_send(self):
        self.ensure_one()
        check_access(self, 'write')
        if self.create_uid != self.env.user or self.create_date + timedelta(minutes=30) < fields.Datetime.now():
            raise AccessError(REVIEW)
        case = self.port_id
        case._lock()
        if self.token != case._review_token() or not self.can_send:
            raise UserError(REVIEW)
        action = case._stage(self.task, self._payload())
        self.unlink()
        return action
