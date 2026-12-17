"""Read-only account checks. Resource changes always require separate review."""
from decimal import Decimal
import math

from odoo import api, fields, models, release
from odoo.exceptions import UserError, ValidationError

from .number_catalog import CURRENCY

ADMIN = 'connect.group_admin'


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

    @api.model
    def _cron_telnyx_monitor(self):
        settings = self.sudo().search([('telnyx_monitor_account', '=', True)], limit=1)
        if settings and settings._telnyx_binding_state() == 'ready':
            settings._check_telnyx_account(notify=True)
