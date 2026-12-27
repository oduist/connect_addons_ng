from odoo.addons.connect import compat
import re

from odoo import _ as translate
from odoo import Command, api, fields, models
from odoo.exceptions import ValidationError

from .settings import ADMIN

# Fields that decide whether a site shows the number, see Website._telnyx_route.
ROUTE = {'website_ids', 'routing_company_id', 'phone_number', 'sid', 'active',
         'is_ignored', 'inbound_paused', 'released_at'}


class Number(models.Model):
    _inherit = 'connect.telnyx.number'

    website_ids = fields.Many2many(
        'website', string='Call from website', groups=ADMIN, copy=False,
        help='Publish this number for browser calls and as a phone link on the selected websites.')

    def write(self, vals):
        # The lifecycle makes the DID immutable once the provider confirms release.
        if vals.get('released_at'):
            vals = dict(vals, website_ids=[Command.clear()])
        if not ROUTE.intersection(vals):
            return super().write(vals)
        sites = self.sudo().website_ids
        result = super().write(vals)
        self._refresh_call_pages(sites | self.sudo().website_ids)
        return result

    @api.model_create_multi
    def create(self, vals_list):
        numbers = super().create(vals_list)
        self._refresh_call_pages(numbers.sudo().website_ids)
        return numbers

    def unlink(self):
        sites = self.sudo().website_ids
        result = super().unlink()
        self._refresh_call_pages(sites)
        return result

    def _refresh_call_pages(self, sites):
        # Odoo serves rendered public pages, including this number, from cache for an hour.
        if sites:
            self.env.registry.clear_caches()

    @api.constrains('website_ids', 'routing_company_id')
    def _check_website_route(self):
        for number in self:
            sites = number.sudo().website_ids
            if not sites:
                continue
            if (not number.routing_company_id or any(site.company_id != number.routing_company_id for site in sites)
                    or (not self.env.su and number.routing_company_id not in self.env.companies)):
                raise ValidationError(translate('Choose websites in the active inbound company.'))
            if compat.search_count(self.sudo().with_context(active_test=False), [
                    ('website_ids', 'in', sites.ids), ('id', '!=', number.id)], limit=1):
                raise ValidationError(translate('Remove the website from its previous Telnyx number first.'))


class Website(models.Model):
    _inherit = 'website'

    telnyx_call_label = fields.Char('Button text', translate=True, size=48)
    telnyx_call_team = fields.Char('Department', translate=True, size=80)
    telnyx_call_has_logo = fields.Boolean(
        'Custom website logo', compute='_compute_telnyx_call_has_logo', store=True)
    telnyx_call_color = fields.Char('Button color', help='Leave empty to follow the site theme.')
    telnyx_call_position = fields.Selection([
        ('right', 'Bottom right'), ('left', 'Bottom left'), ('inline', 'Page block only'),
    ], string='Call button', required=True, default='right')

    @api.depends('logo')
    def _compute_telnyx_call_has_logo(self):
        # Compare once on logo changes instead of loading the binary on every page.
        placeholder = self._default_logo()
        for site in self:
            site.telnyx_call_has_logo = bool(site.logo and site.logo != placeholder)

    @api.constrains('telnyx_call_color')
    def _check_telnyx_call_color(self):
        for site in self:
            if site.telnyx_call_color and not re.fullmatch(r'#[0-9a-fA-F]{6}', site.telnyx_call_color):
                raise ValidationError(translate('Enter a six-digit hex color such as #186450.'))

    def _telnyx_route(self):
        """Resolve the current site even when an editor previews another company."""
        self.ensure_one()
        numbers = self.env['connect.telnyx.number'].sudo().with_context(active_test=True)
        number = numbers.search([('website_ids', 'in', self.ids)], limit=2)
        if (len(number) != 1 or number.routing_company_id != self.company_id
                or not number.sid or number.is_ignored or number.inbound_paused or number.released_at
                or not re.fullmatch(r'\+[1-9]\d{6,14}', number.phone_number or '')
                or number._release_pending()
                or compat.search_count(numbers, [('phone_number', '=', number.phone_number)], limit=2) != 1):
            return numbers.browse()
        return number
