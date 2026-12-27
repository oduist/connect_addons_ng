"""Review existing SIP authentication lists without replacing employee credentials."""

from ipaddress import IPv4Network

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError

from .catalog import ADMIN, check_review, review_values
from .twilio_api import (
    paid_request, read_pages, region, rejection, reload_form, request, revision, valid_sid,
    verified_callbacks,
)

PREFIX = 'twilio_sip_review'
SCOPE = {'twilio_sip_operation', 'twilio_sip_target', 'twilio_sip_name', 'twilio_sip_direct'}
RESULTS = {
    'twilio_sip_result', 'twilio_sip_used_direct',
    *(PREFIX + '_' + k for k in ('preview', 'revision', 'checked', 'reviewer')),
}


def sip_check(row, account, prefix, sid=None, domain=None):
    if (not row or row.account_sid != account or not valid_sid(row.sid, prefix)
            or sid and row.sid != sid or domain and row.domain_sid != domain):
        raise ValidationError('Twilio returned a different SIP account, domain or list.')
    return row


def sip_rows(resource, account, prefix, *, domain=None, limit=1000):
    rows = {}
    for row in read_pages(resource, 'SIP access lists', max_items=limit):
        sip_check(row, account, prefix, domain=domain)
        if row.sid in rows:
            raise ValidationError('Twilio returned duplicate SIP entries.')
        rows[row.sid] = row
    return rows


def sip_address_rows(endpoint, account, sid):
    addresses = {}
    for key, row in sip_rows(endpoint.ip_addresses, account, 'IP', limit=100).items():
        if row.ip_access_control_list_sid != sid:
            raise ValidationError('The address belongs to another access list.')
        try:
            prefix = 32 if row.cidr_prefix_length is None else row.cidr_prefix_length
            if not isinstance(row.ip_address, str) or type(prefix) is not int or not 1 <= prefix <= 32:
                raise ValueError()
            network = str(IPv4Network((row.ip_address, prefix), strict=False))
            addresses[key] = {'network': network, 'name': row.friendly_name or ''}
        except ValueError:
            raise ValidationError('Review the IPv4 ranges in Twilio.') from None
    return addresses


def sip_addresses(endpoint, account, sid):
    return {k: v['network'] for k, v in sip_address_rows(endpoint, account, sid).items()}


def credential_users(sip, account, sid):
    users = {}
    for key, row in sip_rows(sip.credential_lists(sid).credentials, account, 'CR').items():
        if (row.credential_list_sid != sid or not isinstance(row.username, str)
                or not row.username or row.username.casefold() in users):
            raise ValidationError('Review duplicate or unverified SIP credentials in Twilio.')
        users[row.username.casefold()] = key
    return users


def names(rows):
    return {key: ' '.join((row.friendly_name or '').split()) for key, row in rows.items()}


