"""Conversation counts, local reporting periods and access-checked drilldowns."""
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
    return [('create_date', '>=', boundary(start)), ('create_date', '<', boundary(end + timedelta(days=1)))]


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
        for at, direction, handled, volume, seconds in self._read_group(
                domain, ['create_date:day', 'direction', 'handled_call'], ['__count', 'duration:sum']):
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
    def _dashboard_leaders(self, domain, country=False):
        sums = defaultdict(lambda: [0, 0])
        groups = [('contact_country', [])] if country else [
            ('caller_user', [('direction', '=', 'outgoing')]),
            ('answered_user', [('direction', '!=', 'outgoing')]),
        ]
        for key, extra in groups:
            for entity, volume, duration in self._read_group(
                    domain + extra + [(key, '!=', False)], [key], ['__count', 'duration:sum']):
                sums[entity.id][0] += volume
                sums[entity.id][1] += duration or 0
        leaders = sorted(sums, key=lambda uid: (-sums[uid][0], -sums[uid][1], uid))[:8]
        model = 'res.country' if country else 'res.users'
        visible = self.env[model].with_context(active_test=False).search([('id', 'in', leaders)])
        names = {r.id: r.display_name for r in visible}
        return [{
            'id': uid, 'name': names[uid], 'count': sums[uid][0], 'seconds': sums[uid][1],
            'filter': [('contact_country', '=', uid)] if country else [
                '|', '&', ('direction', '=', 'outgoing'), ('caller_user', '=', uid),
                '&', ('direction', '!=', 'outgoing'), ('answered_user', '=', uid)],
        } for uid in leaders if uid in names]

    @api.model
    def _dashboard_extra(self, scope, current, previous):
        return {}

    @api.model
    def call_dashboard(self, scope='all', start=False, end=False, filters=None, days=7):
        if not (self.env.su or self.env.user.has_group('connect.group_user')
                or self.env.user.has_group('connect.group_admin')):
            raise AccessError('Connect access is required.')
        self.check_access('read')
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
        base = report._dashboard_domain(scope, dict(filters or {}))
        current = report._dashboard_series(base, start, end, zone)
        previous = report._dashboard_series(base, start - timedelta(days=length), start - timedelta(days=1), zone)
        return {'current': current, 'previous': previous, 'base': base, 'tz': tz,
                'search_view': self.env.ref('connect.view_call_report_search').id,
                'employees': report._dashboard_leaders(current['domain']),
                'countries': report._dashboard_leaders(current['domain'], country=True),
                'recorded': report.search_count(current['domain'] + [('recording_ids', '!=', False)]),
                'extra': report._dashboard_extra(scope, current['domain'], previous['domain'])}
