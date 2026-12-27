"""Review a shared Twilio SIP IP list and one address at a time (ADR-121)."""

from ipaddress import IPv4Network
import re
import time

from odoo import api, fields, models, release
from odoo.exceptions import AccessError, UserError, ValidationError

from .catalog import check_review, review_values
from .sip_domain_access import sip_address_rows, sip_check, sip_rows
from .twilio_api import (
    account_sid, paid_request, read_pages, region, rejection, reload_form, request, require_admin,
    revision, valid_sid, verified_callbacks,
)

MODEL = 'connect.twilio.sip.access.list'
ADDRESS = 'connect.twilio.sip.address'
UNIQUE = 'UNIQUE(account_sid, region, sid)'
DUPLICATE = 'This SIP IP list is already linked.'
INPUTS = {'name', 'lookup', 'operation', 'address_id', 'address_name', 'network', 'reference'}
OPS = [('save', 'Create or rename list'), ('add', 'Add address'), ('change', 'Change address'),
       ('remove', 'Remove address'), ('retire', 'Delete empty list')]


def label(value):
    value = (value or '').strip()
    if not value or len(value) > 255 or not value.isprintable():
        raise ValidationError('Enter a display name of up to 255 printable characters.')
    return value


def network(value):
    try:
        if not re.fullmatch(r'[0-9.]+(?:/[1-9][0-9]?)?', value or ''):
            raise ValueError()
        return IPv4Network(value, strict=True)
    except ValueError:
        raise ValidationError('Enter an IPv4 host or network boundary such as 192.0.2.0/28. /0 is not allowed.') from None


def stored_network(address, prefix):
    """Twilio keeps entries with host bits set. Compare the range they cover."""
    value = IPv4Network((address, 32 if prefix is None else prefix), strict=False)
    if not value.prefixlen:
        raise ValueError('An entry must not cover every address.')
    return value


def associations(client, account, target):
    """The same access list can affect SIP domain calls and Elastic SIP Trunking."""
    impact = []
    deadline = time.monotonic() + 30
    for collection, prefix in ((client.sip.domains, 'SD'), (client.trunking.v1.trunks, 'TK')):
        seen = set()
        for row in read_pages(collection, 'SIP consumers', deadline=deadline):
            sip_check(row, account, prefix)
            if row.sid in seen:
                raise ValidationError('Duplicate SIP domain or trunk in Twilio.')
            seen.add(row.sid)
            endpoint = collection(row.sid)
            if prefix == 'SD':
                # Lists attached through the compatibility API are only listed on the domain itself.
                sources = [(endpoint.auth.calls.ip_access_control_list_mappings, None),
                           (endpoint.ip_access_control_list_mappings, row.sid)]
            else:
                sources = [(endpoint.ip_access_control_lists, None)]
            attached = False
            for mappings, domain in sources:
                ids = set()
                for item in read_pages(mappings, 'SIP IP associations', deadline=deadline):
                    sip_check(item, account, 'AL', domain=domain)
                    if item.sid in ids or prefix == 'TK' and item.trunk_sid != row.sid:
                        raise ValidationError('Twilio returned conflicting IP associations.')
                    ids.add(item.sid)
                attached = attached or target in ids
            if attached:
                impact.append(row.sid)
    return sorted(impact)


class Address(models.Model):
    _name = ADDRESS
    _description = 'Twilio SIP IP address'
    _order = 'network, id'

    list_id = fields.Many2one(MODEL, required=True, index=True, ondelete='cascade')
    name = fields.Char('Address name', readonly=True)
    network = fields.Char('IPv4 range', readonly=True, required=True)
    sid = fields.Char('Address SID', readonly=True, required=True)

    def name_get(self):
        return [(row.id, row.display_name) for row in self]

    @api.depends('name', 'network')
    def _compute_display_name(self):
        for rec in self:
            rec.display_name = '%s · %s' % (rec.network, rec.name or rec.sid)

    @api.model_create_multi
    def create(self, vals_list):
        raise AccessError('Refresh the SIP IP list to load verified addresses.')

    def write(self, vals):
        raise AccessError('Review the address change on its SIP IP list.')

    def unlink(self):
        raise AccessError('Review the address removal on its SIP IP list.')

    @api.model
    def _replace(self, parent, items):
        """Keep unchanged snapshots and references stable. Use only a verified remote read."""
        current = {row.sid: row for row in parent.address_ids}
        for sid, vals in items.items():
            row = current.pop(sid, None)
            if row:
                if row.name != (vals['name'] or False) or row.network != vals['network']:
                    super(Address, row).write(vals)
            else:
                super().create(dict(vals, list_id=parent.id, sid=sid))
        if current:
            obsolete = self.browse([row.id for row in current.values()])
            super(Address, obsolete).unlink()


