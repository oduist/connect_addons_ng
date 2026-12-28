from odoo.addons.connect.compat import group_rows, has_access
import logging

from odoo import api, fields, models
from odoo.exceptions import ValidationError

from odoo.addons.connect.models.settings import debug, MAX_EXTEN_LEN
from odoo.addons.connect.models.res_partner import strip_number, format_number

logger = logging.getLogger(__name__)

WITHHELD_CALLERS = ('s', 'anonymous', 'private', 'restricted', 'unavailable', 'withheld')
# Twilio spells the label of a hidden caller on a phone keypad: ANONYMOUS,
# RESTRICTED, BLOCKED, UNKNOWN and UNAVAILABLE.
WITHHELD_NUMBERS = ('+266696687', '+7378742833', '+2562533', '+8656696', '+86282452253')


def is_withheld_caller(number):
    """Tell a provider's label for a hidden number from a real caller."""
    label = number.strip().lower()
    return 'unknown' in label or label.lstrip('+') in WITHHELD_CALLERS or label in WITHHELD_NUMBERS


class Lead(models.Model):
    _inherit = 'crm.lead'

    # Sales users without Connect access must still be able to read a whole lead.
    connect_calls = fields.One2many('connect.call', 'lead', groups='connect.group_user')
    connect_calls_count = fields.Integer(
        compute='_get_connect_calls_count', string='Calls',
        groups='connect.group_user',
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
        if not lead and from_number:
            # Calls skip short numbers as extensions. In a message, a short
            # code or a name such as "DHL" identifies the sender.
            lead = self._search_lead_by_number(from_number, ('phone', 'mobile'))
        if lead:
            return lead
        data = {
            'name': from_number,
            'phone': from_number,
            # The default is the current user, here the webhook user. Salespeople
            # with access to their own leads would not see the new lead.
            'user_id': False,
        }
        if isinstance(default_values, dict):
            data.update(default_values)
        if not any(data.get(name) for name in ('user_id', 'team_id', 'partner_id')):
            # Odoo leaves an unassigned lead without a company, open to all of them.
            data.setdefault('company_id', self.env.company.id)
        return self.create(data)

    @api.model_create_multi
    def create(self, vals_list):
        # connect_call_id is not enough: contacts and quotations opened from a
        # call carry it too, and a lead created from those is not about the call.
        call = self.env['connect.call'].browse(self.env.context.get('connect_lead_call_id') or []).exists()
        # The context comes from the client. A deleted or hidden call must not
        # block the new lead.
        if not call or not has_access(call, 'read') or call.lead:
            return super().create(vals_list)
        if call.source:
            for vals in vals_list:
                vals.setdefault('source_id', call.source.id)
        recs = super().create(vals_list)
        if recs:
            call.lead = recs[0]
        return recs

    def _handle_partner_assignment(self, force_partner_id=False, create_missing=True):
        # Odoo writes the same contact again when a lead is converted, which
        # would replace the call number in mobile with the contact's mobile.
        leads = self.filtered(
            lambda lead: not force_partner_id or lead.partner_id.id != force_partner_id)
        return super(Lead, leads)._handle_partner_assignment(
            force_partner_id=force_partner_id, create_missing=create_missing)

    def _merge_dependences(self, opportunities):
        super()._merge_dependences(opportunities)
        # sudo: messages of every user must move too, or later replies and
        # delivery reports would look for a deleted lead.
        self.env['connect.message'].sudo().search([
            ('res_model', '=', self._name), ('res_id', 'in', opportunities.ids),
        ]).write({'res_id': self.id})

    def _merge_opportunity(self, *args, **kwargs):
        # sudo: the merge deletes the other leads, so calls of every user must move.
        calls = self.env['connect.call'].sudo().search([('lead', 'in', self.ids)])
        merged = super()._merge_opportunity(*args, **kwargs)
        # The merged lead can take its company from a deleted one, so check
        # only now. A routed call stays out of a lead of another company.
        for call in calls.filtered(lambda rec: rec.lead != merged):
            try:
                call._check_routed_document(merged)
            except ValidationError:
                continue
            call.lead = merged
        return merged

    @api.depends('phone', 'mobile', 'country_id', 'partner_id.country_id', 'company_id.country_id')
    def _get_phone_normalized(self):
        for rec in self:
            rec.phone_normalized = rec._normalize_lead_phone(rec.phone)
            rec.mobile_normalized = rec._normalize_lead_phone(rec.mobile)

    def _normalize_lead_phone(self, number):
        """Read a local number in the lead's country, else in the user's company."""
        self.ensure_one()
        if not number:
            return False
        country = self.country_id or self.partner_id.country_id or self.company_id.country_id
        if country and not self.env['connect.settings'].sudo().get_param('disable_phone_format'):
            # An invalid number stays as typed, not reread in another country.
            return format_number(self, number, country=country.code)
        return self.env['res.partner']._normalize_phone(number)

    @api.depends('connect_calls')
    @api.depends_context('uid')
    def _get_connect_calls_count(self):
        counts = dict(group_rows(self.env['connect.call'],
            [('lead', 'in', self.ids)], ['lead'], ['__count']))
        for rec in self:
            rec.connect_calls_count = counts.get(rec._origin, 0)

    def _search_lead_by_number(self, number, names=('phone_normalized', 'mobile_normalized')):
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
            *((name, '=', number) for name in names),
        ]
        if self.env.context.get('connect_scoped_call'):
            domain.extend([('company_id', '=', self.env.company.id), '|',
                           ('partner_id', '=', False), ('partner_id.company_id', 'in', [False, self.env.company.id])])
        found = self.search(domain, order='id desc')
        if len(found) > 1:
            logger.warning('[CONNECT_CRM] SEVERAL LEADS SHARE A NUMBER: %s', found.ids)
        debug(self, 'Number {} belongs to leads: {}'.format(
            number, found.mapped('id'),
        ))
        return found[:1]

    def get_lead_by_number(self, number, country=None):
        original = number
        number = strip_number(number)
        # Withheld callers are different people, so they share no lead.
        if not number or is_withheld_caller(original) or len(number) <= MAX_EXTEN_LEN:
            debug(self, '{} skip search'.format(number))
            return self.env['crm.lead']
        # A local number stripped of its zero can look like another country's
        # number, so the reading in the company's country goes first.
        e164_number = format_number(
            self, original, country=country or self.env.company.country_id.code, format_type='e164',
        )
        # A lead keeps a number as typed when formatting is off or impossible.
        for candidate in dict.fromkeys([e164_number, original, '+' + number, number]):
            lead = self._search_lead_by_number(candidate)
            if lead:
                return lead
        return self.env['crm.lead']
