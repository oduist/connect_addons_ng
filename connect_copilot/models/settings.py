import re

from odoo import api, fields, models
from odoo.exceptions import ValidationError
from odoo.addons.connect.models.settings import PROTECTED_FIELDS

ADMIN = 'connect.group_admin'
if 'display_copilot_token' not in PROTECTED_FIELDS:
    PROTECTED_FIELDS.append('display_copilot_token')


class Settings(models.Model):
    _inherit = 'connect.settings'

    copilot_enabled = fields.Boolean('Enable live coaching', groups=ADMIN)
    copilot_company_id = fields.Many2one('res.company', string='Company', groups=ADMIN)
    copilot_users = fields.Many2many('res.users', 'connect_copilot_users_rel',
                                     string='Authorized employees', groups=ADMIN)
    copilot_origin = fields.Char('Service origin', groups=ADMIN)
    copilot_token = fields.Char(groups=ADMIN, copy=False)
    display_copilot_token = fields.Char('Service token', groups=ADMIN, copy=False)
    copilot_language = fields.Char('Speech language', default='en', groups=ADMIN)
    copilot_prompt = fields.Text('Coaching instructions', groups=ADMIN, default=(
        'Help the employee clarify the customer’s needs and agree on a next step. '
        'Suggest a short question when an important detail is missing.'))

    @api.constrains('copilot_enabled', 'copilot_origin', 'copilot_language',
                    'copilot_company_id', 'copilot_prompt', 'copilot_token')
    def _check_copilot(self):
        for rec in self:
            if rec.copilot_origin and not re.fullmatch(
                    r'https://[A-Za-z0-9][A-Za-z0-9.-]{0,199}', rec.copilot_origin or ''):
                raise ValidationError('Enter an HTTPS hostname without a path.')
            if not rec.copilot_enabled:
                continue
            if not rec.copilot_company_id or not rec.copilot_origin:
                raise ValidationError('Select a company and enter a service origin.')
            if not (rec.copilot_token or rec.display_copilot_token):
                raise ValidationError('Enter a service token before enabling Copilot.')
            if not re.fullmatch(r'[a-z]{2}(-[A-Z]{2})?|multi', rec.copilot_language or ''):
                raise ValidationError('Enter a speech language such as en, ru or multi.')
            if not (rec.copilot_prompt or '').strip() or len(rec.copilot_prompt) > 3000:
                raise ValidationError('Enter coaching instructions of up to 3,000 characters.')
            if rec.copilot_token and not re.fullmatch('[A-Za-z0-9_-]{32,128}', rec.copilot_token):
                raise ValidationError('Use a 32–128 character URL-safe service token.')
