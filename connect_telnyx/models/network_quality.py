"""One numeric quality summary per verified employee WebRTC leg (ADR-090)."""
from odoo.addons.connect import compat
import math

from odoo import _ as translate
from odoo import api, fields, models
from odoo.exceptions import ValidationError


ADMIN = 'connect.group_admin'
LIMITS = {'samples': 100000, 'received': 100000000, 'lost': 100000000,
          'jitter': 60000, 'rtt': 60000}


def _summary(raw):
    """Treat submitted counters as untrusted. Never accept arbitrary SDK reports."""
    if not isinstance(raw, dict) or set(raw) != set(LIMITS):
        raise ValidationError('Expected only web phone audio counters.')
    for field, limit in LIMITS.items():
        value = raw[field]
        if field in ('rtt', 'jitter') and value is None:
            continue
        if type(value) is not int or not 0 <= value <= limit:
            raise ValidationError('Invalid web phone quality measurement.')
    if not raw['samples'] or not raw['received']:
        raise ValidationError('No received audio was measured.')
    loss = 100 * raw['lost'] / (raw['received'] + raw['lost'])
    mos = None
    if raw['jitter'] is not None and raw['rtt'] is not None:
        # Same delay and loss model as the vendored SDK, applied to this leg's
        # averages. Clamp the rating before the polynomial for extreme loss.
        delay = raw['jitter'] + raw['rtt'] / 2
        penalty = 0.024 * delay + 0.11 * max(0, delay - 177.3)
        rating = max(0, 93.2 - penalty - 20 * math.log1p(loss))
        mos = round(max(1, 1 + .035 * rating + 7e-6 * rating * (rating - 60) * (100 - rating)), 2)
    return dict(raw, loss=round(loss, 2), mos=mos)


class NetworkChannel(models.Model):
    _inherit = 'connect.channel'

    telnyx_network_data = compat.Json(groups=ADMIN, copy=False, readonly=True)

    @api.constrains('telnyx_network_data')
    def _validate_network_data(self):
        for leg in self:
            data = leg.telnyx_network_data
            if not data:
                continue
            if (not self.env.su or not isinstance(data, dict)
                    or set(data) != set(LIMITS) | {'reporter', 'company', 'mos', 'loss'}
                    or data['reporter'] != self.env.uid or data['company'] not in self.env.companies.ids
                    or data != dict(_summary({k: data[k] for k in LIMITS}),
                                    reporter=self.env.uid, company=data['company'])):
                raise ValidationError('Save a web phone report from its verified channel.')

    @api.model
    def telnyx_save_quality(self, identity, counters):
        """One final sample, without interfering with hangup or recording."""
        if (not isinstance(identity, dict) or set(identity) not in ({'channel_sid'}, {'rtc_id'})
                or not self.env.user.active):
            return False
        report = _summary(counters)
        channel = self._telnyx_browser_leg(identity, lock=True, report=True)
        if not channel or channel.telnyx_network_data:
            return False
        company = channel.call._telnyx_route_company() or channel.call.company_id or channel.company_id
        if not company or company not in self.env.companies:
            return False
        actor = (channel.caller_pbx_user if 'rtc_id' in identity or channel.telnyx_browser_callback
                 else channel.called_pbx_user)
        if not actor.telnyx_save_network_quality or company not in actor.user.company_ids:
            return False
        channel.telnyx_network_data = dict(report, reporter=self.env.uid, company=company.id)
        return True


class NetworkCall(models.Model):
    _inherit = 'connect.call'

    telnyx_network_summary = fields.Text('Web phone quality', compute='_compute_telnyx_network_summary',
                                         groups='connect.group_user,connect.group_admin', compute_sudo=False)

    @api.depends('channels.telnyx_network_data')
    @api.depends_context('uid', 'company', 'allowed_company_ids')
    def _compute_telnyx_network_summary(self):
        admin = self.env.user.has_group(ADMIN)
        companies = self.env.companies.ids
        for call in self:
            rows = []
            for leg in call.channels:
                data = leg.sudo().telnyx_network_data
                if (not data or data['company'] not in companies
                        or (not admin and data['reporter'] != self.env.uid) or not compat.has_access(leg, 'read')):
                    continue
                person = self.env['res.users'].browse(data['reporter']).exists()
                label = person.display_name if person and compat.has_access(person, 'read') else translate('Web phone')
                rows.append(translate(
                    '%(label)s · Estimated MOS %(mos)s · Packet loss %(loss)s%% · Jitter %(jitter)s · '
                    'Round trip %(rtt)s · Samples %(count)s',
                    label=label, mos=data['mos'] if data['mos'] is not None else '—', loss=data['loss'],
                    jitter='%s ms' % data['jitter'] if data['jitter'] is not None else '—',
                    rtt='%s ms' % data['rtt'] if data['rtt'] is not None else '—', count=data['samples']))
            call.telnyx_network_summary = '\n'.join(rows) or False
