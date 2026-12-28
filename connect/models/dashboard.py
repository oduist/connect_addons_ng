"""Conversation counts, local reporting periods and access-checked drilldowns."""
from odoo.addons.connect import compat
from collections import defaultdict
from datetime import datetime, time, timedelta

import pytz

from odoo import api, fields, models
from odoo.exceptions import AccessError, ValidationError

from .call import CALL_END_STATUSES

DIRECTIONS = ('incoming', 'outgoing', 'internal')
PROGRESS = ('queued', 'initiated', 'ringing', 'in-progress')


def window(start, end, zone):
    """Use local midnights so changing UTC offsets do not shift the comparison."""
    def boundary(day):
        instant = zone.localize(datetime.combine(day, time.min))
        return fields.Datetime.to_string(instant.astimezone(pytz.UTC).replace(tzinfo=None))
    return [('started_at', '>=', boundary(start)), ('started_at', '<', boundary(end + timedelta(days=1)))]


class CallDashboard(models.Model):
    _inherit = 'connect.call'

    is_call_attempt = fields.Boolean(string='Linked attempt', compute='_compute_call_attempt',
                                     store=True, index=True, compute_sudo=True)
    handled_call = fields.Boolean(string='Handled', compute='_compute_handled_call',
                                  store=True, compute_sudo=True)

    @api.depends('parent_call')
    def _compute_call_attempt(self):
        for call in self:
            call.is_call_attempt = bool(call.parent_call)

    @api.depends('direction', 'status', 'answered_user')
    def _compute_handled_call(self):
        for call in self:
            call.handled_call = bool(call.answered_user or (
                call.direction == 'outgoing' and call.status == 'completed'))

    @api.model
    def _dashboard_domain(self, scope, filters):
        if scope != 'all':
            raise ValidationError('Select a supported report.')
        if set(filters) - {'direction', 'status', 'employee', 'country', 'contact', 'recorded'}:
            raise ValidationError('Unsupported report filter.')
        domain = [('is_call_attempt', '=', False)]
        for field, choices in [('direction', DIRECTIONS), ('status', (*CALL_END_STATUSES, *PROGRESS))]:
            if filters.get(field):
                if filters[field] not in choices:
                    raise ValidationError('Check the call direction and status.')
                domain.append((field, '=', filters[field]))
        for field in ('employee', 'country', 'contact'):
            value = filters.get(field)
            if value:
                if type(value) is not int or value < 1:
                    raise ValidationError('Select a valid filter value.')
                if field == 'employee':
                    domain.extend(['|', '|', ('caller_user', '=', value), ('answered_user', '=', value),
                                   ('called_users', 'in', [value])])
                else:
                    domain.append(('contact_country' if field == 'country' else 'partner', '=', value))
        if filters.get('recorded'):
            domain.append(('recording_ids', '!=', False))
        return domain

    @api.model
    def _dashboard_series(self, base, start, end, zone):
        domain = base + window(start, end, zone)
        count = (end - start).days + 1
        buckets = [{'date': (start + timedelta(days=i)).isoformat(), 'total': 0, 'incoming': 0, 'outgoing': 0,
                    'handled': 0, 'seconds': 0, 'average': 0,
                    'period': window(start + timedelta(days=i), start + timedelta(days=i), zone)}
                   for i in range(count)]
        summary = {k: 0 for k in ('total', 'incoming', 'outgoing', 'internal', 'handled', 'seconds', 'average')}
        for at, direction, handled, volume, seconds in compat.read_group(self,
                domain, ['started_at:day', 'direction', 'handled_call'], ['__count', 'duration:sum']):
            day = at.date() if isinstance(at, datetime) else at
            index = (day - start).days
            for values in ([summary, buckets[index]] if 0 <= index < count else [summary]):
                values['total'] += volume
                values['seconds'] += seconds or 0
                values['handled'] += volume if handled else 0
                if direction in DIRECTIONS:
                    values[direction] = values.get(direction, 0) + volume
        for values in [summary, *buckets]:
            if values['total']:
                values['average'] = round(values['seconds'] / values['total'], 1)
        return {'start': start.isoformat(), 'end': end.isoformat(), 'domain': domain,
                'summary': summary, 'days': buckets}

    @api.model
    def _dashboard_leaders(self, domain, country=False, viewer=None):
        sums = defaultdict(lambda: [0, 0])
        groups = [('contact_country', [])] if country else [
            ('caller_user', [('direction', '=', 'outgoing')]),
            ('answered_user', [('direction', '!=', 'outgoing')]),
        ]
        for key, extra in groups:
            for entity, volume, duration in compat.read_group(self,
                    domain + extra + [(key, '!=', False)], [key], ['__count', 'duration:sum']):
                sums[entity.id][0] += volume
                sums[entity.id][1] += duration or 0
        ranked = sorted(sums, key=lambda uid: (-sums[uid][0], -sums[uid][1], uid))
        model = 'res.country' if country else 'res.users'
        env = self.env if viewer is None else viewer.env
        allowed = [('id', 'in', ranked)]
        if viewer is not None and not country:
            allowed.extend([('share', '=', False), ('company_ids', 'in', env.companies.ids)])
        visible = env[model].with_context(active_test=False).search(allowed)
        # Hidden records must not take the places of visible ones.
        shown = set(visible.ids)
        leaders = [uid for uid in ranked if uid in shown][:8]
        names = {r.id: r.display_name for r in visible.browse(leaders)}
        if viewer is not None:
            return [{'id': i, 'name': names[uid], 'count': sums[uid][0], 'seconds': sums[uid][1]}
                    for i, uid in enumerate(leaders)]
        return [{
            'id': uid, 'name': names[uid], 'count': sums[uid][0], 'seconds': sums[uid][1],
            'filter': [('contact_country', '=', uid)] if country else [
                '|', '&', ('direction', '=', 'outgoing'), ('caller_user', '=', uid),
                '&', ('direction', '!=', 'outgoing'), ('answered_user', '=', uid)],
        } for uid in leaders]

    @api.model
    def _dashboard_extra(self, scope, current, previous):
        return {}

    @api.model
    def _dashboard_company_extra(self, scope, current, previous):
        """Provider aggregates. Called in the viewer's original environment."""
        return {}

    @api.model
    def _company_dashboard(self, scope, filters, base, start, end, zone, length):
        # Check the context and related entities before elevating aggregation.
        companies = self.env.companies
        if not companies or not self.env.su and not companies <= self.env.user.company_ids:
            raise AccessError('Select a permitted company.')
        if any(value for key, value in filters.items()
               if key not in ('direction', 'status', 'employee', 'country')):
            raise AccessError('Only aggregate filters are available for the company report.')
        if filters.get('employee') and not compat.search_count(self.env['res.users'], [
                ('id', '=', filters['employee']), ('share', '=', False),
                ('company_ids', 'in', companies.ids)], limit=1):
            raise AccessError('Select an employee in the active companies.')
        domain = base + [('company_id', 'in', companies.ids),
                         '|', '|', ('partner', '=', False), ('partner.company_id', '=', False),
                         ('partner.company_id', 'in', companies.ids)]
        report = self.sudo()
        current = report._dashboard_series(domain, start, end, zone)
        previous = report._dashboard_series(domain, start - timedelta(days=length),
                                            start - timedelta(days=1), zone)
        now = current.pop('domain')
        before = previous.pop('domain')
        for day in current['days'] + previous['days']:
            day.pop('period', None)
        return {
            'aggregate_only': True, 'can_supervise': True,
            'companies': companies.mapped('display_name'),
            'current': current, 'previous': previous, 'tz': zone.zone,
            'employees': report._dashboard_leaders(now, viewer=self),
            'countries': report._dashboard_leaders(now, country=True, viewer=self),
            'extra': self._dashboard_company_extra(scope, now, before),
        }

    @api.model
    def call_dashboard(self, scope='all', start=False, end=False, filters=None, days=7, company_report=False):
        if not (self.env.su or self.env.user.has_group('connect.group_user')
                or self.env.user.has_group('connect.group_admin')):
            raise AccessError('Connect access is required.')
        compat.check_access(self, 'read')
        supervisor = self.env.su or self.env.user.has_group('connect.group_reporting')
        if type(company_report) is not bool or company_report and not supervisor:
            raise AccessError('Company totals require Connect Supervisor access.')
        if type(days) is not int or days not in (1, 7, 30, 90) or (filters is not None and not isinstance(filters, dict)):
            raise ValidationError('Choose a reporting period and valid filters.')
        try:
            tz = self.env.context.get('tz') or self.env.user.tz or 'UTC'
            zone = pytz.timezone(tz)
            end = fields.Date.to_date(end) if end else fields.Date.context_today(self)
            start = fields.Date.to_date(start) if start else end - timedelta(days=days - 1)
            length = (end - start).days + 1
            if not 1 <= length <= 366 or not 1901 <= start.year <= end.year <= 9998:
                raise ValueError()
        except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
            raise ValidationError('Use a valid local date range of up to 366 days.') from None
        report = self.with_context(tz=tz)
        filters = dict(filters or {})
        base = report._dashboard_domain(scope, filters.copy())
        if company_report:
            return report._company_dashboard(scope, filters, base, start, end, zone, length)
        current = report._dashboard_series(base, start, end, zone)
        previous = report._dashboard_series(base, start - timedelta(days=length), start - timedelta(days=1), zone)
        return {'current': current, 'previous': previous, 'base': base, 'tz': tz,
                'can_supervise': supervisor, 'aggregate_only': False,
                'search_view': self.env.ref('connect.view_call_report_search').id,
                'employees': report._dashboard_leaders(current['domain']),
                'countries': report._dashboard_leaders(current['domain'], country=True),
                'recorded': report.search_count(current['domain'] + [('recording_ids', '!=', False)]),
                'extra': report._dashboard_extra(scope, current['domain'], previous['domain'])}
