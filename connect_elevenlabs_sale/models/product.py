from odoo.addons.connect import compat
from odoo import models
from odoo.exceptions import ValidationError


class ProductTemplate(models.Model):
    _inherit = 'product.template'

    def action_elevenlabs_reception(self):
        self.env['connect.settings']._check_elevenlabs_admin()
        self.ensure_one()
        compat.check_access(self, 'read')
        if len(self.product_variant_ids) != 1:
            raise ValidationError('Open one active product variant to prepare its own Reception listing.')
        return self.product_variant_ids.action_elevenlabs_reception()


class Product(models.Model):
    _inherit = 'product.product'

    def action_elevenlabs_reception(self):
        """Pass only customer-facing content to an editable, inactive draft."""
        settings = self.env['connect.settings']
        settings._check_elevenlabs_admin()
        self.ensure_one()
        compat.check_access(self, 'read')
        if not self.active or not self.sale_ok:
            raise ValidationError('Choose an active product available for sale.')
        body = {'name': self.with_context(display_default_code=False).display_name, 'is_active': False}
        if self.description_sale:
            body['description'] = self.description_sale
        if self.type == 'service':
            # A product record does not define appointment durations or capacity.
            body['pricing_mode'] = 'quote'
            return settings._catalog_action('smb_create_service', source=self, body=body)
        if self.currency_id != self.env.company.currency_id:
            raise ValidationError('Choose a product priced in the current company currency.')
        body.update(price=self.currency_id.round(self.lst_price), pricing_mode='fixed', orderable=False)
        return settings._catalog_action('smb_create_product', source=self, body=body)
