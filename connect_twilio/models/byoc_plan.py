"""Build a short-lived, dependency-aware change without following remote URLs."""

from copy import deepcopy
import re

from odoo.exceptions import UserError, ValidationError

from .byoc_api import ACTIONS, KINDS, callback_hosts, checked, target, target_label, text
from .sip_access_list import network
from .twilio_api import callback_url, read_pages, revision


def consumers(api, kind, key, value):
    return sorted(sid for sid, item in api.directory(kind).items() if item.get(key) == value)


def usable(policy):
    if not any(t['enabled'] for t in policy['targets'].values()):
        raise ValidationError('The outbound policy must have an enabled SIP target.')


class ByocPlan:
    def __init__(self, record, api):
        self.api = api
        self.record = record
        self.kind, self.sid, self.op = record.kind, record.sid, record.operation
        self.body, self.dependencies = {}, {}
        self.child = None
        self.active = record.env['connect.settings'].get_param('twilio_byoc_route_id')
        local_reset = self.op == 'deactivate'
        if ((record.state not in ('linked', 'draft') and not (local_reset and record.state == 'uncertain'))
                or record.lookup or self.op not in ACTIONS
                or not self.sid and self.op != 'save'):
            raise ValidationError('Use a linked BYOC resource or create a new draft.')
        if local_reset:
            self.dependencies['local'] = (record.state, record.remote_revision)
        self.before = api.get(self.kind, self.sid) if self.sid and not local_reset else {}
        if self.sid and not local_reset and record.remote_revision != revision(self.before):
            raise UserError('This BYOC resource changed in Twilio. Reload it first.')
        self.lines = ['%s · %s · %s' % (record.account_sid, KINDS[self.kind][1], self.sid or 'new'),
                      '%s · %s' % (ACTIONS[self.op], text(record.reference, 255))]
        if self.kind in ('ip', 'mapping') and not record.interconnect:
            raise ValidationError('Confirm the Interconnect configuration in this account first.')
        if self.op == 'retire':
            self._retire()
        elif self.op in ('activate', 'deactivate'):
            self._carrier()
        elif self.op in ('add', 'edit', 'remove'):
            self._target()
        else:
            self._save()
        self.digest = revision(record.id, record.account_sid, record.region, record.reference, self.kind, self.sid,
                               self.op, self.child, self.active.id if self.active else False, self.before,
                               self.dependencies, self.body, self.lines)

    def _related(self, kind, sid):
        key = checked(sid, KINDS[kind][0])
        if key not in self.dependencies:
            self.dependencies[key] = self.api.get(kind, sid)
        return self.dependencies[key]

    def _policy(self, sid):
        data = self._related('policy', sid)
        usable(data)
        self.lines.append('Policy · %s · %s' % (sid, data['friendly_name']))
        self.lines += [target_label(v) for _, v in sorted(data['targets'].items())]

    def _carrier(self):
        if self.kind != 'trunk':
            raise ValidationError('Only a BYOC trunk can be selected for outbound calls.')
        if self.op == 'deactivate':
            if self.active != self.record:
                raise ValidationError('This trunk is not selected.')
            self.lines.append('Return external telephone calls to the default Twilio route. '
                              'This changes local selection only. Twilio resources stay unchanged.')
        else:
            if self.active == self.record:
                raise ValidationError('The trunk is already selected.')
            self._policy(self.before['connection_policy_sid'])
            self.lines.append('Outbound telephone calls · %s → %s' % (
                self.active.sid if self.active else 'Twilio default', self.sid))

    def _retire(self):
        if not self.record.created_here or self.active == self.record:
            raise ValidationError('Only an inactive Connect-created resource can be retired.')
        if self.kind == 'policy':
            busy = self.before['targets'] or consumers(self.api, 'trunk', 'connection_policy_sid', self.sid)
        elif self.kind == 'trunk':
            busy = consumers(self.api, 'domain', 'byoc_trunk_sid', self.sid)
        elif self.kind == 'domain':
            resource = self.api.client.sip.domains(self.sid).auth
            busy = (consumers(self.api, 'mapping', 'sip_domain_sid', self.sid)
                    or consumers(self.api, 'trunk', 'from_domain_sid', self.sid)
                    or read_nonempty(resource.calls.ip_access_control_list_mappings)
                    or read_nonempty(resource.calls.credential_list_mappings)
                    or read_nonempty(resource.registrations.credential_list_mappings))
        elif self.kind == 'ip':
            busy = consumers(self.api, 'mapping', 'ip_record_sid', self.sid)
        else:
            busy = False
        if busy:
            raise ValidationError('Remove the dependent routes, mappings or targets first.')
        self.lines.append('Delete in Twilio · %s' % self.record.name)

    def _target(self):
        rec = self.record
        if self.kind != 'policy':
            raise ValidationError('Select a connection policy to change a target.')
        trunks = consumers(self.api, 'trunk', 'connection_policy_sid', self.sid)
        self.dependencies['trunks'] = trunks
        self.lines.append('Affected trunks · ' + (', '.join(trunks) or 'none'))
        remaining = self.before['targets'].copy()
        if self.op == 'remove' and not rec.created_here:
            raise ValidationError('Remove targets on imported policies in Twilio.')
        if self.op in ('edit', 'remove'):
            self.child = rec.target_id.sid
            if (rec.target_id.route_id != rec or self.child not in remaining
                    or self.api.get_target(self.sid, self.child) != remaining[self.child]):
                raise ValidationError('Reload the selected target on its original policy.')
            self.lines.append('Current · ' + target_label(remaining.pop(self.child)))
        if self.op != 'remove':
            self.body = target(rec.target_name, rec.target_uri, rec.priority, rec.weight, rec.target_enabled)
            if any(row['target'] == self.body['target'] for row in remaining.values()):
                raise ValidationError('This target is already on the policy.')
            if self.child and self.body == self.before['targets'][self.child]:
                raise ValidationError('There is no change to the selected target.')
            remaining[self.child or 'new'] = self.body
            self.lines.append('Proposed · ' + target_label(self.body))
        if trunks:
            usable({'targets': remaining})

    def _save(self):
        rec = self.record
        if self.kind != 'mapping':
            self.body['friendly_name'] = text(rec.name)
        if self.kind == 'trunk':
            self._trunk()
        elif self.kind == 'domain':
            if not re.fullmatch(r'[a-z0-9][a-z0-9-]{0,62}\.sip\.twilio\.com', rec.hostname or ''):
                raise ValidationError('Enter the complete lowercase termination hostname ending in .sip.twilio.com.')
            if rec.env['connect.twilio.domain'].search_count([('subdomain', '=', rec.hostname.split('.')[0])]):
                raise ValidationError('An employee SIP domain cannot be used for carrier termination.')
            self._related('trunk', rec.trunk_sid)
            if self.sid and (self.before['byoc_trunk_sid'] != rec.trunk_sid or self.before['domain_name'] != rec.hostname):
                raise ValidationError('Keep the original termination hostname and trunk.')
            self.body.update(domain_name=rec.hostname, byoc_trunk_sid=rec.trunk_sid, secure=rec.secure,
                             sip_registration=False)
            if not rec.secure:
                self.lines.append('Secure SIP is off. TLS and SRTP are not required.')
        elif self.kind == 'ip':
            if not self.sid:
                net = network(rec.ip_network)
                self.body.update(ip_address=str(net.network_address), cidr_prefix_length=net.prefixlen)
                for other in self.api.directory('ip').values():
                    if net.overlaps(network('%s/%s' % (other['ip_address'], other['cidr_prefix_length']))):
                        raise ValidationError('The Interconnect IP range overlaps an existing record.')
            else:
                self.dependencies['mappings'] = consumers(self.api, 'mapping', 'ip_record_sid', self.sid)
        elif self.kind == 'mapping':
            data = self._related('ip', rec.ip_sid)
            destination = self._related('domain', rec.domain_sid)
            self.lines.append('Interconnect · %s/%d → %s' % (
                data['ip_address'], data['cidr_prefix_length'], destination['domain_name']))
            if not self.sid:
                if consumers(self.api, 'mapping', 'ip_record_sid', rec.ip_sid):
                    raise ValidationError('This IP record already has a source mapping.')
                self.body['ip_record_sid'] = rec.ip_sid
            elif self.before['ip_record_sid'] != rec.ip_sid:
                raise ValidationError('The source IP cannot be replaced on a mapping.')
            self.body['sip_domain_sid'] = rec.domain_sid
        if self.sid and all(self.before.get(k) == v for k, v in self.body.items()):
            raise ValidationError('This resource already has the requested settings.')
        for key, value in sorted(self.body.items()):
            if not key.endswith(('_url', '_method')):
                self.lines.append('%s · %s → %s' % (key, self.before.get(key) or '—', value))

    def _trunk(self):
        rec = self.record
        if rec.policy_sid:
            self._policy(rec.policy_sid)
            self.body['connection_policy_sid'] = rec.policy_sid
        elif self.before.get('connection_policy_sid'):
            raise ValidationError('Select a valid outbound policy. An empty field cannot detach it.')
        if rec.domain_sid:
            domain = self._related('domain', rec.domain_sid)
            self.lines.append('From identity · %s · incoming trunk stays %s' % (
                domain['domain_name'], domain['byoc_trunk_sid']))
            self.body['from_domain_sid'] = rec.domain_sid
        elif self.before.get('from_domain_sid'):
            raise ValidationError('Preserve the current From domain or select another verified domain.')
        if rec.cnam and not self.before.get('cnam_lookup_enabled') and not rec.confirm_fees:
            raise ValidationError('Acknowledge the additional CNAM lookup charges before enabling it.')
        self.body['cnam_lookup_enabled'] = rec.cnam
        if not rec.publish_callbacks:
            self.lines.append('Keep the existing callback configuration.')
            return
        app = rec.application_id
        if not app or app.twilio_linked:
            raise ValidationError('Select a local Connect TwiML application.')
        app._check_binding()
        path = 'twiml/%s' % app.id
        self.body.update(voice_url=callback_url(rec.env, path), voice_method='POST',
                         status_callback_url=callback_url(rec.env, 'callstatus'), status_callback_method='POST')
        fallback = rec.env['connect.settings'].get_param('api_fallback_url')
        if fallback:
            self.body.update(voice_fallback_url=callback_url(rec.env, path, base=fallback),
                             voice_fallback_method='POST')
        elif self.before.get('voice_fallback_url'):
            raise ValidationError('Configure a fallback before replacing a trunk with external failover.')
        self.dependencies['app'] = [app.id, app.write_date]
        self.lines += ['Existing callbacks', callback_hosts(self.before), 'New POST callbacks · ' + app.name,
                       callback_hosts(self.body)]

    def verify(self, receipt):
        sid = receipt['sid']
        result = self.api.get(self.kind, sid, allow_missing=self.op == 'retire')
        if self.op == 'retire':
            if result is not None:
                raise UserError('Twilio did not confirm removal.')
            return None
        if self.op in ('add', 'edit', 'remove'):
            expected = deepcopy(self.before)
            if self.op == 'remove':
                expected['targets'].pop(self.child)
            else:
                expected['targets'][receipt['child']] = self.body
            if result != expected:
                raise UserError('Twilio did not confirm the requested target changes.')
        elif (any(result.get(k) != v for k, v in self.body.items())
              or any(result[k] != v for k, v in self.before.items() if k not in self.body)):
            raise UserError('Twilio did not confirm all BYOC settings.')
        return result


def read_nonempty(resource):
    return bool(read_pages(resource, 'termination domain associations'))