class SipDomainAccess:
    def __init__(self, record):
        self.record = record
        self.account = record._domain_account()
        self.primary = record.cred_list_sid
        if (record.twilio_account_sid != self.account or not valid_sid(self.account, 'AC')
                or not valid_sid(record.sid, 'SD') or not valid_sid(self.primary, 'CL')):
            raise ValidationError('First link the domain and its employee credential list in this account.')
        self.sip = record.env['connect.settings'].get_client().sip
        self.domain = self.sip.domains(record.sid)
        self.direct = record.sid if record.twilio_sip_direct else None
        self.op = record.twilio_sip_operation
        self.target = record.twilio_sip_target
        self.endpoint = self.domain if self.direct else self.domain.auth.calls

    def snapshot(self):
        domain = request('SIP domain', self.domain.fetch)
        sip_check(domain, self.account, 'SD', self.record.sid)
        if domain.domain_name != self.record.domain_name or domain.byoc_trunk_sid:
            raise ValidationError('Check the domain name and BYOC routing before managing SIP authentication.')
        auth = self.domain.auth
        registers = auth.registrations.credential_list_mappings
        calls = auth.calls.credential_list_mappings
        registrations = sip_rows(registers, self.account, 'CL')
        invitations = sip_rows(calls, self.account, 'CL')
        if set(registrations) != {self.primary} or self.primary not in invitations:
            raise ValidationError('Restore the original REGISTER and INVITE list in Twilio first.')
        for collection in (registers, calls):
            item = request('employee credential mapping', collection(self.primary).fetch)
            sip_check(item, self.account, 'CL', self.primary)
        addresses = sip_rows(auth.calls.ip_access_control_list_mappings, self.account, 'AL')
        state = {'REGISTER': names(registrations), 'INVITE': names(invitations), 'IP': names(addresses)}
        if self.direct:
            for label, collection, prefix in (
                    ('Direct credentials', self.domain.credential_list_mappings, 'CL'),
                    ('Direct IP', self.domain.ip_access_control_list_mappings, 'AL')):
                state[label] = names(sip_rows(collection, self.account, prefix, domain=self.direct))
        return state

    def mapping(self):
        if valid_sid(self.target, 'CL'):
            return self.endpoint.credential_list_mappings
        return self.endpoint.ip_access_control_list_mappings

    def plan(self):
        state = self.snapshot()
        lines = [self.record.domain_name, 'Account · %s · %s' % (self.account, region(self.record.env))]
        for label, items in state.items():
            lines.append('%s · %s' % (label, ', '.join(sorted(items)) or 'none'))
        if self.op == 'inspect':
            options = names(sip_rows(self.sip.credential_lists, self.account, 'CL', limit=100))
            lines += ['Available credential lists'] + ['%s · %s' % pair for pair in sorted(options.items())]
            return False, '\n'.join(lines)
        if self.op == 'rename':
            if self.direct:
                raise ValidationError('Use the credential list resource for a name change.')
            item = request('employee credential list', self.sip.credential_lists(self.primary).fetch)
            sip_check(item, self.account, 'CL', self.primary)
            self.name = (self.record.twilio_sip_name or '').strip()
            if (not self.name or not self.name.isprintable() or len(self.name) > 255
                    or self.name == item.friendly_name):
                raise ValidationError('Enter a different display name of up to 255 printable characters.')
            state['name'] = item.friendly_name
            lines += ['Rename %s · %s → %s' % (self.primary, item.friendly_name, self.name),
                      'Shared list. A changed name can prevent automatic cleanup.']
            self.target = self.primary
        elif self.op in ('attach', 'detach'):
            self._mapping_plan(state, lines)
        else:
            raise ValidationError('Select a SIP access operation.')
        digest = revision(self.account, region(self.record.env), self.record.sid, self.record.domain_name,
                          self.primary, state, self.op, self.target, self.record.twilio_sip_name, self.direct,
                          self.record.twilio_sip_ack)
        return digest, '\n'.join(lines)

    def _mapping_plan(self, state, lines):
        is_list = valid_sid(self.target, 'CL')
        if self.target == self.primary or not (is_list or valid_sid(self.target, 'AL')):
            raise ValidationError('Enter a secondary credential list (CL) or IP access list (AL) SID.')
        self.prefix = self.target[:2]
        modern = 'INVITE' if is_list else 'IP'
        self.key = ('Direct credentials' if is_list else 'Direct IP') if self.direct else modern
        exists = self.target in state[self.key]
        if (self.op == 'detach') != exists or self.op == 'attach' and self.target in state[modern]:
            raise ValidationError('The requested mapping is already present or already absent. Inspect the domain.')
        if exists:
            row = request('SIP mapping', self.mapping()(self.target).fetch)
            sip_check(row, self.account, self.prefix, self.target, self.direct)
        endpoint = (self.sip.credential_lists if is_list else self.sip.ip_access_control_lists)(self.target)
        row = sip_check(request('SIP access list', endpoint.fetch), self.account, self.prefix, self.target)
        state['target'] = row.friendly_name
        lines.append('%s %s · %s · %s' % (self.op.title(), self.key, self.target, row.friendly_name))
        if is_list:
            users = credential_users(self.sip, self.account, self.target)
            if self.op == 'attach':
                siblings = set(state['INVITE']) | set(state.get('Direct credentials', {}))
                if not users or any(users.keys() & credential_users(self.sip, self.account, sid).keys()
                                    for sid in sorted(siblings)):
                    raise ValidationError('Choose a non-empty list with no overlapping SIP usernames.')
                local = self.record.env['connect.user'].sudo().with_context(active_test=False).search(
                    [('domain', '=', self.record.id), ('username', '!=', False)])
                if any(rec.username.casefold() in users for rec in local):
                    raise ValidationError('A secondary username conflicts with an assigned employee.')
            state['members'] = users
            lines.append('%d credentials · affects permission to place calls' % len(users))
        else:
            addresses = sip_addresses(endpoint, self.account, self.target)
            if self.op == 'attach' and not addresses:
                raise ValidationError('An empty IP list can lock out all phones.')
            state['members'] = addresses
            lines += ['Changing IP filters can interrupt calls or broaden access.'] + sorted(addresses.values())
        if self.direct:
            lines.append('Compatibility API · one direct domain mapping only')

    def submit(self):
        if self.op == 'rename':
            item = request('credential list rename', self.sip.credential_lists(self.primary).update,
                           friendly_name=self.name)
            sip_check(item, self.account, 'CL', self.primary)
            if item.friendly_name != self.name:
                raise UserError('Twilio did not confirm the requested list name.')
        elif self.op == 'attach':
            key = 'credential_list_sid' if self.prefix == 'CL' else 'ip_access_control_list_sid'
            item = request('adding a SIP mapping', self.mapping().create, **{key: self.target})
            sip_check(item, self.account, self.prefix, self.target, self.direct)
        elif not request('removing a SIP mapping', self.mapping()(self.target).delete):
            raise UserError('Twilio did not confirm the SIP mapping removal.')
        return {'sid': self.target}

    def verified(self):
        state = self.snapshot()
        if self.op == 'rename':
            item = request('credential list', self.sip.credential_lists(self.primary).fetch)
            return sip_check(item, self.account, 'CL', self.primary).friendly_name == self.name
        if self.op == 'detach':
            return self.target not in state[self.key]
        if self.target not in state[self.key]:
            return False
        item = request('SIP mapping', self.mapping()(self.target).fetch)
        sip_check(item, self.account, self.prefix, self.target, self.direct)
        return True


