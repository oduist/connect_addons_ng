"""Local planning allowances for new scheduled assistant outreach, ADR-084."""
from odoo import _ as translate
from decimal import Decimal

from odoo import api, fields, models
from odoo.exceptions import UserError, ValidationError

from .scheduled_call import ADMIN, MODEL


PRECISION = (16, 4)
RATES = ('telnyx_outreach_limit', 'telnyx_outreach_voice', 'telnyx_outreach_sms')


def _usd(value):
    amount = Decimal(str(value or 0))
    if not amount.is_finite() or amount < 0 or amount >= 10 ** 12:
        raise ValidationError('Enter a non-negative USD planning amount with up to 12 whole digits.')
    return amount.quantize(Decimal('0.0001'))


def _month():
    return fields.Datetime.now().date().replace(day=1)


class Settings(models.Model):
    _inherit = 'connect.settings'

    telnyx_outreach_budget = fields.Boolean(
        'Limit scheduled outreach', company_dependent=True, groups=ADMIN, copy=False)
    telnyx_outreach_limit = fields.Float(
        'Monthly budget (USD)', digits=PRECISION, company_dependent=True, groups=ADMIN, copy=False)
    telnyx_outreach_voice = fields.Float(
        'Per call attempt (USD)', digits=PRECISION, company_dependent=True, groups=ADMIN, copy=False)
    telnyx_outreach_sms = fields.Float(
        'Per scheduled SMS (USD)', digits=PRECISION, company_dependent=True, groups=ADMIN, copy=False)
    telnyx_outreach_reserved = fields.Float(
        'Reserved this UTC month (USD)', digits=PRECISION, compute='_outreach_reserved',
        compute_sudo=False, groups=ADMIN)

    @api.constrains(*RATES)
    def _check_outreach_rates(self):
        for row in self:
            for name in RATES:
                _usd(row[name])

    @api.depends_context('company')
    def _outreach_reserved(self):
        for row in self:
            row.telnyx_outreach_reserved = float(self.env[MODEL]._reserved_usd(self.env.company, _month()))


class ScheduledBudget(models.Model):
    _inherit = MODEL

    budget_month = fields.Date('Budget month (UTC)', readonly=True, index='btree_not_null',
                               groups=ADMIN, copy=False)
    budget_amount = fields.Float('Reserved (USD)', digits=PRECISION, readonly=True, groups=ADMIN, copy=False)
    budget_preview = fields.Char('Planning budget', compute='_budget_preview', compute_sudo=False, groups=ADMIN)
    budget_blocked = fields.Boolean(compute='_budget_preview', compute_sudo=False, groups=ADMIN)

    @api.model
    def _reserved_usd(self, company, month, exclude=0):
        # A company-wide sum must include assignments the submitting employee cannot see.
        self.flush_model(['company_id', 'budget_month', 'budget_amount'])
        self.env.cr.execute("""
            SELECT COALESCE(SUM(budget_amount), 0)
              FROM connect_telnyx_scheduled_call
             WHERE company_id = %s AND budget_month = %s AND id != %s
        """, [company.id, month, exclude])
        return Decimal(str(self.env.cr.fetchone()[0]))

    def _budget_plan(self, reserve=False):
        self.ensure_one()
        settings = self.env['connect.settings'].sudo().with_company(self.company_id).search([], limit=1)
        if not settings.telnyx_outreach_budget:
            return None
        if reserve:
            # FOR UPDATE alone does not refresh another transaction's repeatable-read
            # snapshot. Force one writer to retry before its post-commit hook exists.
            settings.flush_recordset()
            self.env.cr.execute('UPDATE connect_settings SET write_date = write_date WHERE id = %s', [settings.id])
        month = self.scheduled_at.date().replace(day=1)
        limit = _usd(settings.telnyx_outreach_limit)
        if self.channel == 'phone_call':
            amount = _usd(settings.telnyx_outreach_voice) * (1 + self.retries)
        else:
            amount = _usd(settings.telnyx_outreach_sms)
        used = self._reserved_usd(self.company_id, month, self._origin.id or 0)
        return month, amount, max(Decimal(0), limit - used)

    @api.depends('company_id', 'scheduled_at', 'channel', 'retries', 'state')
    @api.depends_context('company', 'allowed_company_ids')
    def _budget_preview(self):
        for row in self:
            row.budget_preview = False
            row.budget_blocked = False
            if (row.state != 'draft' or row.company_id not in row.env.companies
                    or not row.scheduled_at or not row.channel):
                continue
            plan = row._budget_plan()
            if plan:
                month, amount, left = plan
                row.budget_blocked = amount <= 0 or amount > left
                if amount <= 0:
                    row.budget_preview = translate('This channel is paused.')
                else:
                    row.budget_preview = translate(
                        '%(month)s UTC · %(amount)s USD planned · %(left)s USD available',
                        month=month.strftime('%Y-%m'), amount=str(amount), left=format(left, '.4f'))

    def _budget_reservation(self):
        plan = self._budget_plan(reserve=self.state == 'draft')
        if not plan:
            return {'budget_month': False, 'budget_amount': 0.0}
        month, amount, left = plan
        if amount <= 0 or amount > left:
            raise UserError('Scheduled outreach exceeds the company budget or is paused. Contact an administrator.')
        return {'budget_month': month, 'budget_amount': float(amount)}

    @api.ondelete(at_uninstall=False)
    def _keep_current_budget(self):
        if any(row.budget_month and row.budget_month >= _month() for row in self.sudo()):
            raise UserError('Keep this reservation until the end of its budget month.')
