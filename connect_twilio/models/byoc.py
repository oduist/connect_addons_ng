"""Administrative models for BYOC carrier routes and verified policy targets."""

from odoo import api, fields, models, release
from odoo.exceptions import AccessError, UserError, ValidationError

from .byoc_api import ACTIONS, KINDS, ByocAPI, callback_hosts
from .byoc_plan import ByocPlan
from .catalog import ADMIN, check_review, review_values
from .twilio_api import (
    account_sid, paid_request, rejection, reload_form, require_admin, require_us1, revision, valid_sid,
    verified_callbacks,
)
from .whatsapp import is_phone

ROUTE = 'connect.twilio.byoc.route'
TARGET = 'connect.twilio.byoc.target'
UNIQUE = 'UNIQUE(account_sid, sid)'
DUPLICATE = 'This BYOC resource is already linked in Connect.'
INPUTS = {'kind', 'name', 'lookup', 'reference', 'operation', 'policy_sid', 'trunk_sid', 'domain_sid', 'ip_sid',
          'hostname', 'secure', 'cnam', 'confirm_fees', 'ip_network', 'interconnect', 'publish_callbacks',
          'application_id', 'target_id', 'target_name', 'target_uri', 'priority', 'weight', 'target_enabled'}


class PolicyTarget(models.Model):
    _name = TARGET
    _description = 'Twilio BYOC connection policy target'
    _order = 'priority, weight desc, id'

    route_id = fields.Many2one(ROUTE, required=True, index=True, ondelete='cascade')
    sid = fields.Char('Target SID', required=True, readonly=True)
    name = fields.Char('Target name', required=True, readonly=True)
    uri = fields.Char('SIP URI', required=True, readonly=True)
    priority = fields.Integer(readonly=True)
    weight = fields.Integer(readonly=True)
    enabled = fields.Boolean(readonly=True)

    def name_get(self):
        return [(row.id, row.display_name) for row in self]

    @api.depends('name', 'uri')
    def _compute_display_name(self):
        for rec in self:
            rec.display_name = '%s · %s' % (rec.name, rec.uri)

    @api.model_create_multi
    def create(self, vals_list):
        raise AccessError('Use the connection policy to add a target.')

    def write(self, vals):
        raise AccessError('Use the connection policy to change a target.')

    def unlink(self):
        raise AccessError('Use the connection policy to remove a target.')

    @api.model
    def _replace(self, policy, members):
        current = {row.sid: row for row in policy.target_ids}
        for sid, remote in members.items():
            vals = dict(name=remote['friendly_name'], uri=remote['target'], priority=remote['priority'],
                        weight=remote['weight'], enabled=remote['enabled'])
            row = current.pop(sid, None)
            if row:
                super(PolicyTarget, row).write(vals)
            else:
                super().create(dict(vals, route_id=policy.id, sid=sid))
        if current:
            super(PolicyTarget, self.browse([r.id for r in current.values()])).unlink()