class SipSettings(models.Model):
    _inherit = 'connect.settings'

    twilio_manage_sip_access = fields.Boolean('Allow SIP list and mapping changes', groups=ADMIN)

    def write(self, vals):
        if (vals.get('twilio_allow_routing') is False
                or any(k in vals and any(row[k] != vals[k] for row in self) for k in ('account_sid', 'twilio_region'))):
            vals = dict(vals, twilio_manage_sip_access=False)
        return super().write(vals)


class Domain(models.Model):
    _inherit = 'connect.twilio.domain'

    twilio_sip_operation = fields.Selection([
        ('inspect', 'Inspect lists and mappings'), ('rename', 'Rename employee list'),
        ('attach', 'Add a list for calls'), ('detach', 'Remove a list from calls')],
        'SIP access', groups=ADMIN, default='inspect', copy=False)
    twilio_sip_direct = fields.Boolean('Use direct domain mappings (compatibility)', groups=ADMIN, copy=False)
    twilio_sip_target = fields.Char('Secondary list SID', groups=ADMIN, copy=False)
    twilio_sip_name = fields.Char('New list name', groups=ADMIN, copy=False)
    twilio_sip_ack = fields.Boolean('I checked the impact on all phones and applications', groups=ADMIN, copy=False)
    twilio_sip_enabled = fields.Boolean(compute='_compute_sip_access', groups=ADMIN)
    twilio_sip_review_preview = fields.Text('Access review', groups=ADMIN, readonly=True, copy=False)
    twilio_sip_review_revision = fields.Char(groups=ADMIN, readonly=True, copy=False)
    twilio_sip_review_checked = fields.Datetime(groups=ADMIN, readonly=True, copy=False)
    twilio_sip_review_reviewer = fields.Many2one('res.users', groups=ADMIN, readonly=True, copy=False)
    twilio_sip_result = fields.Text('Last SIP change', groups=ADMIN, readonly=True, copy=False)
    twilio_sip_used_direct = fields.Boolean(groups=ADMIN, readonly=True, copy=False)

    def _compute_sip_access(self):
        settings = self.env['connect.settings']
        self.twilio_sip_enabled = bool(settings.get_param('twilio_manage_sip_access')
                                       and settings.get_param('twilio_allow_routing'))

    @api.onchange('twilio_sip_operation')
    def _onchange_sip_access(self):
        self.twilio_sip_target = self.twilio_sip_name = self.twilio_sip_direct = self.twilio_sip_ack = False

    @api.model_create_multi
    def create(self, vals_list):
        if (any(RESULTS.intersection(vals) for vals in vals_list)
                or any(self.env.context.get('default_' + key) for key in RESULTS)):
            raise AccessError('Use the SIP review actions on a linked domain.')
        return super().create(vals_list)

    def write(self, vals):
        if RESULTS.intersection(vals):
            raise AccessError('Use the SIP review actions on a linked domain.')
        if SCOPE.intersection(vals) or 'twilio_sip_ack' in vals:
            vals = dict(vals, **review_values(self, PREFIX, False, False))
            vals.setdefault('twilio_sip_ack', False)
            if 'twilio_sip_operation' in vals:
                for key in SCOPE - {'twilio_sip_operation'}:
                    vals.setdefault(key, False)
        return super().write(vals)

    def action_twilio_sip_review(self):
        digest, preview = SipDomainAccess(self).plan()
        super().write(review_values(self, PREFIX, digest, preview))
        return reload_form()

    def action_twilio_sip_apply(self):
        check_review(self, PREFIX)
        settings = self.env['connect.settings']
        if (not self.twilio_sip_ack or not settings.get_param('twilio_manage_sip_access')
                or not settings.get_param('twilio_allow_routing')):
            raise AccessError('Enable SIP mapping changes and acknowledge the effect on calling first.')
        verified_callbacks(self.env)
        plan = SipDomainAccess(self)
        digest, preview = plan.plan()
        if not digest or digest != self.twilio_sip_review_revision:
            raise UserError('SIP mappings or list members changed. Review access again.')
        try:
            paid_request(self.env, 'SipDomainAccess', digest, plan.op, plan.submit)
        except UserError as exc:
            if rejection(exc):
                raise UserError('Twilio rejected the change (%s). Nothing was changed. Correct it and review it again.'
                                % rejection(exc)) from None
            # Even a timed-out POST may have been accepted. Never repeat the write.
            pass
        try:
            confirmed = plan.verified()
        except UserError:
            confirmed = False
        message = 'Verified in Twilio' if confirmed else 'Change unconfirmed. Inspect the domain in Twilio.'
        super().write(dict(review_values(self, PREFIX, False, False),
                           twilio_sip_result='%s · %s UTC\n%s' % (message, fields.Datetime.now(), preview),
                           twilio_sip_used_direct=self.twilio_sip_used_direct or bool(plan.direct),
                           twilio_sip_operation='inspect', twilio_sip_name=False, twilio_sip_ack=False,
                           twilio_sip_target=False, twilio_sip_direct=False))
        return reload_form()

    def _check_sip_retirement(self, endpoint, account):
        if sip_rows(endpoint.auth.calls.ip_access_control_list_mappings, account, 'AL'):
            raise ValidationError('Review the IP access list mappings before retiring the domain.')
        if self.twilio_sip_used_direct:
            lists = sip_rows(endpoint.credential_list_mappings, account, 'CL', domain=self.sid)
            if (set(lists) - {self.cred_list_sid}
                    or sip_rows(endpoint.ip_access_control_list_mappings, account, 'AL', domain=self.sid)):
                raise ValidationError('Remove additional direct SIP mappings before retiring the domain.')