class AccessList(models.Model):
    _name = MODEL
    _description = 'Twilio SIP IP access list'
    _order = 'name, id'

    name = fields.Char('List name', required=True, default='New IP list')
    account_sid = fields.Char(required=True, readonly=True, copy=False, default=lambda self: account_sid(self.env))
    region = fields.Char(required=True, readonly=True, copy=False, default=lambda self: region(self.env))
    sid = fields.Char('List SID', readonly=True, copy=False)
    lookup = fields.Char('Existing list SID', copy=False)
    directory = fields.Text('Available lists', readonly=True, copy=False)
    state = fields.Selection([('draft', 'Draft'), ('linked', 'Linked'), ('uncertain', 'Check Twilio'),
                              ('removed', 'Removed')], default='draft', required=True, readonly=True, copy=False)
    created_here = fields.Boolean('Created by Connect', readonly=True, copy=False)
    address_ids = fields.One2many(ADDRESS, 'list_id', readonly=True, copy=False)
    remote_revision = fields.Char(readonly=True, copy=False)
    checked = fields.Datetime('Last refresh', readonly=True, copy=False)
    operation = fields.Selection(OPS, required=True, default='save', copy=False)
    address_id = fields.Many2one(ADDRESS, 'Current address', ondelete='set null', copy=False)
    address_name = fields.Char('Address label', copy=False)
    network = fields.Char('New IPv4 range', copy=False)
    reference = fields.Char('Change reference', copy=False)
    review_preview = fields.Text('Review', readonly=True, copy=False)
    review_revision = fields.Char(readonly=True, copy=False)
    review_checked = fields.Datetime(readonly=True, copy=False)
    review_reviewer = fields.Many2one('res.users', readonly=True, copy=False)
    result = fields.Text('Last submission', readonly=True, copy=False)
    can_apply = fields.Boolean(compute='_compute_can_apply')

    if release.version_info[0] >= 19:
        _unique_sid = models.Constraint(UNIQUE, DUPLICATE)
    else:
        _sql_constraints = [('unique_sid', UNIQUE, DUPLICATE)]

    @api.model_create_multi
    def create(self, vals_list):
        require_admin(self, 'create')
        for vals in vals_list:
            if vals.keys() - INPUTS:
                raise AccessError('Only a local IP list draft can be created.')
        records = super().create(vals_list)
        for rec in records:
            rec._scope()
            if (rec.sid or rec.remote_revision or rec.created_here or rec.address_ids or rec.state != 'draft'
                    or rec.review_revision or rec.review_checked or rec.review_reviewer or rec.result):
                raise AccessError('Use Load from Twilio to link an existing IP list.')
        return records

    def write(self, vals):
        if vals.keys() - INPUTS:
            raise AccessError('Use the IP list actions to change the Twilio snapshot.')
        for rec in self:
            rec._scope()
            if (rec.state == 'removed' or rec.state == 'uncertain' and (rec.sid or set(vals) != {'lookup'})
                    or rec.sid and 'lookup' in vals):
                raise ValidationError('Check the current state in Twilio before editing this list.')
            rec._save(dict(vals, **review_values(rec, 'review', False, False)))
        return True

    def _save(self, vals):
        return super().write(vals)

    def _scope(self):
        require_admin(self)
        self.ensure_one()
        if (self.account_sid != account_sid(self.env) or not valid_sid(self.account_sid, 'AC')
                or self.region != region(self.env)):
            raise ValidationError('Select the original Twilio account and region for this IP list.')

    def _compute_can_apply(self):
        settings = self.env['connect.settings']
        self.can_apply = bool(settings.get_param('twilio_allow_routing')
                              and settings.get_param('twilio_manage_sip_access'))

    @api.onchange('address_id')
    def _onchange_address(self):
        if self.address_id and self.operation == 'change':
            self.network, self.address_name = self.address_id.network, self.address_id.name

    @api.onchange('operation')
    def _onchange_operation(self):
        self.address_id = self.network = self.address_name = self.reference = False

    def action_list(self):
        self._scope()
        rows = sip_rows(self.env['connect.settings'].get_client().sip.ip_access_control_lists, self.account_sid, 'AL')
        self._save({'directory': '\n'.join('%s · %s' % (k, r.friendly_name) for k, r in sorted(rows.items()))
                    or 'No SIP IP lists returned.'})
        return reload_form()

    def _snapshot(self, client, sid, *, allow_missing=False):
        if not valid_sid(sid, 'AL'):
            raise ValidationError('Select an IP access list SID (AL).')
        endpoint = client.sip.ip_access_control_lists(sid)
        row = request('SIP IP list', endpoint.fetch, allow_missing=allow_missing)
        if allow_missing and row is None:
            return None
        sip_check(row, self.account_sid, 'AL', sid)
        return {'name': label(row.friendly_name), 'addresses': sip_address_rows(endpoint, self.account_sid, sid)}

    def _load(self, sid, snapshot, **extra):
        if self.search_count([('id', '!=', self.id), ('account_sid', '=', self.account_sid),
                              ('region', '=', self.region), ('sid', '=', sid)]):
            raise UserError(DUPLICATE)
        values = dict(review_values(self, 'review', False, False), checked=fields.Datetime.now(), sid=sid,
                      reference=False, lookup=False, directory=False, operation='save', address_id=False,
                      network=False, address_name=False, **extra)
        if snapshot is None:
            self._save(dict(values, state='removed', remote_revision=False))
        else:
            self._save(dict(values, state='linked', name=snapshot['name'], remote_revision=revision(snapshot)))
            self.env[ADDRESS]._replace(self, snapshot['addresses'])

    def action_refresh(self):
        self._scope()
        if self.state == 'removed':
            raise UserError('This list has been removed.')
        sid = self.sid or self.lookup
        snapshot = self._snapshot(self.env['connect.settings'].get_client(), sid,
                                  allow_missing=self.state == 'uncertain' and self.operation == 'retire')
        self._load(sid, snapshot)
        return reload_form()

    def _plan(self):
        self._scope()
        if self.state not in ('draft', 'linked') or self.lookup or not (self.reference or '').strip():
            raise ValidationError('Link an existing list first or enter a change reference on a new draft.')
        client = self.env['connect.settings'].get_client()
        op = self.operation
        impact, body, selected = [], {}, None
        before = None
        if self.sid:
            before = self._snapshot(client, self.sid)
            if revision(before) != self.remote_revision:
                raise UserError('Addresses changed in Twilio. Reload the list before editing.')
            impact = associations(client, self.account_sid, self.sid)
            endpoint = client.sip.ip_access_control_lists(self.sid)
        elif op != 'save':
            raise ValidationError('Create or load the IP list before managing its members.')
        lines = ['%s · %s · %s' % (self.account_sid, self.region, self.reference),
                 'List · %s' % (self.sid or 'new'), 'Domains and trunks · ' + (', '.join(impact) or 'none')]
        if op == 'save':
            body['friendly_name'] = label(self.name)
            if before and body['friendly_name'] == before['name']:
                raise ValidationError('The list name has not changed.')
            lines.append('%s → %s' % (before['name'] if before else 'Create list', body['friendly_name']))
        elif self.name != before['name']:
            raise ValidationError('Review a list rename separately from changes to its addresses.')
        elif op == 'retire':
            if not self.created_here or impact or before['addresses']:
                raise ValidationError('Only an empty, unassigned list created by Connect can be retired.')
            lines.append('Delete the empty list in Twilio · ' + self.name)
        else:
            members = before['addresses']
            if op in ('change', 'remove'):
                selected = self.address_id.sid
                if self.address_id.list_id != self or selected not in members:
                    raise ValidationError('Select an address from this list.')
                row = request('SIP address', endpoint.ip_addresses(selected).fetch)
                sip_check(row, self.account_sid, 'IP', selected)
                old = members[selected]
                if (row.ip_access_control_list_sid != self.sid or (row.friendly_name or '') != old['name']
                        or str(stored_network(row.ip_address, row.cidr_prefix_length)) != old['network']):
                    raise UserError('Twilio returned conflicting address details. Refresh the list.')
                lines.append('%s · %s · %s' % (dict(OPS)[op], old['name'], old['network']))
            if op == 'remove':
                if len(members) == 1 and impact:
                    raise ValidationError('Do not remove the last address while the list is attached.')
            else:
                value = network(self.network)
                if op == 'add' and len(members) >= 100:
                    raise ValidationError('Twilio allows up to 100 entries per IP list.')
                if any(value.overlaps(network(item['network'])) for key, item in members.items() if key != selected):
                    raise ValidationError('This address overlaps an existing entry.')
                body = dict(friendly_name=label(self.address_name), ip_address=str(value.network_address),
                            cidr_prefix_length=value.prefixlen)
                if selected and members[selected] == {'name': body['friendly_name'], 'network': str(value)}:
                    raise ValidationError('Select a different name or IPv4 range.')
                lines.append('New entry · %s · %s · %s addresses' % (
                    body['friendly_name'], value, format(value.num_addresses, ',')))
            lines.append('An IP change affects every phone using a listed domain or trunk.')
        digest = revision(self.id, self.account_sid, self.region, self.sid, op, selected, before, impact, body,
                          self.reference)
        return client, selected, before, body, digest, '\n'.join(lines)

    def action_review(self):
        *_, digest, preview = self._plan()
        self._save(review_values(self, 'review', digest, preview))
        return reload_form()

    def _submit(self, client, selected, body):
        api = client.sip.ip_access_control_lists
        op = self.operation
        if op == 'save':
            target = api(self.sid).update if self.sid else api.create
            row = request('publishing IP list', target, **body)
            return {'sid': sip_check(row, self.account_sid, 'AL', self.sid).sid}
        endpoint = api(self.sid)
        if op in ('remove', 'retire'):
            target = endpoint if op == 'retire' else endpoint.ip_addresses(selected)
            if not request('SIP IP removal', target.delete):
                raise UserError('Twilio did not confirm the requested removal.')
            return {'sid': self.sid}
        target = endpoint.ip_addresses(selected).update if selected else endpoint.ip_addresses.create
        row = request('publishing IP address', target, **body)
        sip_check(row, self.account_sid, 'IP', selected)
        if row.ip_access_control_list_sid != self.sid:
            raise UserError('Check the parent list in Twilio.')
        return {'sid': self.sid, 'address': row.sid}

    def action_apply(self):
        check_review(self, 'review')
        settings = self.env['connect.settings']
        if not (settings.get_param('twilio_allow_routing') and settings.get_param('twilio_manage_sip_access')):
            raise AccessError('Enable routing changes and SIP list management in Twilio settings.')
        verified_callbacks(self.env)
        client, selected, before, body, digest, preview = self._plan()
        if self.review_revision != digest:
            raise UserError('Review this list and its affected domains again.')
        sid, created = self.sid, not self.sid
        result = None
        try:
            result = paid_request(self.env, 'SipIpList', digest, body, lambda: self._submit(client, selected, body))
            sid = result['sid']
            expected = before or {'addresses': {}}
            if self.operation == 'save':
                expected['name'] = body['friendly_name']
            elif self.operation in ('add', 'change'):
                expected['addresses'][result['address']] = {
                    'name': body['friendly_name'], 'network': '%s/%d' % (body['ip_address'], body['cidr_prefix_length'])}
            elif self.operation == 'remove':
                expected['addresses'].pop(selected)
            else:
                expected = None
            after = self._snapshot(client, sid, allow_missing=self.operation == 'retire')
            if after != expected:
                raise UserError('Twilio has not confirmed the expected list.')
        except UserError as exc:
            if result is None and rejection(exc):
                raise UserError('Twilio rejected the change (%s). Nothing was changed. Correct it and review it again.'
                                % rejection(exc)) from None
            self._save(dict(review_values(self, 'review', False, False), sid=sid, state='uncertain',
                            created_here=self.created_here or bool(sid and created),
                            result='Unconfirmed · %s UTC\n%s' % (fields.Datetime.now(), preview)))
        else:
            self._load(sid, after, created_here=created or self.created_here,
                       result='Verified · %s UTC\n%s' % (fields.Datetime.now(), preview))
        return reload_form()
