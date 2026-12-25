"""Explicit administration of Twilio Messaging Services."""

from odoo.addons.connect import compat
import re

from odoo import api, fields, models, release
from odoo.exceptions import AccessError, UserError, ValidationError

from .catalog import ADMIN, REVIEW_LIFETIME, check_rows, review_values
from .routing import shown
from .twilio_api import (
    account_sid, callback_url, message_fallback, messaging_client, paid_request, read_pages,
    request, require_admin, revision, valid_sid, validate_origin, verified_callbacks,
)

SERVICE = 'connect.twilio.messaging.service'
MEMBER = 'connect.twilio.messaging.sender'
OPTIONS = ('friendly_name', 'usecase', 'sticky_sender', 'area_code_geomatch',
           'smart_encoding', 'mms_converter', 'validity_period')
ROUTES = ('use_inbound_webhook_on_number', 'inbound_request_url', 'inbound_method',
          'fallback_url', 'fallback_method', 'status_callback')
PURPOSES = ('notifications', 'marketing', 'verification', 'discussion', 'poll', 'undeclared')
PROTECTED = {'sid', 'account_sid', 'region', 'created_here', 'read_at', 'route_summary', 'sender_ids',
             'review_preview', 'review_revision', 'review_checked', 'review_reviewer'}


def current(env):
    settings = env['connect.settings']
    account = account_sid(env)
    if not valid_sid(account, 'AC'):
        raise ValidationError('Configure a valid Twilio Account SID.')
    return account, settings.get_param('twilio_region') or 'us1'


def verify(row, account, prefix, sid=None):
    if (not row or row.account_sid != account or not valid_sid(row.sid, prefix)
            or sid and row.sid != sid):
        raise UserError('Twilio returned a different account or resource. Refresh before continuing.')
    return row


def changes(values, snapshot):
    def display(key, value):
        if isinstance(value, bool):
            return 'on' if value else 'off'
        return shown(key, value)

    return '\n'.join('%s    %s → %s' % (key, display(key, snapshot.get(key)), display(key, value))
                     for key, value in values.items())


def describe(row):
    return {key: getattr(row, key) for key in (*OPTIONS, *ROUTES, 'date_updated', 'us_app_to_person_registered')}


class ServiceSettings(models.Model):
    _inherit = 'connect.settings'

    twilio_message_fallback_url = fields.Char(
        'Twilio messaging fallback URL', groups=ADMIN, copy=False,
        help='Public HTTPS base URL for a second endpoint serving the same Connect database. '
             'If empty, use the shared Connect API fallback if configured.')
    twilio_manage_services = fields.Boolean('Allow Messaging Service changes in Twilio', groups=ADMIN)
    twilio_service_query = fields.Char('Service name or sender SID', groups=ADMIN, copy=False)
    twilio_short_code_filter = fields.Char('Short code', groups=ADMIN, copy=False)
    twilio_short_label_filter = fields.Char('Short code name', size=64, groups=ADMIN, copy=False)
    twilio_service_lookup = fields.Char('Service to link', groups=ADMIN, copy=False)
    twilio_service_inventory = fields.Text('Account inventory', readonly=True, copy=False, groups=ADMIN)

    @api.constrains('twilio_message_fallback_url')
    def _check_message_fallback(self):
        for rec in self:
            if rec.twilio_message_fallback_url:
                validate_origin(rec.twilio_message_fallback_url)

    def action_twilio_service_inventory(self):
        require_admin(self)
        self.ensure_one()
        account, region = current(self.env)
        client = messaging_client(self, services=True)
        query = (self.twilio_service_query or '').strip()
        filters = {}
        if valid_sid(query, '(?:PN|SC|AI|XE)'):
            filters['sender_sid_query'] = query
        elif query:
            if not 3 <= len(query) <= 255:
                raise ValidationError('Search by at least three characters of a name or by sender SID.')
            filters['friendly_name_query'] = query
        rows = read_pages(client.messaging.v1.services, 'Messaging Services', **filters)
        codes = [] if query else read_pages(client.short_codes, 'account short codes')
        lines = ['%s · %s · Services found · %s' % (account, region, len(rows))]
        lines.extend('%s   %s' % (r.sid, r.friendly_name) for r in check_rows(rows, 'MG', account, 'service'))
        if not query:
            lines.append('Short codes in this account')
            lines.extend('%s   %s   %s' % (r.sid, r.short_code, r.friendly_name)
                         for r in check_rows(codes, 'SC', account, 'short code'))
        self.twilio_service_inventory = '\n'.join(lines)
        return True

    def action_twilio_short_inventory(self):
        require_admin(self)
        self.ensure_one()
        account, region = current(self.env)
        filters = {}
        code = (self.twilio_short_code_filter or '').strip()
        label = (self.twilio_short_label_filter or '').strip()
        if code:
            if not re.fullmatch('[0-9]+', code):
                raise ValidationError('Enter the short code as digits, including any leading zero.')
            filters['short_code'] = code
        if label:
            filters['friendly_name'] = label
        client = messaging_client(self, services=True)
        rows = read_pages(client.short_codes, 'account short codes', **filters)
        codes = check_rows(rows, 'SC', account, 'short code')
        lines = ['%s · %s · Short codes found · %s' % (account, region, len(codes))]
        lines.extend('%s   %s   %s' % (r.sid, r.short_code, r.friendly_name) for r in codes)
        self.twilio_service_inventory = '\n'.join(lines)
        return True

    def action_twilio_link_service(self):
        require_admin(self)
        self.ensure_one()
        account, region = current(self.env)
        sid = (self.twilio_service_lookup or '').strip()
        if not valid_sid(sid, 'MG'):
            raise ValidationError('Enter an MG Messaging Service SID.')
        services = self.env[SERVICE]
        record = services.search([('account_sid', '=', account), ('region', '=', region), ('sid', '=', sid)])
        if record:
            record._check_service()
        else:
            api_ref = messaging_client(self, services=True).messaging.v1.services(sid)
            row = verify(request('Messaging Service lookup', api_ref.fetch), account, 'MG', sid)
            record = services.create({'friendly_name': row.friendly_name})
            record._adopt(row)
        return {'type': 'ir.actions.act_window', 'res_model': SERVICE, 'res_id': record.id,
                'name': 'Messaging Service', 'views': [(False, 'form')], 'target': 'current'}