class ByocRoute(models.Model):
    _name = ROUTE
    _description = 'Twilio BYOC carrier route'
    _order = 'kind, name, id'

    name = fields.Char('Name', required=True, default='Carrier route')
    kind = fields.Selection([(k, v[1]) for k, v in KINDS.items()], 'Resource', required=True, default='policy')
    account_sid = fields.Char('Account SID', required=True, readonly=True, copy=False,
                              default=lambda self: account_sid(self.env))
    region = fields.Char(required=True, readonly=True, copy=False, default='us1')
    sid = fields.Char('Resource SID', readonly=True, copy=False)
    lookup = fields.Char('Existing SID', copy=False)
    state = fields.Selection([('draft', 'Draft'), ('linked', 'Linked'), ('uncertain', 'Check Twilio'),
                              ('removed', 'Removed')], required=True, default='draft', readonly=True, copy=False)
    directory = fields.Text('Remote directory', readonly=True, copy=False)
    remote_revision = fields.Char(readonly=True, copy=False)
    checked = fields.Datetime('Last refresh', readonly=True, copy=False)
    created_here = fields.Boolean('Created by Connect', readonly=True, copy=False)
    operation = fields.Selection(list(ACTIONS.items()), required=True, default='save', copy=False)
    reference = fields.Char('Change reference', copy=False)
    review_preview = fields.Text('Review', readonly=True, copy=False)
    review_revision = fields.Char(readonly=True, copy=False)
    review_checked = fields.Datetime(readonly=True, copy=False)
    review_reviewer = fields.Many2one('res.users', readonly=True, copy=False)
    result = fields.Text('Last submission', readonly=True, copy=False)
    can_apply = fields.Boolean(compute='_compute_flags')
    outbound = fields.Boolean('Selected for outbound calls', compute='_compute_flags')

    policy_sid = fields.Char('Connection policy SID')
    trunk_sid = fields.Char('BYOC trunk SID')
    domain_sid = fields.Char('Termination domain SID')
    ip_sid = fields.Char('IP record SID')
    hostname = fields.Char('Termination hostname')
    secure = fields.Boolean('Require TLS and SRTP', default=True)
    cnam = fields.Boolean('Look up caller names (CNAM)')
    confirm_fees = fields.Boolean('I reviewed CNAM charges', copy=False)
    ip_network = fields.Char('Interconnect IPv4 range')
    interconnect = fields.Boolean('I verified Interconnect and the assigned IP range', copy=False)
    application_id = fields.Many2one('connect.twilio.twiml', 'Inbound TwiML application', ondelete='restrict')
    publish_callbacks = fields.Boolean('Publish Connect callbacks', copy=False)
    current_hosts = fields.Text('Current callback hosts', readonly=True, copy=False)
    target_ids = fields.One2many(TARGET, 'route_id', readonly=True, copy=False)
    target_id = fields.Many2one(TARGET, 'Current target', ondelete='set null', copy=False)
    target_name = fields.Char('Target label', copy=False)
    target_uri = fields.Char('Target URI', copy=False)
    priority = fields.Integer(default=10, copy=False)
    weight = fields.Integer(default=10, copy=False)
    target_enabled = fields.Boolean('Enable target', default=True, copy=False)

    if release.version_info[0] >= 19:
        _unique_sid = models.Constraint(UNIQUE, DUPLICATE)
    else:
        _sql_constraints = [('unique_sid', UNIQUE, DUPLICATE)]

    def _scope(self):
        self.ensure_one()
        require_admin(self)
        require_us1(self.env, 'BYOC')
        if self.region != 'us1' or self.account_sid != account_sid(self.env) or not valid_sid(self.account_sid, 'AC'):
            raise ValidationError('Select the original US1 account.')

    def _api(self):
        self._scope()
        return ByocAPI(self.env['connect.settings'].get_client(), self.account_sid)

    @api.model_create_multi
    def create(self, vals_list):
        require_admin(self, 'create')
        if any(set(vals) - INPUTS for vals in vals_list):
            raise AccessError('Create a local carrier draft, then load the remote SID.')
        records = super().create(vals_list)
        for rec in records:
            rec._scope()
            if (rec.sid or rec.remote_revision or rec.state != 'draft' or rec.created_here or rec.target_ids
                    or rec.review_revision or rec.review_reviewer or rec.review_checked or rec.result):
                raise AccessError('Use the BYOC actions to set the remote state.')
        return records

    def write(self, vals):
        if set(vals) - INPUTS:
            raise AccessError('Use the BYOC actions to change the remote snapshot.')
        for rec in self:
            rec._scope()
            reset = (rec.state == 'uncertain' and rec.outbound and rec.operation == 'deactivate'
                     and set(vals) == {'reference'})
            if (rec.state == 'removed' or rec.state == 'uncertain' and not reset and (rec.sid or set(vals) != {'lookup'})
                    or rec.sid and ('kind' in vals or 'lookup' in vals)
                    or rec.sid and rec.kind == 'ip' and 'ip_network' in vals):
                raise ValidationError('The identity and status of this carrier resource are protected.')
            updated = dict(vals, **review_values(rec, 'review', False, False))
            if 'kind' in vals:
                updated['directory'] = False
            rec._save(updated)
        return True

    def _save(self, vals):
        return super().write(vals)

    @api.onchange('operation', 'kind')
    def _onchange_operation(self):
        self.reference = self.interconnect = self.confirm_fees = self.target_id = self.publish_callbacks = False
        self.target_name = self.target_uri = False
        self.target_enabled = True
        self.priority = self.weight = 10

    @api.onchange('target_id')
    def _onchange_target(self):
        if self.operation == 'edit' and self.target_id:
            row = self.target_id
            self.target_name, self.target_uri = row.name, row.uri
            self.priority, self.weight, self.target_enabled = row.priority, row.weight, row.enabled

    @api.depends('kind', 'sid', 'state')
    def _compute_flags(self):
        settings = self.env['connect.settings']
        selected = settings.get_param('twilio_byoc_route_id')
        enabled = settings.get_param('twilio_allow_routing') and settings.get_param('twilio_manage_byoc')
        for rec in self:
            rec.outbound = rec == selected
            rec.can_apply = bool(enabled)

    def action_list(self):
        api = self._api()
        rows = api.directory(self.kind)
        lines = []
        for sid, row in sorted(rows.items()):
            summary = row.get('friendly_name')
            if self.kind == 'mapping':
                summary = '%s → %s' % (row['ip_record_sid'], row['sip_domain_sid'])
            lines.append('%s · %s' % (sid, summary))
        self._save({'directory': '\n'.join(lines) or 'No resources of this type returned.'})
        return reload_form()

    def _load(self, sid, data, **extra):
        if self.search_count([('id', '!=', self.id), ('account_sid', '=', self.account_sid), ('sid', '=', sid)]):
            raise UserError(DUPLICATE)
        vals = dict(review_values(self, 'review', False, False), sid=sid, checked=fields.Datetime.now(),
                    target_id=False, target_name=False, target_uri=False, reference=False, lookup=False,
                    directory=False, publish_callbacks=False, operation='save', interconnect=False,
                    confirm_fees=False, weight=10, priority=10, target_enabled=True, **extra)
        if data is None:
            self._save(dict(vals, state='removed', remote_revision=False))
            return
        vals.update(state='linked', remote_revision=revision(data), name=data.get('friendly_name') or self.name)
        if self.kind == 'trunk':
            vals.update(policy_sid=data['connection_policy_sid'], domain_sid=data['from_domain_sid'],
                        current_hosts=callback_hosts(data), cnam=data['cnam_lookup_enabled'])
        elif self.kind == 'domain':
            vals.update(trunk_sid=data['byoc_trunk_sid'], hostname=data['domain_name'], secure=data['secure'])
        elif self.kind == 'ip':
            vals['ip_network'] = '%s/%d' % (data['ip_address'], data['cidr_prefix_length'])
        elif self.kind == 'mapping':
            vals.update(ip_sid=data['ip_record_sid'], domain_sid=data['sip_domain_sid'])
        self._save(vals)
        if self.kind == 'policy':
            self.env[TARGET]._replace(self, data['targets'])

    def action_refresh(self):
        api = self._api()
        if self.state == 'removed':
            raise UserError('This BYOC resource has been removed.')
        sid = self.sid or self.lookup
        data = api.get(self.kind, sid, allow_missing=self.state == 'uncertain' and self.operation == 'retire')
        self._load(sid, data)
        return reload_form()

    def _plan(self):
        if self.operation == 'deactivate':
            self._scope()
            return ByocPlan(self, None)
        return ByocPlan(self, self._api())

    def action_review(self):
        plan = self._plan()
        self._save(review_values(self, 'review', plan.digest, '\n'.join(plan.lines)))
        return reload_form()

    def action_apply(self):
        check_review(self, 'review')
        settings = self.env['connect.settings']
        if not (settings.get_param('twilio_allow_routing') and settings.get_param('twilio_manage_byoc')):
            raise AccessError('Enable routing changes and BYOC management first.')
        if self.operation != 'deactivate':
            verified_callbacks(self.env)
        plan = self._plan()
        if plan.digest != self.review_revision:
            raise UserError('The carrier configuration changed. Review it again.')
        op, sid = plan.op, plan.sid
        result_text = '%s UTC\n%s' % (fields.Datetime.now(), '\n'.join(plan.lines))
        if op in ('activate', 'deactivate'):
            settings.search([], limit=1)._set_byoc_route(self if op == 'activate' else False)
            if op == 'deactivate':
                self._save(dict(review_values(self, 'review', False, False), reference=False, operation='save',
                                result='Routing changed · ' + result_text + '\n' + (self.result or '')))
            else:
                self._load(sid, plan.before, result='Routing changed · ' + result_text)
            return reload_form()
        receipt = None
        try:
            receipt = paid_request(self.env, 'ByocRoute', plan.digest, plan.body,
                                   lambda: plan.api.submit(self.kind, sid, op, plan.child, plan.body))
            sid = receipt['sid']
            data = plan.verify(receipt)
        except UserError as exc:
            if receipt is None and rejection(exc):
                # An active trunk must keep carrying calls after a refused change.
                raise UserError('Twilio rejected the change (%s). Nothing was changed. Correct it and review it again.'
                                % rejection(exc)) from None
            update = dict(review_values(self, 'review', False, False), state='uncertain', sid=sid,
                          created_here=self.created_here or bool(sid and not plan.sid),
                          result='Unconfirmed · ' + result_text)
            if plan.active == self:
                update.update(operation='deactivate', reference=False)
            self._save(update)
        else:
            self._load(sid, data, created_here=not plan.sid or self.created_here, result='Verified · ' + result_text)
        return reload_form()


