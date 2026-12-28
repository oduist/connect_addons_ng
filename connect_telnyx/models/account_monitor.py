"""Read-only account checks. Resource changes always require separate review."""
from decimal import Decimal
import math
from urllib.parse import urlsplit

from odoo import api, fields, models, release
from odoo.exceptions import UserError, ValidationError

from .number_catalog import CURRENCY
from .recording_control import UUID
from .utils import has_errors

ADMIN = 'connect.group_admin'
ORDER_CONDITIONS = {
    'when a number order completes': ('number orders',),
    'when an advanced order status changes': ('special request status',),
    'advanced order comment updates': ('new comments',),
    'advanced order all updates': ('special request status', 'new comments'),
}


def order_subscriptions(endpoint, channels, conditions, subscriptions):
    """Return only the topics that have an enabled route to this database."""
    matching = {key: row['notification_profile_id'] for key, row in channels.items()
                if row.get('channel_type_id') == 'webhook' and row.get('channel_destination') == endpoint
                and row.get('notification_profile_id')}
    covered = set()
    for sub in subscriptions.values():
        condition = conditions.get(sub.get('notification_event_condition_id')) or {}
        if (sub.get('status') != 'enabled' or sub.get('associated_record_type') not in (None, 'account')
                or condition.get('enabled') is not True or condition.get('associated_record_type') != 'account'
                or 'webhook' not in (condition.get('supported_channels') or [])):
            continue
        channel = sub.get('notification_channel_id')
        profile = sub.get('notification_profile_id')
        if channel:
            if channel not in matching or profile and matching[channel] != profile:
                continue
        elif condition.get('allow_multiple_channels') is not True or profile not in matching.values():
            continue
        covered.update(ORDER_CONDITIONS.get((condition.get('name') or '').strip().lower(), ()))
    return covered


def route_changes(plan):
    """Count changed resources once, even if both destinations changed."""
    numbers = sum(
        1 for row in plan['rows'] if not row['ignored'] and (
            row['action'] in ('Archive', 'Import') or row['before'] != row['after']
            or row['profile'] != row['next_profile']))
    services = sum(
        1 for service in plan['services'] if service['before'] != service['after']
        or service.get('status') != service.get('next_status'))
    return numbers, services