class MessagingService(models.Model):
    _name = SERVICE
    _description = 'Twilio Messaging Service'
    _rec_name = 'friendly_name'
    _order = 'friendly_name, id'

    company_id = fields.Many2one('res.company', required=True, default=lambda self: self.env.company,
                                 ondelete='restrict', index=True)
    account_sid = fields.Char('Account SID', required=True, readonly=True, copy=False)
    region = fields.Char(required=True, readonly=True, copy=False,
                         default=lambda self: self.env['connect.settings'].get_param('twilio_region') or 'us1')
    sid = fields.Char('Messaging Service SID', readonly=True, copy=False)
    created_here = fields.Boolean('Created by Connect', readonly=True, copy=False)
    read_at = fields.Datetime('Last service refresh', readonly=True, copy=False)
    route_summary = fields.Text('Current routing', readonly=True, copy=False)
    sender_ids = fields.One2many(MEMBER, 'service_id', string='Sender pool', readonly=True, copy=False)

    friendly_name = fields.Char('Name', required=True, size=255)
    usecase = fields.Selection([(key, key.title()) for key in PURPOSES], 'Use case', default='undeclared')
    sticky_sender = fields.Boolean('Sticky sender', default=True)
    area_code_geomatch = fields.Boolean('Match area code', default=True)
    smart_encoding = fields.Boolean('Smart encoding')
    mms_converter = fields.Boolean('MMS converter')
    validity_period = fields.Integer('Validity (seconds)', default=36000, required=True)
    inbound_mode = fields.Selection([
        ('keep', 'Keep current inbound routing'), ('number', 'Use each sender’s own webhook'),
        ('connect', 'Use Connect for the pool')], string='Inbound routing', required=True, default='keep', copy=False)
    keep_fallback = fields.Boolean('Keep existing fallback if Connect has none', copy=False,
        help='The existing fallback can receive message content when the Connect callback fails.')
    publish_status = fields.Boolean('Send service delivery updates to Connect', copy=False)
    operation = fields.Selection([
        ('options', 'Service options'), ('routing', 'Inbound routing and delivery callbacks'),
        ('add', 'Add a sender'), ('remove', 'Remove a sender from the pool'),
        ('short_route', 'Connect one short code'), ('short_name', 'Rename one short code'),
        ('delete', 'Delete the empty service from Twilio'),
    ], required=True, default='options', copy=False)
    review_preview = fields.Text('Review', readonly=True, copy=False)
    review_revision = fields.Char(readonly=True, copy=False)
    review_checked = fields.Datetime(readonly=True, copy=False)
    review_reviewer = fields.Many2one('res.users', readonly=True, copy=False)
    review_blocker = fields.Char('Publication unavailable', compute='_compute_review_blocker')

    @api.depends_context('uid')
    @api.depends('review_revision', 'review_reviewer', 'review_checked', 'operation')
    def _compute_review_blocker(self):
        # The form is informative. Every condition is rechecked server-side
        # on submission even if a browser was left open during a change.
        settings = self.env['connect.settings']
        now = fields.Datetime.now()
        for service in self:
            reason = False
            if service.review_revision:
                if service.review_reviewer != self.env.user:
                    reason = 'This review was made by another administrator. Select Review Again to make your own.'
                elif not service.review_checked or service.review_checked + REVIEW_LIFETIME < now:
                    reason = 'This review has expired. Select Review Again.'
                elif not settings.get_param('twilio_manage_services'):
                    reason = 'Preview only. To apply, enable Messaging Service changes in Twilio settings.'
                elif service.operation == 'links' and not settings.get_param('twilio_manage_links'):
                    reason = 'Preview only. Enable domain and certificate changes in Messaging Services settings.'
                elif service.operation in ('routing', 'short_route') and not (
                        settings.get_param('twilio_allow_routing') and settings.get_param('twilio_verify_requests')):
                    reason = 'Preview only. Check routing permissions and webhook verification in Twilio settings.'
            service.review_blocker = reason

    if release.version_info[0] >= 19:
        _account_service = models.Constraint('UNIQUE(account_sid, region, sid)', 'This service is already linked.')
    else:
        _sql_constraints = [('account_service', 'UNIQUE(account_sid, region, sid)', 'This service is already linked.')]

    @api.constrains('friendly_name', 'validity_period')
    def _check_options(self):
        for rec in self:
            if not (rec.friendly_name or '').strip() or not 1 <= rec.validity_period <= 36000:
                raise ValidationError('Enter a name and a validity period of 1 to 36,000 seconds.')

    def _protected_fields(self):
        return PROTECTED

    @api.model_create_multi
    def create(self, vals_list):
        require_admin(self, 'create')
        protected = self._protected_fields()
        if (any(protected.intersection(vals) for vals in vals_list)
                or any('default_' + key in self.env.context for key in protected)):
            raise AccessError('Use Link Service to attach an existing Messaging Service.')
        account, region = current(self.env)
        records = super().create([dict(vals, account_sid=account, region=region) for vals in vals_list])
        if any(rec.company_id not in self.env.companies for rec in records):
            raise AccessError('Select an active company.')
        return records

    def write(self, vals):
        if self._protected_fields().intersection(vals) or 'company_id' in vals:
            raise AccessError('Use the Messaging Service actions to change the binding.')
        return self._save_service(vals)

    def _save_service(self, values, notice=False):
        return super().write(dict(values, **review_values(self, 'review', False, notice)))

    @api.ondelete(at_uninstall=False)
    def _unlink_if_bound(self):
        if any(self.mapped('sid')):
            raise UserError('Unlink the service locally before deleting its draft.')

    def _lock_service(self):
        self.ensure_one()
        require_admin(self)
        self.env.cr.execute('SELECT id FROM connect_twilio_messaging_service WHERE id = %s FOR UPDATE', (self.id,))
        if not self.env.cr.fetchone():
            raise UserError('Reopen the service to continue.')

    def _check_service(self, *, draft=False):
        self.ensure_one()
        require_admin(self)
        if self.company_id not in self.env.companies:
            raise AccessError('Switch to the company that owns this service.')
        if (self.account_sid, self.region) != current(self.env) or not (draft or valid_sid(self.sid, 'MG')):
            raise ValidationError('Select a linked service in the active Twilio account and region.')
        return messaging_client(self.env['connect.settings'], services=True)

    def _remote(self, client):
        ref = client.messaging.v1.services(self.sid)
        return verify(request('Messaging Service lookup', ref.fetch), self.account_sid, 'MG', self.sid)

    def _adopt(self, row, created=False):
        verify(row, self.account_sid, 'MG', self.sid)
        if not row.friendly_name or not row.validity_period or row.use_inbound_webhook_on_number is None:
            raise UserError('Incomplete service response. Refresh the service before making changes.')
        values = {key: getattr(row, key) for key in OPTIONS}
        if row.usecase not in PURPOSES:
            values['usecase'] = False
        summary = ['Per-number routes' if row.use_inbound_webhook_on_number else 'Shared service route']
        summary += ['%s   %s' % (key, shown(key, getattr(row, key))) for key in ROUTES[1:]]
        self._save_service(dict(values, sid=row.sid, read_at=fields.Datetime.now(), route_summary='\n'.join(summary),
                                inbound_mode='keep', publish_status=False, keep_fallback=False,
                                created_here=created or self.created_here))

    def action_read_service(self):
        self._lock_service()
        self._adopt(self._remote(self._check_service()))
        return True

    def _check_unused(self):
        if self.env['connect.settings'].get_param('twilio_message_service_sid') == self.sid:
            raise UserError('Remove this service from the scheduling settings first.')
        self._check_pending_messages()

    def _check_pending_messages(self):
        if compat.search_count(self.env['connect.message'].sudo(), [
                ('account_sid', '=', self.account_sid), ('messaging_service_sid', '=', self.sid),
                ('status', 'in', ('unconfirmed', 'accepted', 'scheduled', 'queued', 'sending'))], limit=1):
            raise UserError('Wait for pending messages or cancel scheduled messages before removing the service or a sender.')

    def action_unlink_service(self):
        self._lock_service()
        if self.company_id not in self.env.companies or not self.sid:
            raise AccessError('Open a linked service in an active company.')
        self._check_unused()
        self._clear_binding()
        return True

    def _clear_binding(self):
        self.sender_ids.unlink()
        self._save_service({'sid': False, 'route_summary': False, 'created_here': False, 'read_at': False,
                            'operation': 'options', 'publish_status': False, 'inbound_mode': 'keep',
                            'keep_fallback': False, 'short_label': False, 'short_current_api': False},
                           'No Twilio service is linked.')

    def _routing_allowed(self):
        settings = self.env['connect.settings']
        if not settings.get_param('twilio_allow_routing'):
            raise ValidationError('Enable routing changes in Twilio settings before publishing a route.')
        verified_callbacks(self.env)

    def _message_fallback(self, wanted, old, prefix=''):
        url_key, method_key = prefix + 'fallback_url', prefix + 'fallback_method'
        base = message_fallback(self.env)
        if base:
            wanted[url_key] = callback_url(self.env, 'message', base=base)
            wanted[method_key] = 'POST'
        elif old:
            host = shown(url_key, old)
            if not self.keep_fallback:
                raise ValidationError('Twilio already has a fallback at %s. Configure the Connect fallback '
                                      'or confirm that this destination may still receive messages.' % host)
            return '\nExisting fallback at %s can still receive message content on failure.' % host
        return ''

    def _routes(self, row):
        self._routing_allowed()
        data, note = {}, ''
        if self.inbound_mode != 'keep':
            data['use_inbound_webhook_on_number'] = self.inbound_mode == 'number'
        if self.inbound_mode == 'connect':
            data.update(inbound_request_url=callback_url(self.env, 'message'), inbound_method='POST')
            note = self._message_fallback(data, row.fallback_url)
        if self.publish_status:
            data['status_callback'] = callback_url(self.env, 'message_status')
        if not data:
            raise ValidationError('Select an inbound routing change or the delivery callback to publish.')
        return data, note

    def _service_plan(self, client, row):
        """Return review text, non-persisted comparison inputs and a single-use operation."""
        services = client.messaging.v1.services
        if not row:
            if self.operation != 'options':
                raise ValidationError('Create or link a service first.')
            name = self.friendly_name.strip()
            search = {'friendly_name_query': name} if len(name) >= 3 else {}
            existing = read_pages(services, 'service names', **search)
            if any((item.friendly_name or '').casefold() == name.casefold()
                   for item in check_rows(existing, 'MG', self.account_sid, 'service')):
                raise UserError('A service with this name already exists. Link it by SID or choose a new name.')
            values = dict(self._option_values(), use_inbound_webhook_on_number=True)
            return 'Create an empty service\n' + changes(values, {}), values, lambda: self._create_remote(client, values)
        before = describe(row)
        if self.operation == 'delete':
            if self.region != 'us1':
                raise UserError('Verify the complete pool, domain and campaign dependencies in Twilio before removal.')
            self._check_unused()
            if (not self.created_here or row.us_app_to_person_registered is not False
                    or self._read_members(client) or self._has_domain(client)):
                raise UserError('Only an empty, unregistered service created here without a domain can be deleted.')
            return 'Delete empty service %s' % row.friendly_name, before, lambda: self._delete_remote(services)
        if self.operation not in ('routing', 'options'):
            return self._sender_plan(client, row)
        wanted, note = self._routes(row) if self.operation == 'routing' else (self._option_values(), '')
        delta = {key: value for key, value in wanted.items() if value != before[key]}
        if not delta:
            return 'Twilio already has these settings.', {}, None
        members = self._read_members(client) if self.operation == 'routing' else []
        report = changes(delta, before) + note
        if self.operation == 'routing':
            report += '\nCurrent pool size · %s' % len(members)
            report += ''.join('\n%s   %s' % (m['kind'], m['address']) for m in members)
        return report, (delta, members), lambda: self._publish_options(services, delta)

    def _option_values(self):
        # Do not publish options outside the documented IE1 SMS feature set.
        options = ('friendly_name', 'sticky_sender') if self.region == 'ie1' else OPTIONS
        return {key: self[key] for key in options if key != 'usecase' or self.usecase}

    def _has_domain(self, client):
        ref = client.messaging.v1.linkshortening_messaging_service_domain_association(self.sid)
        return bool(request('service domain association', ref.fetch, allow_missing=True))

    def _create_remote(self, client, values):
        def submit():
            row = request('service creation', client.messaging.v1.services.create, **values)
            return {'sid': verify(row, self.account_sid, 'MG').sid}

        sid = paid_request(self.env, 'CreateService', self.id, values, submit)['sid']
        ref = client.messaging.v1.services(sid)
        self._adopt(verify(request('created service lookup', ref.fetch), self.account_sid, 'MG', sid), created=True)

    def _publish_options(self, services, delta):
        row = verify(request('service update', services(self.sid).update, **delta),
                     self.account_sid, 'MG', self.sid)
        if any(getattr(row, k) != v for k, v in delta.items()):
            raise UserError('Twilio did not confirm these settings. Read the service before trying again.')
        self._adopt(row)

    def _delete_remote(self, services):
        if not request('empty service deletion', services(self.sid).delete):
            raise UserError('Check the service in Twilio before continuing.')
        self._clear_binding()

    def _compare(self):
        client = self._check_service(draft=True)
        row = self._remote(client) if self.sid else None
        text, inputs, apply = self._service_plan(client, row)
        digest = revision(self.id, self.company_id.id, self.account_sid, self.region, self.sid, self.operation,
                          describe(row) if row else None, inputs)
        return '%s · %s · %s\n%s' % (self.company_id.name, self.region, self.sid or 'Draft', text), digest, apply

    def action_review_service(self):
        self._lock_service()
        text, digest, apply = self._compare()
        super().write(review_values(self, 'review', digest if apply else False, text))
        return True

    def _confirm_review(self):
        self._lock_service()
        if (not self.review_revision or self.review_revision != self.env.context.get('twilio_review_revision')
                or self.review_reviewer != self.env.user or not self.review_checked
                or self.review_checked + REVIEW_LIFETIME < fields.Datetime.now()):
            raise UserError('Review the change again. Only the reviewer can apply it within 15 minutes.')

    def action_apply_service(self):
        self._confirm_review()
        if not self.env['connect.settings'].get_param('twilio_manage_services'):
            raise UserError('Enable Messaging Service changes in Twilio settings first.')
        _, digest, apply = self._compare()
        if digest != self.review_revision or not apply:
            raise UserError('The service or pool changed. Review the current state again.')
        apply()
        reset = {}
        if self.operation in ('routing', 'short_route', 'short_name'):
            reset.update(keep_fallback=False, short_label=False, short_current_api=False,
                         inbound_mode='keep', publish_status=False)
        self._save_service(reset, 'Twilio confirmed the reviewed change.')
        return True