class Settings(models.Model):
    _inherit = 'connect.settings'

    twilio_manage_byoc = fields.Boolean('Allow BYOC route changes', groups=ADMIN)
    twilio_byoc_route_id = fields.Many2one(ROUTE, 'Outbound BYOC trunk', groups=ADMIN, readonly=True,
                                           ondelete='restrict', copy=False)

    def _set_byoc_route(self, route):
        self.ensure_one()
        require_admin(self)
        super().write({'twilio_byoc_route_id': route.id if route else False})
        self.env[ROUTE].invalidate_model(['outbound'])

    def write(self, vals):
        if 'twilio_byoc_route_id' in vals:
            raise AccessError('Select or deactivate a trunk from the BYOC review.')
        if any(k in vals and any(row[k] != vals[k] for row in self) for k in ('account_sid', 'twilio_region')):
            vals = dict(vals, twilio_byoc_route_id=False, twilio_manage_byoc=False)
        elif vals.get('twilio_allow_routing') is False:
            vals = dict(vals, twilio_manage_byoc=False)
        return super().write(vals)

    def _twilio_byoc(self, destination):
        if not is_phone(destination):
            return {}
        route = self.sudo().get_param('twilio_byoc_route_id')
        if not route:
            return {}
        require_us1(self.env, 'BYOC')
        if (route.kind != 'trunk' or route.state != 'linked' or not valid_sid(route.sid, 'BY')
                or route.account_sid != account_sid(self.env) or route.region != 'us1'):
            raise ValidationError('The selected carrier route is unavailable. Contact a Connect administrator.')
        return {'byoc': route.sid}


class Channel(models.Model):
    _inherit = 'connect.channel'

    twilio_byoc_sid = fields.Char('Requested BYOC SID', readonly=True, groups=ADMIN, copy=False)


class Call(models.Model):
    _inherit = 'connect.call'

    twilio_byoc_requested = fields.Boolean('Carrier route requested', compute='_compute_byoc_requested')

    @api.depends('channels.twilio_byoc_sid')
    def _compute_byoc_requested(self):
        for rec in self:
            rec.twilio_byoc_requested = bool(rec.sudo().channels.filtered('twilio_byoc_sid'))