class AccountMonitor(models.Model):
    _inherit = 'connect.settings'

    telnyx_monitor_account = fields.Boolean(
        string='Monitor account every 30 minutes', groups=ADMIN,
        help='Notify Connect administrators in Odoo when an account issue starts or clears.')
    telnyx_minimum_credit = fields.Float(
        string='Low credit threshold', digits=(16, 4), groups=ADMIN, default=5.0,
        help='In the Telnyx account currency. Set to zero to warn only when credit is exhausted.')
    telnyx_available_credit = fields.Char(string='Available credit', readonly=True, groups=ADMIN)
    telnyx_checked_at = fields.Datetime(string='Last account check', readonly=True, groups=ADMIN)
    telnyx_issue_types = fields.Char(readonly=True, groups=ADMIN)
    telnyx_issues = fields.Text(string='Needs attention', readonly=True, groups=ADMIN)
    telnyx_order_webhook = fields.Char(
        string='Order webhook', compute='_compute_telnyx_order_webhook', groups=ADMIN)

    @api.depends('api_url')
    def _compute_telnyx_order_webhook(self):
        for rec in self:
            base = (rec.api_url or '').rstrip('/')
            parts = urlsplit(base)
            valid = (parts.scheme == 'https' and parts.hostname and not parts.username
                     and not parts.password and not parts.query and not parts.fragment)
            rec.telnyx_order_webhook = base + '/telnyx/webhook/number_order' if valid else False

    def action_telnyx_check_order_notifications(self):
        self.ensure_one()
        self._telnyx_require_admin()
        self.check_access('read')
        self._telnyx_check_binding()
        if not self.telnyx_order_webhook or not self.telnyx_public_key or not self.telnyx_verify_requests:
            raise UserError('Set a public HTTPS URL and enable Telnyx signature verification first.')
        self._telnyx_identity()
        try:
            covered = order_subscriptions(
                self.telnyx_order_webhook, self._telnyx_inventory('notification_channels'),
                self._telnyx_inventory('notification_event_conditions'), self._telnyx_inventory('notification_settings'))
        except (UserError, KeyError, TypeError, AttributeError, ValueError):
            raise UserError('Cannot verify all notification settings. Review them in Mission Control.') from None
        missing = sorted({topic for topics in ORDER_CONDITIONS.values() for topic in topics} - covered)
        if missing:
            message = self.env._(
                'No enabled webhook confirmed for %(topics)s. Review Notification Settings in Mission Control. '
                'Scheduled status checks still work.', topics=', '.join(missing))
        else:
            message = self.env._('Webhooks are configured for orders, special requests and comments. '
                                 'This check does not send a test event.')
        return {'type': 'ir.actions.client', 'tag': 'display_notification', 'params': {
            'title': self.env._('Order notifications'), 'message': message,
            'type': 'warning' if missing else 'success', 'sticky': True}}

    @api.constrains('telnyx_minimum_credit')
    def _check_minimum_credit(self):
        for rec in self:
            if not math.isfinite(rec.telnyx_minimum_credit) or rec.telnyx_minimum_credit < 0:
                raise ValidationError('The credit threshold must be zero or a positive amount.')

    def _telnyx_credit_values(self):
        data = self._catalog_balance()
        currency = data['currency']
        if not isinstance(currency, str) or not CURRENCY.fullmatch(currency):
            raise UserError('Telnyx did not return an account currency.')
        return {
            'telnyx_balance': data['amount'] and '%s %s' % (data['amount'], currency),
            'telnyx_available_credit': data['available'] and '%s %s' % (data['available'], currency),
        }, data['available']

    def _telnyx_notify_admins(self, issues):
        group = self.env.ref(ADMIN).sudo()
        admins = group.all_user_ids if release.version_info[0] >= 19 else group.users
        partners = admins.filtered(lambda u: u.active and not u.share).mapped('partner_id')
        if 'empty' in issues:
            message = 'Available credit is exhausted. Check the Telnyx account.'
        elif 'low' in issues:
            message = 'Available credit is low. Check the Telnyx account.'
        elif issues:
            message = 'Review the account check in Telnyx settings.'
        else:
            message = 'The latest account check has no remaining warnings.'
        for partner in partners:
            self.env['bus.bus']._sendone(partner, 'simple_notification', {
                'title': 'Telnyx', 'message': message, 'sticky': bool(issues),
                'type': 'warning' if issues else 'success',
            })

    def _check_telnyx_account(self, notify=False):
        self.ensure_one()
        self._telnyx_check_binding()
        issues = {}
        values = {'telnyx_balance': False, 'telnyx_available_credit': False}
        if not self.telnyx_verify_requests or not self.telnyx_public_key:
            issues['signature'] = 'Check webhook verification and the Telnyx public key.'
        try:
            values, available = self._telnyx_credit_values()
            if available is False:
                issues['credit'] = 'Telnyx did not return available credit.'
            elif Decimal(available) <= 0:
                issues['empty'] = 'Available credit is exhausted. Calls may be blocked.'
            elif Decimal(available) <= Decimal(str(self.telnyx_minimum_credit)):
                issues['low'] = 'Available credit is at or below the warning threshold.'
        except (UserError, KeyError, TypeError, ValueError):
            issues['credit'] = 'Balance unavailable. Check the API key and Telnyx service status.'
        try:
            plan = self._telnyx_sync_snapshot()
            numbers, services = route_changes(plan)
            if any(row.get('messaging') == 'unknown' and not row['ignored'] for row in plan['rows']):
                issues['messaging'] = 'Some messaging capabilities could not be verified. Profiles will be preserved.'
            if numbers or services:
                issues['routes'] = self.env._(
                    'Review route differences for %(numbers)s numbers and %(services)s services.',
                    numbers=numbers, services=services)
        except (UserError, KeyError, TypeError, ValueError):
            issues['inventory'] = 'Inventory unavailable or incomplete. Review account access and the Connect URL.'
        previous = self.telnyx_issue_types or ''
        current = ','.join(sorted(issues))
        self.write(dict(values, telnyx_issues='\n'.join(issues.values()) or False,
                        telnyx_issue_types=current or False, telnyx_checked_at=fields.Datetime.now()))
        if notify and previous != current:
            self._telnyx_notify_admins(issues)

    def action_telnyx_check_account(self):
        self._telnyx_require_admin()
        self.check_access('write')
        self._check_telnyx_account()
        return {'type': 'ir.actions.client', 'tag': 'reload'}

    def action_telnyx_check_pay_connectors(self):
        """Check existence only. Connector settings never enter fields or notifications."""
        self.ensure_one()
        self._telnyx_require_admin()
        self.check_access('read')
        self._telnyx_check_binding()
        found = {}
        for mode in ('test', 'live'):
            try:
                body = self.sudo()._telnyx_api_request(
                    'GET', 'pay_connectors', params={'filter[mode]': mode, 'page[size]': 1}, timeout=7)
                rows = body.get('data') if isinstance(body, dict) else None
                meta = body.get('meta') if isinstance(body, dict) else None
                if (has_errors(body) or not isinstance(rows, list) or not isinstance(meta, dict) or len(rows) > 1
                        or not rows and ('end_cursor' not in meta or meta['end_cursor'])):
                    raise ValueError()
                if rows:
                    row = rows[0]
                    if (has_errors(row) or row.get('mode') != mode
                            or row.get('record_type') != 'pay_connector'
                            or not isinstance(row.get('id'), str) or not UUID.fullmatch(row['id'])):
                        raise ValueError()
                found[mode] = bool(rows)
            except (UserError, ValueError, TypeError):
                raise UserError('Could not confirm payment connector availability. '
                                'Check the account and API permissions in Telnyx.') from None
        if not any(found.values()):
            message = self.env._(
                'No test or live payment connectors are configured. '
                'Calls, messaging and account sync work without them. Connect does not collect payments.')
        else:
            test = self.env._('Test connector found.') if found['test'] else self.env._('No test connector found.')
            live = self.env._('Live connector found.') if found['live'] else self.env._('No live connector found.')
            message = ' '.join((test, live, self.env._(
                'This check does not test the payment processor. Connect does not collect payments.')))
        return {'type': 'ir.actions.client', 'tag': 'display_notification', 'params': {
            'title': self.env._('Telnyx Pay connectors'),
            'message': message, 'sticky': found['live'], 'type': 'warning' if found['live'] else 'info',
        }}

    @api.model
    def _cron_telnyx_monitor(self):
        settings = self.sudo().search([('telnyx_monitor_account', '=', True)], limit=1)
        if settings and settings._telnyx_binding_state() == 'ready':
            settings._check_telnyx_account(notify=True)
