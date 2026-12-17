import logging

from odoo import api, fields, models

from odoo.addons.connect.models.settings import debug, MAX_EXTEN_LEN
from odoo.addons.connect.models.res_partner import strip_number, format_number

logger = logging.getLogger(__name__)


class Lead(models.Model):
    _inherit = 'crm.lead'

    connect_calls = fields.One2many('connect.call', 'lead')
    connect_calls_count = fields.Integer(
        compute='_get_connect_calls_count', string='Calls',
    )
    mobile = fields.Char()
    phone_normalized = fields.Char(
        compute='_get_phone_normalized', index=True, store=True,
    )
    mobile_normalized = fields.Char(
        compute='_get_phone_normalized', index=True, store=True,
    )

    @api.model
    def create_record_from_message(self, message, default_values=None):
        from_number = message.from_number
        lead = self.get_lead_by_number(from_number)
        if lead:
            return lead
        data = {
            'name': from_number,
            'phone': from_number,
        }
        if isinstance(default_values, dict):
            data.update(default_values)
        return self.create(data)

    @api.model_create_multi
    def create(self, vals_list):
        if not self.env['oduist.license'].check_license('connect_crm', silent=True):
            return super().create(vals_list)
        call = None
        if self.env.context.get('connect_call_id'):
            call = self.env['connect.call'].browse(
                self.env.context['connect_call_id'],
            )
            if call.source:
                for vals in vals_list:
                    vals.setdefault('source_id', call.source.id)
        recs = super().create(vals_list)
        if call and recs and not call.lead:
            call.lead = recs[0]
        return recs

    @api.depends('phone', 'mobile', 'country_id', 'partner_id', 'partner_id.phone', 'partner_id.mobile')
    def _get_phone_normalized(self):
        for rec in self:
            if rec.phone:
                rec.phone_normalized = self.env['res.partner']._normalize_phone(rec.phone)
            else:
                rec.phone_normalized = False
            if rec.mobile:
                rec.mobile_normalized = self.env['res.partner']._normalize_phone(rec.mobile)
            else:
                rec.mobile_normalized = False

    @api.depends('connect_calls')
    @api.depends_context('uid')
    def _get_connect_calls_count(self):
        counts = dict(self.env['connect.call']._read_group(
            [('lead', 'in', self.ids)], ['lead'], ['__count']))
        for rec in self:
            rec.connect_calls_count = counts.get(rec._origin, 0)

    def _search_lead_by_number(self, number):
        try:
            open_stages_ids = self.env['crm.stage'].sudo().search(
                [('is_won', '=', False)],
            ).ids
        except Exception:
            open_stages_ids = self.env['crm.stage'].sudo().search([]).ids
        domain = [
            ('company_id', 'in', [False, self.env.company.id]),
            ('active', '=', True),
            '|',
            ('stage_id', 'in', open_stages_ids),
            ('stage_id', '=', False),
            '|',
            ('phone_normalized', '=', number),
            ('mobile_normalized', '=', number),
        ]
        if self.env.context.get('connect_scoped_call'):
            domain.extend([('company_id', '=', self.env.company.id), '|',
                           ('partner_id', '=', False), ('partner_id.company_id', 'in', [False, self.env.company.id])])
        found = self.search(domain, order='id desc')
        if len(found) > 1:
            logger.warning('[CONNECT_CRM] MULTIPLE LEADS FOUND BY NUMBER %s', number)
        debug(self, 'Number {} belongs to leads: {}'.format(
            number, found.mapped('id'),
        ))
        return found[:1]

    def get_lead_by_number(self, number, country=None):
        original = number
        number = strip_number(number)
        if (not number or 'unknown' in number or number == 's'
                or len(number) <= MAX_EXTEN_LEN):
            debug(self, '{} skip search'.format(number))
            return self.env['crm.lead']
        number_plus = '+' + number
        lead = self._search_lead_by_number(number_plus)
        if lead:
            return lead
        lead = self._search_lead_by_number(number)
        if lead:
            return lead
        e164_number = format_number(
            self, original, country=country or self.env.company.country_id.code, format_type='e164',
        )
        if e164_number not in [number, number_plus]:
            lead = self._search_lead_by_number(e164_number)
        if lead:
            return lead
        return self.env['crm.lead']
